"""The Web Export Python Panel for Houdini 22 Solaris: check, fix, export and preview.

Copyright (c) 2026 Joseph O. Ibrahim. MIT.

One row per thing in the scene, with a mark for each format. The format names above the marks are also
the switches that turn a format on or off. Words and rules live in model.py, which needs no Qt; this
file lays them out, follows the selected LOP and calls webexport.api and webexport.hou_node.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import os
import weakref
import webbrowser

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # pragma: no cover - fallback for older Qt5 hosts
    from PySide2 import QtCore, QtGui, QtWidgets  # type: ignore

from .. import api, preview
from ..findings import NOT_REPORTED, Finding
from ..inventory import gather
from ..settings import WebSettings
from ..validate import web_census
from .model import (
    FORMAT_META,
    PALETTE,
    PanelSnapshot,
    build_snapshot,
    VERDICT_WORDS,
    build_stylesheet,
    can_export,
    format_copy_json,
    format_copy_text,
    headline,
    prim_path,
    sentence,
    short_name,
)

HDA_TYPE = "mythandlogic::web_export::1.0"
FORMAT_PARMS = {"usd_folder": "fmt_usd", "gltf": "fmt_gltf", "x3d": "fmt_x3d", "usdz": "fmt_usdz"}
SEVERITY_WORDS = {"blocks": "stops the export", "changes": "looks different", "note": "handled"}
MARK_COLUMN = 46
WINDOW = (620, 820)  # the panel's own window
MEASURE = 760  # the widest a row gets: past this the eye loses the line between a name and its marks
# Off until it has been tried in Houdini: a web view shares the GPU driver with the viewport and Karma,
# and a crash there takes an unsaved scene with it. "More" has the trial. Set True once it has held up.
PREVIEW_INSIDE = False
_LIVE_PANELS: "weakref.WeakSet[WebExportPanel]" = weakref.WeakSet()


def _try_hou():
    try:
        import hou
        return hou
    except ImportError:
        return None


def _is_lop_node(node) -> bool:
    if node is None:
        return False
    try:
        return node.type().category().name() == "Lop"
    except Exception:
        return False


def _is_web_export_node(node) -> bool:
    return _is_lop_node(node) and node.type().name().startswith("mythandlogic::web_export")


def _ui_scale() -> float:
    """Houdini's UI scale (Preferences, or a high-DPI screen). Qt does not apply it to pixel sizes."""
    ui = getattr(_try_hou(), "ui", None)
    try:
        return float(ui.globalScaleFactor())
    except Exception:
        return 1.0


@contextmanager
def _busy():
    """An hourglass while Houdini reads or writes: the work runs on Houdini's own thread."""
    QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
    try:
        yield
    finally:
        QtWidgets.QApplication.restoreOverrideCursor()


def _label(text: str = "", name: str = "", wrap: bool = False) -> QtWidgets.QLabel:
    label = QtWidgets.QLabel(text)
    label.setObjectName(name)
    label.setTextFormat(QtCore.Qt.TextFormat.PlainText)  # paths hold <UDIM>, which is not markup
    label.setWordWrap(wrap)
    return label


def _button(text: str, name: str, slot, tip: str = "") -> QtWidgets.QPushButton:
    button = QtWidgets.QPushButton(text)
    button.setObjectName(name)
    button.setToolTip(tip)
    button.clicked.connect(lambda _checked=False: slot())
    return button


def _rule() -> QtWidgets.QFrame:
    rule = QtWidgets.QFrame()
    rule.setObjectName("Rule")
    return rule


class _Mark(QtWidgets.QWidget):
    """One format's answer: full circle stops it, half looks different, ring handled, dash no entry.

    The shape carries the meaning on its own; the colour repeats it.
    """

    def __init__(self, severity: str | None, scale: float, width: int | None = None) -> None:
        super().__init__()
        self.severity, self._size = severity, 11 * scale
        self.setFixedSize(round((width or MARK_COLUMN) * scale), round(20 * scale))

    def paintEvent(self, _event) -> None:  # noqa: N802
        paint = QtGui.QPainter(self)
        try:
            self._draw(paint)
        finally:
            paint.end()  # a painter that outlives its paint event takes the application with it

    def _draw(self, paint: QtGui.QPainter) -> None:
        paint.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        box = QtCore.QRectF(0, 0, self._size, self._size)
        box.moveCenter(QtCore.QRectF(self.rect()).center())
        colour = QtGui.QColor({"blocks": PALETTE["red"], "changes": PALETTE["amber"]}.get(self.severity, PALETTE["muted"]))
        paint.setPen(QtGui.QPen(colour, self._size / 8))
        if self.severity is None:
            middle = box.center()
            paint.drawLine(QtCore.QPointF(middle.x() - self._size / 3, middle.y()),
                           QtCore.QPointF(middle.x() + self._size / 3, middle.y()))
            return
        if self.severity == "blocks":
            paint.setBrush(colour)
        paint.drawEllipse(box)
        if self.severity == "changes":
            paint.setBrush(colour)
            paint.drawPie(box, 90 * 16, 180 * 16)


