"""The real panel widget on a stand-in Solaris network: PySide6 and usd-core, no Houdini.

    pip install PySide6 usd-core
    python -m unittest tests.test_webexport_panel -v

It proves the panel's own behaviour. How it docks, scales and embeds a page is Houdini's to answer.
"""
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

try:
    from PySide6 import QtCore, QtTest, QtWidgets
    from pxr import Usd
except ImportError:
    QtWidgets = None

CLEAN = ROOT / "fixtures" / "stage" / "shot.usda"
DIRTY = ROOT / "fixtures" / "stage-dirty" / "dirty.usda"
WEB_EXPORT = "mythandlogic::web_export::1.0"


class Parm:
    def __init__(self, value):
        self.value, self.sets = value, 0

    def eval(self):
        return self.value

    def evalAsString(self):
        return str(self.value)

    def unexpandedString(self):
        return str(self.value)

    def set(self, value):
        self.value, self.sets = value, self.sets + 1


class Node:
    def __init__(self, network, path, kind, stage, source=None, **parms):
        self._network, self._path, self._kind, self._stage, self._source = network, path, kind, stage, source
        self.parms = {name: Parm(value) for name, value in parms.items()}
        self.cooks = 0

    def path(self): return self._path
    def parent(self): return self._network
    def parm(self, name): return self.parms.get(name)
    def stage(self, output_index=0): return self._stage
    def cook(self, force=False): self.cooks += 1

    def type(self):
        return types.SimpleNamespace(name=lambda: self._kind, category=lambda: types.SimpleNamespace(name=lambda: "Lop"))

    def inputConnections(self):
        return [types.SimpleNamespace(inputNode=lambda: self._source, outputIndex=lambda: 0)] if self._source else []