class WebExportPanel(QtWidgets.QWidget):
    """The panel. render_snapshot() draws any PanelSnapshot, so tests need no Houdini."""

    def __init__(self, pane_tab=None, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("WebExportPanel")
        self.setWindowTitle("Web Export")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self._scale = _ui_scale()

        self._pane_tab = pane_tab
        self._node = None
        self._snapshot = PanelSnapshot()
        self._open = {"changes": False, "note": False}
        self._syncing_parms = False
        self._web = None  # the browser view, made on the first preview
        self.format_buttons: dict[str, QtWidgets.QPushButton] = {}

        self._build_ui()
        _LIVE_PANELS.add(self)
        self.render_snapshot(PanelSnapshot())
        self.use_selected_node(auto_check=False)
        self._watch_hip(True)

    def _px(self, n: float) -> int:
        return round(n * self._scale)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        left, top, right, bottom = (self._px(n) for n in (20, 14, 20, 14))
        spare = self.width() - left - right - self._px(MEASURE)
        self.report_page.layout().setContentsMargins(left, top, right + max(0, spare), bottom)

    # ---- layout -------------------------------------------------------------------

    def _build_ui(self) -> None:
        self.pages = QtWidgets.QStackedWidget()
        self.report_page = QtWidgets.QWidget()
        self.report_page.setObjectName("Body")
        self.pages.addWidget(self.report_page)
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.pages)
        # On the pages, not on self: Houdini puts its own style sheet on an interface's root widget, over
        # whatever was there, and a child's sheet wins over its parent's.
        self.pages.setObjectName("WebExportPages")
        self.pages.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.pages.setStyleSheet(build_stylesheet(self._scale))

        root = QtWidgets.QVBoxLayout(self.report_page)
        root.setContentsMargins(*[self._px(n) for n in (20, 14, 20, 14)])
        root.setSpacing(0)

        self.node_label = _label("", "Quiet")
        self.node_label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.facts_label = _label("", "Quiet", wrap=True)
        self.head_label = _label("", "Head", wrap=True)
        self.sub_label = _label("", "Sub", wrap=True)
        self.add_button = _button("Add Web Export Node", "Action", self.add_web_export_node,
                                  "Adds the node below this one, with its settings saved in the scene.")
        root.addWidget(self.node_label)
        root.addWidget(self.facts_label)
        root.addSpacing(self._px(16))
        root.addWidget(self.head_label)
        root.addSpacing(self._px(4))
        root.addWidget(self.sub_label)
        root.addSpacing(self._px(10))
        root.addWidget(self.add_button, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
        self.format_row = self._build_formats()
        root.addLayout(self.format_row)
        root.addWidget(_rule())

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(self.scroll, 1)
        # keep the format names above their marks when the scroll bar takes its share of the width
        self.scroll.verticalScrollBar().rangeChanged.connect(lambda _low, high: self.format_row.setContentsMargins(
            0, 0, self.scroll.verticalScrollBar().sizeHint().width() if high else 0, 0))

        root.addWidget(_rule())
        self.settings_button = _button("Page settings", "Fold", self._toggle_web_settings,
                                       "Title, camera and look of the exported web page.")
        root.addWidget(self.settings_button, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
        self.ws_container = self._build_web_settings()
        root.addWidget(self.ws_container)
        root.addLayout(self._build_actions())
        root.addSpacing(self._px(8))
        root.addLayout(self._build_foot())

    def _build_formats(self) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(0)
        row.addWidget(_label("Formats", "Quiet"), 1)
        for fmt in api.FORMATS:
            button = QtWidgets.QPushButton(FORMAT_META[fmt]["short"])
            button.setObjectName("Format")
            button.setCheckable(True)
            button.setChecked(True)
            button.setAccessibleName(f"Export {FORMAT_META[fmt]['label']}")
            button.setFixedWidth(self._px(MARK_COLUMN))
            button.toggled.connect(lambda on, fmt=fmt: self._on_format_changed(fmt, on))
            self.format_buttons[fmt] = button
            row.addWidget(button)
        return row

    def _build_web_settings(self) -> QtWidgets.QWidget:
        self.ws_title, self.ws_camera, self.ws_hudvs = (QtWidgets.QLineEdit() for _ in range(3))
        self.ws_title.setPlaceholderText("The stage's file name")
        self.ws_camera.setPlaceholderText("The first camera on the stage")
        self.ws_hudvs.setPlaceholderText("look, model")
        self.ws_hudvs_limit = QtWidgets.QCheckBox("Only these variant sets")
        self.ws_showproxy = QtWidgets.QCheckBox("Show proxy geometry")
        self.ws_showhud = QtWidgets.QCheckBox("Show title and look buttons")
        self.ws_showhud.setChecked(True)
        self.ws_bgblur = self._spin(0.0, 1.0, 0.05, 0.35)
        self.ws_exposure = self._spin(-5.0, 5.0, 0.25, 0.0, " stops")

        # parm name -> (read, write, changed signal)
        self._parm_widgets = {
            "web_title": (self.ws_title.text, self.ws_title.setText, self.ws_title.editingFinished),
            "web_camera": (self.ws_camera.text, self.ws_camera.setText, self.ws_camera.editingFinished),
            "web_hudvs": (self.ws_hudvs.text, self.ws_hudvs.setText, self.ws_hudvs.editingFinished),
            "web_hudvs_limit": (self.ws_hudvs_limit.isChecked, self.ws_hudvs_limit.setChecked, self.ws_hudvs_limit.toggled),
            "web_showproxy": (self.ws_showproxy.isChecked, self.ws_showproxy.setChecked, self.ws_showproxy.toggled),
            "web_showhud": (self.ws_showhud.isChecked, self.ws_showhud.setChecked, self.ws_showhud.toggled),
            "web_bgblur": (self.ws_bgblur.value, self.ws_bgblur.setValue, self.ws_bgblur.valueChanged),
            "web_exposure": (self.ws_exposure.value, self.ws_exposure.setValue, self.ws_exposure.valueChanged),
        }
        for name, (read, _write, changed) in self._parm_widgets.items():
            changed.connect(lambda *_args, name=name, read=read: self._push(name, read()))

        box = QtWidgets.QWidget()
        box.setObjectName("Body")
        box.setVisible(False)
        form = QtWidgets.QFormLayout(box)
        form.setContentsMargins(0, 0, 0, self._px(12))
        form.setVerticalSpacing(self._px(6))
        form.setHorizontalSpacing(self._px(12))
        form.addRow(_label("Title"), self.ws_title)
        form.addRow(_label("Camera"), self.ws_camera)
        form.addRow(_label("Exposure"), self.ws_exposure)
        form.addRow(_label("Background blur"), self.ws_bgblur)
        form.addRow(_label("Look buttons for"), self.ws_hudvs)
        for check in (self.ws_hudvs_limit, self.ws_showhud, self.ws_showproxy):
            form.addRow("", check)
        return box

    @staticmethod
    def _spin(low, high, step, value, suffix="") -> QtWidgets.QDoubleSpinBox:
        spin = QtWidgets.QDoubleSpinBox()
        spin.setRange(low, high)
        spin.setSingleStep(step)
        spin.setValue(value)
        spin.setKeyboardTracking(False)  # one change when typing ends, not one per key
        spin.setSuffix(suffix)
        return spin

    def _build_actions(self) -> QtWidgets.QVBoxLayout:
        self.outdir_edit = QtWidgets.QLineEdit("$HIP/web_export")
        self.outdir_edit.setAccessibleName("Output folder")
        self.outdir_edit.setToolTip("Output folder")
        self.outdir_edit.editingFinished.connect(self._push_outdir)
        self.btn_browse = _button("Folder…", "Action", self._browse_outdir, "Choose the output folder")
        self.btn_check = _button("Check", "Action", self.run_check, "Reads the stage and reports. Writes no files.")
        self.btn_export = _button("Export", "Action", self.run_export, "Writes every format that nothing stops.")
        self.btn_preview = _button("Preview", "Action", self.run_preview, "Shows the last exported page.")

        self.btn_more = QtWidgets.QToolButton()
        self.btn_more.setObjectName("Action")
        self.btn_more.setText("More")
        self.btn_more.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QtWidgets.QMenu(self.btn_more)
        for text, slot in (
            ("Use the selected node", lambda: self.use_selected_node(auto_check=True)),
            ("Open the output folder", self._open_outdir),
            ("Preview in a browser" if PREVIEW_INSIDE else "Preview inside this panel (trial)",
             lambda: self.run_preview(embed=not PREVIEW_INSIDE)),
            (None, None),
            ("Copy the full report", lambda: self._copy(format_copy_text(self._snapshot), "the report")),
            ("Copy the report as JSON", lambda: self._copy(format_copy_json(self._snapshot), "the JSON")),
        ):
            if text is None:
                menu.addSeparator()
            else:
                menu.addAction(text).triggered.connect(lambda _checked=False, slot=slot: slot())
        menu.addSeparator()
        self.cb_jev = menu.addAction("Ask Jev about unknown shaders")  # part of Check, not of the page
        self.cb_jev.setCheckable(True)
        self.cb_jev.setChecked(api.ASK_JEV)
        self.cb_jev.setToolTip("Sends the type names of shaders Web Export doesn't know, and their input names, to TypeSafe.\n"
                               "No files, paths or values. Needs TYPESAFE_API_KEY.")
        menu.setToolTipsVisible(True)
        self.btn_more.setMenu(menu)

        folder, buttons = QtWidgets.QHBoxLayout(), QtWidgets.QHBoxLayout()
        for row in (folder, buttons):
            row.setSpacing(self._px(8))
        folder.addWidget(self.outdir_edit, 1)
        folder.addWidget(self.btn_browse)
        for button in (self.btn_check, self.btn_export, self.btn_preview):
            buttons.addWidget(button, 1)
        buttons.addWidget(self.btn_more)
        col = QtWidgets.QVBoxLayout()
        col.setSpacing(self._px(8))
        col.addLayout(folder)
        col.addLayout(buttons)
        return col

    def _build_foot(self) -> QtWidgets.QVBoxLayout:
        col, row = QtWidgets.QVBoxLayout(), QtWidgets.QHBoxLayout()
        col.setSpacing(self._px(2))
        row.setSpacing(self._px(4))
        for severity in ("blocks", "changes", "note", None):
            row.addWidget(_Mark(severity, self._scale, width=16))
            row.addWidget(_label(SEVERITY_WORDS.get(severity, NOT_REPORTED), "Quiet"))
            row.addSpacing(self._px(8))
        row.addStretch(1)
        self.status_label = _label("", "Quiet")
        self.status_label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        col.addLayout(row)
        col.addWidget(self.status_label)
        return col

    # ---- Python Panel hooks -------------------------------------------------------

    def on_activate(self, pane_tab=None) -> None:
        if pane_tab is not None:
            self._pane_tab = pane_tab
            if hasattr(pane_tab, "currentNode"):
                self.on_node_path_changed(pane_tab.currentNode())

    def on_deactivate(self) -> None:
        pass

    def on_destroy(self) -> None:
        self._node = None
        self._pane_tab = None
        self._watch_hip(False)
        self._close_web()

    def on_node_path_changed(self, node) -> None:
        self._refresh_from_node()
        if _is_lop_node(node) and node != self._node:
            self.set_target_node(node, auto_check=False)

    # ---- node and parameters ------------------------------------------------------

    def set_target_node(self, node, auto_check: bool = False) -> None:
        """Follow a LOP. Another node's answer is never left on screen."""
        node = node if _is_lop_node(node) else None
        self._refresh_from_node()
        moved = node != self._node
        self._node = node
        if _is_web_export_node(node):
            self._load_from_node_parms(node)
        if moved:
            self.show_report()
            self.render_snapshot(PanelSnapshot())
        if auto_check and node is not None:
            self.run_check()

    def use_selected_node(self, auto_check: bool = True) -> None:
        hou = _try_hou()
        if hou is None:
            return
        selected = [n for n in hou.selectedNodes() if _is_lop_node(n)]
        target = next((n for n in selected if _is_web_export_node(n)), selected[0] if selected else None)
        if target is None:
            stage = hou.node("/stage")
            shown = stage.displayNode() if stage is not None and hasattr(stage, "displayNode") else None
            target = shown if _is_lop_node(shown) else None
        if target is not None:
            self.set_target_node(target, auto_check=auto_check)
        elif auto_check:
            self._set_status("Select a node in /stage first.")

    def _refresh_from_node(self) -> None:
        """Drop a node that was deleted, and take what was edited on the node since it was read."""
        if self._node is not None and not _is_lop_node(self._node):
            self._node = None
            self.render_snapshot(PanelSnapshot())
        if _is_web_export_node(self._node):
            self._load_from_node_parms(self._node)

    def _on_hip_event(self, event) -> None:
        if str(event).endswith("AfterClear"):  # a new or another scene: nothing here is about it
            self._node = None
            self.show_report()
            self.render_snapshot(PanelSnapshot())

    def _watch_hip(self, on: bool) -> None:
        hip = getattr(_try_hou(), "hipFile", None)
        try:
            (hip.addEventCallback if on else hip.removeEventCallback)(self._on_hip_event)
        except Exception:  # no Houdini, or the callback is already gone
            pass

    def _load_from_node_parms(self, node) -> None:
        self._syncing_parms = True
        try:
            for fmt, name in FORMAT_PARMS.items():
                if node.parm(name) is not None:
                    self.format_buttons[fmt].setChecked(bool(node.parm(name).eval()))
            out = node.parm("outdir")
            if out is not None:
                try:
                    self.outdir_edit.setText(out.unexpandedString())
                except Exception:  # an expression has no unexpanded text
                    self.outdir_edit.setText(out.evalAsString())
            for name, (read, write, _changed) in self._parm_widgets.items():
                if node.parm(name) is not None:
                    write(type(read())(node.parm(name).eval()))
        finally:
            self._syncing_parms = False

    def _push(self, name: str, value) -> None:
        """Write the one parm the artist changed here. The others may have been edited on the node since."""
        node = self._node
        if self._syncing_parms or not _is_web_export_node(node) or node.parm(name) is None:
            return
        try:
            node.parm(name).set(int(value) if isinstance(value, bool) else value)
        except Exception as exc:  # locked, or an asset without permission
            self._load_from_node_parms(node)
            self._set_status(f"Could not set {node.parm(name).description()}: {exc}")

    def _push_outdir(self) -> None:
        text = self.outdir_edit.text().strip() or "$HIP/web_export"
        if self.outdir_edit.isModified():
            self.outdir_edit.setModified(False)
            self._push("outdir", text)

    def _on_format_changed(self, fmt: str, on: bool) -> None:
        if self._syncing_parms:
            return
        self._push(FORMAT_PARMS[fmt], on)
        self.render_snapshot(PanelSnapshot())  # the answer was for another set of formats

    def _selected_formats(self) -> list[str]:
        return [fmt for fmt in api.FORMATS if self.format_buttons[fmt].isChecked()]

    def _current_settings(self) -> WebSettings:
        sets = self.ws_hudvs.text().replace(",", " ").split() if self.ws_hudvs_limit.isChecked() else []
        return WebSettings(
            title=self.ws_title.text().strip() or None,
            camera=self.ws_camera.text().strip() or None,
            hudVariantSets=sets or None,
            showProxy=self.ws_showproxy.isChecked(),
            backgroundBlur=float(self.ws_bgblur.value()),
            exposureOffset=float(self.ws_exposure.value()),
            showHud=self.ws_showhud.isChecked(),
        )

    def _resolved_outdir(self) -> str:
        if _is_web_export_node(self._node) and self._node.parm("outdir") is not None:
            return self._node.parm("outdir").evalAsString()
        raw = self.outdir_edit.text().strip() or "$HIP/web_export"
        hou = _try_hou()
        return hou.text.expandString(raw) if hou is not None else os.path.expandvars(raw)

    def _active_stage(self):
        """Input 0 of a Web Export LOP (never its own stage: it may not have cooked), else the LOP's stage."""
        if self._node is None:
            return None
        if _is_web_export_node(self._node):
            from .. import hou_node
            return hou_node.incoming_stage(self._node)
        return self._node.stage()

    # ---- check, export, preview ---------------------------------------------------

    def add_web_export_node(self) -> None:
        if _try_hou() is None:
            self._set_status("Adding a node needs Houdini.")
            return
        import webexport_shelf
        node = webexport_shelf.add_web_export_node()
        if node is not None:
            self.set_target_node(node, auto_check=True)

    def run_check(self) -> None:
        self._run("Check")

    def run_export(self) -> None:
        self._run("Export")

    def _run(self, action: str) -> None:
        self.show_report()
        self._refresh_from_node()
        node, ours = self._node, _is_web_export_node(self._node)
        path = node.path() if node is not None else ""
        formats = self._selected_formats()
        problem = "Choose at least one format." if not formats else ""
        try:
            with _busy():
                stage = self._active_stage() if formats else None
                if stage is None:
                    problem = problem or ("Connect something to the node's input." if ours
                                          else "Select a node in /stage first.")
                    self.render_snapshot(build_snapshot(node_path=path, error=problem))
                    return
                results, line = None, ""
                if action == "Check":
                    reports = api.check(stage, formats, jev_on=self.cb_jev.isChecked())
                else:
                    out_dir = self._resolved_outdir()
                    if ours:  # the node's own values: a spin box here rounds what it shows
                        from .. import hou_node
                        settings = hou_node.web_settings(node)
                    else:
                        settings = self._current_settings()
                    results = api.export(stage, formats, out_dir, settings, jev_on=self.cb_jev.isChecked())
                    reports = [r.report for r in results]
                    files = sum(len(r.files) for r in results)
                    line = f"Export: wrote {files} file(s) to {out_dir}." if files else "Export: nothing was written."
                facts = gather(stage, track_types=web_census.UNTESTED_TYPES).inventory
                if ours:
                    from .. import hou_node
                    hou_node.publish(node, reports, line)
                    hou_node._refresh_badge(node)
            self.render_snapshot(build_snapshot(node_path=path, is_web_export_node=ours, inv=facts,
                                                reports=reports, results=results, headline=line))
        except Exception as exc:  # shown in the panel: a traceback in Houdini's console helps nobody
            if ours:
                from .. import hou_node
                hou_node._publish_error(node, action, exc)
            self.render_snapshot(build_snapshot(node_path=path, error=f"{action}: {exc}"))

    def run_preview(self, embed: bool = PREVIEW_INSIDE) -> None:
        """The exported page, in a browser or here in the panel. It says when the page was written."""
        self._refresh_from_node()
        out_dir = self._resolved_outdir()
        url = preview.page_url(out_dir)
        if url:
            written = datetime.fromtimestamp(preview.find_page(out_dir).stat().st_mtime)
            when = f"Exported {written:%d %b at %H:%M}"  # after a blocked export, this is the one before it
            if embed and self._show_web(url, when):
                self._set_status(when)
            else:
                self._open_browser(url)
                self._set_status(f"Opened in your browser. {when}.")
            return
        if _is_web_export_node(self._node) and os.path.isdir(out_dir) and os.listdir(out_dir):
            from .. import hou_node  # no glTF page here: the USD folder has its own viewer
            hou_node.on_preview({"node": self._node})
            self._set_status("Opened the USD viewer in your browser.")
            return
        self._set_status("Nothing to preview yet. Export glTF first.")

    @staticmethod
    def _open_browser(url: str) -> None:
        if os.environ.get("WEBEXPORT_NO_BROWSER") != "1":
            webbrowser.open(url)

    def _show_web(self, url: str, when: str) -> bool:
        if self._web is None:
            try:
                from PySide6.QtWebEngineWidgets import QWebEngineView
                self._web = QWebEngineView()
            except Exception:  # not shipped, or it refuses to start in this session
                return False
            self.preview_page = QtWidgets.QWidget()
            self.preview_page.setObjectName("Body")
            col = QtWidgets.QVBoxLayout(self.preview_page)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(0)
            bar = QtWidgets.QHBoxLayout()
            bar.setContentsMargins(*[self._px(n) for n in (12, 8, 12, 8)])
            bar.addWidget(_button("Back to the report", "Action", self.show_report))
            self.preview_label = _label("", "Quiet")
            bar.addSpacing(self._px(12))
            bar.addWidget(self.preview_label, 1)
            bar.addWidget(_button("Open in a browser", "Action", lambda: self._open_browser(self._web.url().toString())))
            col.addLayout(bar)
            col.addWidget(self._web, 1)
            self.pages.addWidget(self.preview_page)
        self.preview_label.setText(when)
        self._web.setUrl(QtCore.QUrl(url))
        self.pages.setCurrentWidget(self.preview_page)
        return True

    def show_report(self) -> None:
        """Back to the list. The page is unloaded, so it stops drawing and gives the GPU back to Karma."""
        self.pages.setCurrentWidget(self.report_page)
        if self._web is not None:
            self._web.setUrl(QtCore.QUrl("about:blank"))

    def _close_web(self) -> None:
        if self._web is not None:
            self.pages.setCurrentWidget(self.report_page)
            self._web = None
            self.preview_page.deleteLater()

    # ---- drawing the answer -------------------------------------------------------

    def render_snapshot(self, snapshot: PanelSnapshot) -> None:
        self._snapshot = snapshot
        node = self._node
        path = snapshot.node_path or (node.path() if node is not None else "")
        self.node_label.setText(path or "No node selected")
        self.node_label.setToolTip(path)
        self.facts_label.setText(snapshot.stage_summary.one_line() if snapshot.stage_summary else "")
        self.facts_label.setVisible(snapshot.stage_summary is not None)
        if not path and not snapshot.error and not snapshot.cards:
            head, sub = "Pick a node in /stage.", "The panel follows the node you select."
        else:
            head, sub = headline(snapshot)
        self.head_label.setText(head)
        self.sub_label.setText(sub)
        self.add_button.setVisible(bool(path) and not _is_web_export_node(node) and not snapshot.is_web_export_node)

        cards = {c.format: c for c in snapshot.cards}
        for fmt, button in self.format_buttons.items():
            meta, card = FORMAT_META[fmt], cards.get(fmt)
            lines = [f"{meta['label']} ({meta['ext']}): {meta['subtitle']}"]
            if card is not None:
                lines += [VERDICT_WORDS.get(card.verdict, card.verdict) + ".", card.export_badge().capitalize() + "."]
            button.setToolTip("\n".join(lines + ["Click to turn this format on or off."]))

        self._draw_rows()
        ready = can_export(snapshot)
        self.btn_export.setEnabled(ready)
        exported = any(c.exported_files for c in snapshot.cards)
        first = (self.btn_preview if exported else
                 self.btn_export if snapshot.cards and ready and not snapshot.error else self.btn_check)
        self.btn_check.setText("Check again" if snapshot.cards else "Check")
        for button in (self.btn_check, self.btn_export, self.btn_preview):
            # Default: the one to press next. Its own state restyles it. Never take button.style() here: Python then holds a style
            # that Qt deletes when Houdini restyles its windows.
            button.setDefault(button is first)
        self._set_status(f"Checked at {datetime.now():%H:%M}" if snapshot.cards else "")

    def _draw_rows(self) -> None:
        body = QtWidgets.QWidget()
        body.setObjectName("Body")
        col = QtWidgets.QVBoxLayout(body)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        by_severity = {s: [f for f in self._snapshot.findings if f.severity == s] for s in ("blocks", "changes", "note")}
        for finding in by_severity["blocks"]:
            self._add_row(col, finding)
        # With nothing to fix, what will look different is the news, so it starts open.
        shut = {"changes": bool(by_severity["blocks"]) and not self._open["changes"], "note": not self._open["note"]}
        for severity, words in (("changes", "that will look different"), ("note", "handled for you")):
            found = by_severity[severity]
            if not found:
                continue
            if severity == "note" or by_severity["blocks"]:
                n = len(found)
                text = f"{'Show' if shut[severity] else 'Hide'} {n} {'thing' if n == 1 else 'things'} {words}"
                col.addWidget(_button(text, "Fold", lambda s=severity: self._toggle_rows(s)), 0,
                              QtCore.Qt.AlignmentFlag.AlignLeft)
                col.addWidget(_rule())
            if not shut[severity]:
                for finding in found:
                    self._add_row(col, finding)
        col.addStretch(1)
        self.scroll.setWidget(body)

    def _toggle_rows(self, severity: str) -> None:
        self._open[severity] = not self._open[severity]
        where = self.scroll.verticalScrollBar().value()
        # Later, not now: this deletes the button whose click is still being handled.
        QtCore.QTimer.singleShot(0, lambda: (self._draw_rows(), self.scroll.verticalScrollBar().setValue(where)))

    def _add_row(self, col, finding: Finding) -> None:
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, self._px(8), 0, self._px(8))
        row.setSpacing(0)
        words = QtWidgets.QVBoxLayout()
        words.setSpacing(self._px(1))
        if finding.things:
            name = short_name(finding.things[0])
            if finding.count > 1:
                name += f"  and {finding.count - 1} more"
            prims = [p for p in map(prim_path, finding.things) if p]
            tip = "\n".join([*finding.things, "", "Click to select in the scene graph." if prims else "Click to copy the path."])
            # "&" marks a shortcut in a button's text, so a name that holds one needs two
            words.addWidget(_button(name.replace("&", "&&"), "Thing", lambda f=finding: self._pick(f), tip),
                            0, QtCore.Qt.AlignmentFlag.AlignLeft)
        text = _label(sentence(finding), "", wrap=True)
        text.setToolTip(f"Report key: {', '.join(sorted({i.feature for i in finding.formats.values()}))}")
        words.addWidget(text)
        row.addLayout(words, 1)
        row.addSpacing(self._px(10))
        on = {c.format for c in self._snapshot.cards}
        for fmt in api.FORMATS:
            severity, becomes = finding.cell(fmt)
            mark = _Mark(severity, self._scale)
            said = f"{SEVERITY_WORDS[severity]}. {becomes}" if severity else NOT_REPORTED
            tip = f"{FORMAT_META[fmt]['label']}: {said}" if fmt in on else f"{FORMAT_META[fmt]['label']} is off"
            mark.setToolTip(tip)
            mark.setAccessibleName(tip)
            row.addWidget(mark, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        col.addLayout(row)
        col.addWidget(_rule())

    # ---- small actions ------------------------------------------------------------

    def _pick(self, finding: Finding) -> None:
        """Select the prims in Solaris (the network owns the selection), or copy a file's path."""
        prims = [p for p in map(prim_path, finding.things) if p]
        if not prims:
            self._copy(finding.things[0], "the path")
            return
        try:
            network = self._node.parent()  # inside a subnet the LOP network is further up
            while not hasattr(network, "setSelection"):
                network = network.parent()
            network.setSelection(prims)
        except Exception:
            self._copy(prims[0], "the prim path")
            return
        more = finding.count - len(prims)
        self._set_status(f"Selected {len(prims)} of {finding.count}." if more > 0 else "Selected in the scene graph.")

    def _toggle_web_settings(self) -> None:
        shown = self.ws_container.isHidden()
        self.ws_container.setVisible(shown)
        self.settings_button.setText("Hide page settings" if shown else "Page settings")

    def _browse_outdir(self) -> None:
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, "Output folder", self._resolved_outdir())
        if chosen:
            self.outdir_edit.setText(chosen)
            self._push("outdir", chosen)

    def _open_outdir(self) -> None:
        folder = self._resolved_outdir()
        if os.path.isdir(folder):
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(folder))
        else:
            self._set_status("That folder does not exist yet.")

    def _copy(self, text: str, what: str) -> None:
        QtWidgets.QApplication.clipboard().setText(text)
        self._set_status(f"Copied {what}.")

    def _set_status(self, message: str) -> None:
        self.status_label.setText(message)
        self.status_label.setToolTip(message)


def create_panel(pane_tab=None) -> WebExportPanel:
    """Entry point called by houdini/python_panels/webexport.pypanel."""
    return WebExportPanel(pane_tab=pane_tab)


def _window_size() -> tuple[int, int]:
    """Room for about eight findings at Houdini's UI scale, and never more than the screen has."""
    width, height = (round(n * _ui_scale()) for n in WINDOW)
    screen = QtGui.QGuiApplication.primaryScreen()
    if screen is not None:
        room = screen.availableGeometry()
        width, height = min(width, round(room.width() * 0.9)), min(height, round(room.height() * 0.9))
    return width, height


def open_panel(interface_name: str = "web_export_panel") -> WebExportPanel | None:
    """The open panel, wherever the artist has put it, else a new window."""
    hou = _try_hou()
    desktop = hou.ui.curDesktop() if hou is not None and hasattr(getattr(hou, "ui", None), "curDesktop") else None
    if desktop is None:
        return None
    tabs = desktop.paneTabs()
    for tab in tabs:
        if tab.type() == hou.paneTabType.PythonPanel:
            iface = tab.activeInterface()
            if iface is not None and iface.name() == interface_name:
                tab.setIsCurrentTab()
                return tab.activeInterfaceRootWidget()

    iface = hou.pypanel.interfaces().get(interface_name)
    if iface is None:
        return None
    # Always a window of its own. Adding a Python tab to a pane has crashed Houdini 22.0.508, with SideFX's
    # own panels too, and in the Solaris desktop it would cover the scene graph a row selects in.
    window = desktop.createFloatingPanel(hou.paneTabType.PythonPanel)
    window.setSize(_window_size())
    window.setName("Web Export")
    tab = window.paneTabs()[0]
    tab.setActiveInterface(iface)
    tab.setIsCurrentTab()
    # Houdini may build the widget a moment later; then the panel that just came up is the one
    return tab.activeInterfaceRootWidget() or next(iter(_LIVE_PANELS), None)