@unittest.skipIf(QtWidgets is None, "needs PySide6 and usd-core")
class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        # Before setUp patches sys.modules: a module first imported under the patch is dropped with it,
        # and the next test then runs on two copies of the package.
        import webexport.panel.widget  # noqa: F401
        import webexport.preview  # noqa: F401

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "web"
        self.network = mock.Mock()
        self.selected = []
        fake = types.ModuleType("hou")
        fake.selectedNodes = lambda: self.selected
        fake.node = lambda _path: None
        fake.OperationFailed = RuntimeError
        fake.text = types.SimpleNamespace(expandString=lambda s: s)
        fake.getenv = lambda _name: str(ROOT)
        import webexport
        sys.modules.pop("webexport.hou_node", None)
        for patch in (mock.patch.dict(sys.modules, {"hou": fake}), mock.patch.dict(os.environ, {"WEBEXPORT_NO_BROWSER": "1"})):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(lambda: (sys.modules.pop("webexport.hou_node", None), vars(webexport).pop("hou_node", None)))
        from webexport import preview
        from webexport.panel import widget
        self.addCleanup(preview.stop_all)
        self.widget = widget
        self.panel = widget.WebExportPanel()
        self.addCleanup(self.panel.deleteLater)

    def export_node(self, fixture=CLEAN):
        source = Node(self.network, "/stage/shot", "sublayer", Usd.Stage.Open(str(fixture)))
        return Node(self.network, "/stage/web_export1", WEB_EXPORT, None, source, outdir=str(self.out), report="",
                    fmt_usd=1, fmt_gltf=1, fmt_x3d=0, fmt_usdz=0, web_title="Hero", web_camera="", web_hudvs="",
                    web_hudvs_limit=0, web_showproxy=0, web_showhud=1, web_bgblur=0.35, web_exposure=0.0,
                    check_verdict=0, check_message="", check_enable=0)

    def names(self):
        body = self.panel.scroll.widget()
        return [b.text() for b in body.findChildren(QtWidgets.QPushButton) if b.objectName() == "Thing"]

    def test_check_reads_the_input_writes_the_node_and_lists_each_problem_once(self):
        node = self.export_node(DIRTY)
        self.panel.set_target_node(node, auto_check=True)
        self.assertEqual(self.panel.head_label.text(), "Fix 6 things first.")
        self.assertEqual(sorted(self.names()), sorted(["nowhere.usd", "wood.png", "skin.<UDIM>.exr", "rust.rat",
                                                       "sky.exr", "/scene/geo/nouv"]))
        self.assertFalse(self.panel.btn_export.isEnabled())
        self.assertEqual(node.parm("check_verdict").eval(), 2)
        self.assertIn("LOSS REPORT", node.parm("report").eval())
        self.assertEqual(node.parm("check_message").eval(), "Fix 6 things first. Every format is held back.")
        self.assertFalse(self.out.exists())

    def test_the_look_survives_houdinis_style_sheet_on_the_root(self):
        self.panel.set_target_node(self.export_node(), auto_check=True)
        self.panel.setStyleSheet("QLabel { font-size: 12px; } QWidget { color: red; }")  # what Houdini does
        self.panel.show()
        QtWidgets.QApplication.processEvents()
        head, sub = self.panel.head_label, self.panel.sub_label
        self.assertGreater(head.fontInfo().pixelSize(), 2 * sub.fontInfo().pixelSize())
        self.assertEqual([b.text() for b in (self.panel.btn_check, self.panel.btn_export, self.panel.btn_preview)
                          if b.isDefault()], ["Export"])

    def test_a_wide_pane_keeps_the_marks_near_the_words(self):
        self.panel.resize(1800, 500)
        self.panel.show()
        QtWidgets.QApplication.processEvents()
        self.assertLessEqual(self.panel.scroll.width(), self.widget.MEASURE)

    def test_opening_never_adds_a_tab_to_a_pane(self):
        desktop = mock.MagicMock()
        desktop.paneTabs.return_value = []
        fake = mock.MagicMock()
        fake.ui.curDesktop.return_value, fake.ui.paneTabs.return_value = desktop, []
        fake.ui.globalScaleFactor.return_value = 3.0
        with mock.patch.dict(sys.modules, {"hou": fake}):
            self.widget.open_panel()
        desktop.createFloatingPanel.assert_called_once()
        width, height = desktop.createFloatingPanel.return_value.setSize.call_args.args[0]
        room = QtWidgets.QApplication.primaryScreen().availableGeometry()
        self.assertTrue(width < room.width() and height < room.height(), "bigger than the screen")

    def houdini_window(self, stop_at=None):
        """Houdini's progress window, with Esc pressed when a text starting with stop_at is shown."""
        hou, shown = sys.modules["hou"], []

        class Interrupted(Exception):
            pass

        class Operation:
            def __init__(self, *_args, **_kwargs): pass
            def __enter__(self): return self
            def __exit__(self, *exc): shown.append("closed")

            def updateLongProgress(self, fraction, text):
                shown.append(text)
                if stop_at and text.startswith(stop_at):
                    raise Interrupted

        hou.isUIAvailable, hou.InterruptableOperation, hou.OperationInterrupted = lambda: True, Operation, Interrupted
        return shown

    def test_check_says_what_it_is_doing(self):
        shown = self.houdini_window()
        self.panel.set_target_node(self.export_node(), auto_check=True)
        self.assertEqual([t for t in shown if "(" not in t],
                         ["Looking through the scene", "Checking USD Folder", "Checking glTF",
                          "closed"])
        self.assertEqual(self.panel.head_label.text(), "Ready to export.")
        self.assertIn("mesh", self.panel.facts_label.text())

    def on_paint(self, widget, label, seen):
        """Notes what label says each time widget paints."""
        class Watch(QtCore.QObject):
            def eventFilter(self, _widget, event):
                if event.type() == QtCore.QEvent.Type.Paint:
                    seen.append(label.text())
                return False
        watch = Watch(widget)
        widget.installEventFilter(watch)

    def test_the_words_are_painted_before_the_first_long_call(self):
        self.panel.set_target_node(self.export_node())
        self.panel.show()
        QtWidgets.QApplication.processEvents()
        seen, real = [], self.widget.api.check
        self.on_paint(self.panel, self.panel.head_label, seen)

        def check(*args, **kwargs):
            seen.append("work")
            return real(*args, **kwargs)
        with mock.patch.object(self.widget.api, "check", check):
            self.panel.start("Check")
        self.assertEqual(seen[seen.index("work") - 1], "Checking.")
        self.assertEqual(self.panel.head_label.text(), "Ready to export.")

    def test_a_panel_that_just_opened_paints_before_it_works(self):
        self.panel.set_target_node(self.export_node())
        with mock.patch.object(self.panel, "_run") as run:
            self.panel.start("Check")
            self.panel.start("Check")  # a second click in between
            run.assert_not_called()
            self.panel.show()
            QtTest.QTest.qWait(400)
            run.assert_called_once_with("Check")
        from webexport import hou_node
        self.assertFalse(hou_node.at_work())

    def test_a_button_on_the_node_says_what_it_is_doing(self):
        from webexport import hou_node
        from webexport.panel import notice
        node = self.export_node()
        self.houdini_window()
        hou = sys.modules["hou"]
        hou.qt = mock.Mock(mainWindow=lambda: None)
        said = []
        with mock.patch.object(hou, "node", lambda _path: node, create=True), \
             mock.patch.object(notice.Notice, "say", lambda _self, text, _f=0: said.append(text)):
            hou_node.on_check({"node": node})
            self.assertEqual(said, [])  # not before its window has painted
            QtTest.QTest.qWait(1000)
        self.assertIn("Checking glTF", said)
        self.assertFalse(notice._notice.isVisible())
        self.assertEqual(node.parm("check_message").eval().split(".")[0], "Ready to export")
        with mock.patch.object(hou, "node", lambda _path: None, create=True), \
             mock.patch.object(self.widget.api, "check") as check:
            hou_node.on_check({"node": node})  # deleted before the work starts
            QtTest.QTest.qWait(400)
        check.assert_not_called()
        self.assertFalse(hou_node.at_work())

    def test_a_closed_panel_is_never_taken_for_the_new_one(self):
        fake = mock.MagicMock()  # self.panel stands for the closed one, still alive
        fake.ui.paneTabs.return_value, fake.ui.globalScaleFactor.return_value = [], 1.0
        window = fake.ui.curDesktop.return_value.createFloatingPanel.return_value
        window.paneTabs.return_value.__getitem__.return_value.activeInterfaceRootWidget.return_value = None
        with mock.patch.dict(sys.modules, {"hou": fake}):
            self.assertIsNone(self.widget.open_panel())

    def test_stopping_while_gltf_is_built_writes_nothing(self):
        node = self.export_node()
        node.parms["fmt_usd"].value = 0
        self.panel.set_target_node(node)
        with mock.patch("webexport.progress.INTERVAL", -1):
            self.houdini_window("Writing glTF (")
            self.panel.run_export()
        self.assertEqual(self.panel.status_label.text(), "Export stopped. Nothing was written.")
        self.assertFalse(self.out.exists())

    def test_stopping_a_check_keeps_the_last_answer(self):
        node = self.export_node(DIRTY)
        node.parms["status"] = Parm("")
        self.panel.set_target_node(node, auto_check=True)
        before = (node.parms["report"].value, node.parms["check_verdict"].value, self.names())
        self.assertEqual(self.houdini_window("Checking glTF"), [])
        self.panel.run_check()
        self.assertEqual(self.panel.head_label.text(), "Fix 6 things first.")
        self.assertEqual((node.parms["report"].value, node.parms["check_verdict"].value, self.names()), before)
        self.assertEqual(self.panel.status_label.text(), "Check stopped. The answer shown is from before.")
        self.assertEqual(node.parms["status"].value, self.panel.status_label.text())
        self.houdini_window()
        self.panel.run_check()  # and it can run again
        self.assertIn("Checked at", self.panel.status_label.text())

    def test_stopping_an_export_never_leaves_half_a_format(self):
        node = self.export_node()
        self.panel.set_target_node(node)
        self.houdini_window("Writing USD Folder")
        self.panel.run_export()
        self.assertEqual(self.panel.status_label.text(), "Export stopped. Nothing was written.")
        self.assertFalse(self.out.exists() and any(self.out.iterdir()))
        with mock.patch("webexport.progress.INTERVAL", -1):  # every tick reaches the window
            self.houdini_window("Writing USD Folder (")
            self.panel.run_export()
        self.assertEqual(self.panel.status_label.text(), "Export stopped. USD Folder was written, glTF not.")
        self.assertTrue(list(self.out.glob("*.usda")))
        self.assertFalse(list(self.out.glob("*.glb")))

    def test_a_click_while_it_works_does_nothing(self):
        node = self.export_node()
        self.panel.set_target_node(node)
        from webexport import hou_node
        with hou_node.working("Check"), mock.patch.object(self.widget.api, "check") as check:
            self.panel.run_check()
            hou_node.on_check({"node": node})
        check.assert_not_called()
        self.assertFalse(hou_node.at_work())

    def test_a_second_click_brings_back_the_window_that_is_open(self):
        fake, open_tabs = mock.MagicMock(), []
        desktop = fake.ui.curDesktop.return_value
        # As measured in 22.0.508: only hou.ui lists a floating tab.
        desktop.paneTabs.return_value = desktop.floatingPaneTabs.return_value = []
        fake.ui.paneTabs.side_effect = lambda: tuple(open_tabs)
        fake.ui.globalScaleFactor.return_value = 1.0
        tab = desktop.createFloatingPanel.return_value.paneTabs.return_value.__getitem__.return_value
        tab.type.return_value = fake.paneTabType.PythonPanel
        tab.activeInterface.return_value.name.return_value = "web_export_panel"
        tab.activeInterfaceRootWidget.return_value = self.panel
        with mock.patch.dict(sys.modules, {"hou": fake}):
            self.widget.open_panel()
            open_tabs.append(tab)
            self.panel.showMinimized()
            with mock.patch.object(self.panel, "raise_") as front:
                self.assertIs(self.widget.open_panel(), self.panel)
        desktop.createFloatingPanel.assert_called_once()
        front.assert_called_once()
        self.assertFalse(self.panel.isMinimized())

    def test_nothing_goes_to_jev_unless_asked(self):
        node, census = self.export_node(DIRTY), self.widget.api.web_census
        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "x"}), mock.patch.object(census.jev, "ask") as ask:
            self.panel.set_target_node(node, auto_check=True)
            from webexport import hou_node
            hou_node.on_check({"node": node})
            ask.assert_not_called()
            ask.return_value = (None, "")
            self.panel.cb_jev.setChecked(True)
            self.panel.run_check()
            ask.assert_called_once()
            sent = str(ask.call_args.args)
            self.assertIn("ND_image_color3", sent)
            self.assertNotIn("/scene", sent)
            self.assertNotIn("wood.png", sent)

    def test_no_python_reference_to_a_qt_style(self):
        # Qt deletes a style when a host changes its sheet; a Python wrapper left behind crashes Houdini
        source = (Path(self.widget.__file__)).read_text(encoding="utf-8")
        self.assertNotRegex(source, r"\.style\(\)\.")

    def test_a_prim_row_selects_in_the_network_and_a_file_row_copies(self):
        self.panel.set_target_node(self.export_node(DIRTY), auto_check=True)
        by_name = {f.things[0]: f for f in self.panel._snapshot.findings if f.severity == "blocks"}
        self.panel._pick(by_name["/scene/geo/nouv"])
        self.network.setSelection.assert_called_once_with(["/scene/geo/nouv"])
        self.panel._pick(by_name["D:/textures/wood.png"])
        self.assertEqual(QtWidgets.QApplication.clipboard().text(), "D:/textures/wood.png")

    def test_loading_a_node_sets_nothing_and_an_edit_sets_only_its_own_parm(self):
        node = self.export_node()
        self.panel.set_target_node(node)
        self.assertEqual(self.panel._selected_formats(), ["usd_folder", "gltf"])
        self.assertEqual(self.panel.ws_title.text(), "Hero")
        self.panel.format_buttons["x3d"].click()
        self.panel.ws_exposure.setValue(1.5)
        self.assertEqual({n: p.value for n, p in node.parms.items() if p.sets}, {"fmt_x3d": 1, "web_exposure": 1.5})

    def test_an_edit_on_the_node_survives_the_panel(self):
        node = self.export_node()
        self.panel.set_target_node(node)
        node.parms["web_title"].value, node.parms["web_bgblur"].value = "Edited on the node", 0.333
        self.panel.format_buttons["x3d"].click()
        self.assertEqual(node.parm("web_title").eval(), "Edited on the node")
        with mock.patch.object(self.widget.api, "export", return_value=[]) as export:
            self.panel.run_export()
        self.assertEqual((export.call_args[0][3].title, export.call_args[0][3].backgroundBlur), ("Edited on the node", 0.333))
        self.assertEqual(node.parms["web_bgblur"].sets, 0)

    def test_a_deleted_node_or_a_new_scene_clears_the_answer(self):
        for lose in (lambda n: setattr(n, "type", mock.Mock(side_effect=RuntimeError("deleted"))),
                     lambda _n: self.panel._on_hip_event("hipFileEventType.AfterClear")):
            node = self.export_node(DIRTY)
            self.panel.set_target_node(node, auto_check=True)
            lose(node)
            self.panel.run_check()
            self.assertEqual((self.panel.head_label.text(), self.names()), ("Pick a node in /stage.", []))

    def test_another_node_never_shows_the_last_nodes_answer(self):
        self.panel.set_target_node(self.export_node(DIRTY), auto_check=True)
        other = Node(self.network, "/stage/shot", "sublayer", Usd.Stage.Open(str(CLEAN)))
        self.panel.on_node_path_changed(other)
        self.assertEqual((self.panel.head_label.text(), self.names()), ("Not checked yet.", []))
        self.assertFalse(self.panel.add_button.isHidden())
        self.panel.run_check()  # any LOP can be checked, with nothing written to it
        self.assertEqual(self.panel.head_label.text(), "Ready to export.")

    def test_an_empty_input_and_no_formats_say_what_to_do(self):
        node = self.export_node()
        node._source = None
        self.panel.set_target_node(node, auto_check=True)
        self.assertEqual(self.panel.head_label.text(), "Connect the node's input.")
        for button in self.panel.format_buttons.values():
            button.setChecked(False)
        self.panel.run_export()
        self.assertEqual(self.panel.head_label.text(), "Turn on a format.")

    def test_export_then_preview_from_a_folder_outside_the_repo(self):
        self.panel.set_target_node(self.export_node())
        self.panel.run_preview()
        self.assertIn("Export glTF first", self.panel.status_label.text())
        self.panel.run_export()
        self.assertEqual(self.panel.head_label.text(), "Exported.")
        self.assertTrue(list(self.out.glob("*.glb")))
        with mock.patch.object(self.panel, "_open_browser") as browser:
            self.panel.run_preview()
        self.assertRegex(browser.call_args[0][0], r"^http://127\.0\.0\.1:\d+/\w+\.html$")
        self.assertFalse([a.text() for a in self.panel.btn_more.menu().actions() if "review" in a.text()])
        self.assertRegex(self.panel.status_label.text(), r"Exported \d\d \w+ at \d\d:\d\d")

    def test_a_failure_is_shown_and_reaches_the_node(self):
        node = self.export_node()
        self.panel.set_target_node(node)
        with mock.patch.object(self.widget.api, "check", side_effect=ValueError("bad stage")):
            self.panel.run_check()
        self.assertEqual(self.panel.sub_label.text(), "Check: bad stage")
        self.assertEqual(node.parm("check_verdict").eval(), 2)


if __name__ == "__main__":
    unittest.main()
