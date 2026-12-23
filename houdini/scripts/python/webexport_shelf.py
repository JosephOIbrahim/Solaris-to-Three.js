"""Houdini 22 shelf tool callbacks for Web Export (Solaris to three.js).

Copyright (c) 2026 Joseph O. Ibrahim. MIT.

Thin shell behind houdini/toolbar/webexport.shelf (blueprint principle 4). Every
export and loss-report decision lives in webexport.api and webexport.hou_node;
this module only locates LOP nodes, wires the HDA, and opens/drives the panel.
"""
from __future__ import annotations

import contextlib
from typing import Any

import hou

HDA_TYPE = "mythandlogic::web_export::1.0"
PANEL_INTERFACE = "web_export_panel"


def _is_lop_node(node) -> bool:
    if node is None:
        return False
    try:
        return node.type().category().name() == "Lop"
    except Exception:
        return False


def _is_web_export_node(node) -> bool:
    if not _is_lop_node(node):
        return False
    try:
        name = node.type().name()
        return name == HDA_TYPE or name.startswith("mythandlogic::web_export")
    except Exception:
        return False


def _status(message: str, severity=None) -> None:
    """Show a quiet status-bar message when the Houdini UI is running."""
    ui = getattr(hou, "ui", None)
    if ui is None or not hasattr(ui, "setStatusMessage"):
        return
    try:
        if severity is not None:
            ui.setStatusMessage(message, severity=severity)
        else:
            ui.setStatusMessage(message)
    except Exception:
        pass


def _holds_lops(node) -> bool:
    category = node.childTypeCategory() if node is not None else None  # None for a node with no network
    return category is not None and category.name() == "Lop"


def active_lop_network(kwargs: dict[str, Any] | None = None, create: bool = False):
    """Best Solaris LOP network: current pane's LOP pwd, selected node's parent, or /stage."""
    kwargs = kwargs or {}
    pane = kwargs.get("pane")
    if pane is not None and hasattr(pane, "pwd"):
        pwd = pane.pwd()
        if _holds_lops(pwd):
            return pwd

    for node in hou.selectedNodes():
        if _is_lop_node(node):
            return node.parent()
        if _holds_lops(node):
            return node

    ui = getattr(hou, "ui", None)
    if ui is not None and hasattr(ui, "paneTabOfType"):
        net_pane = ui.paneTabOfType(hou.paneTabType.NetworkEditor)
        if net_pane is not None and hasattr(net_pane, "pwd"):
            pwd = net_pane.pwd()
            if _holds_lops(pwd):
                return pwd

    stage = hou.node("/stage")
    if _holds_lops(stage):
        return stage

    obj = hou.node("/obj")
    if create and obj is not None:
        return obj.createNode("lopnet", "stage")
    return None


def find_lop_node(kwargs: dict[str, Any] | None = None):
    """Selected LOP node, else the display-flag node in the active LOP network."""
    for node in hou.selectedNodes():
        if _is_lop_node(node):
            return node
    net = active_lop_network(kwargs)
    if net is not None and hasattr(net, "displayNode"):
        disp = net.displayNode()
        if _is_lop_node(disp):
            return disp
    return None


def find_web_export_node(kwargs: dict[str, Any] | None = None):
    """Selected Web Export LOP, else a Web Export LOP in the active LOP network."""
    for node in hou.selectedNodes():
        if _is_web_export_node(node):
            return node
    net = active_lop_network(kwargs)
    if net is None:
        return None
    disp = net.displayNode() if hasattr(net, "displayNode") else None
    if _is_web_export_node(disp):
        return disp
    for child in net.children():
        if _is_web_export_node(child):
            return child
    return None


def add_web_export_node(kwargs: dict[str, Any] | None = None):
    """Create a Web Export LOP in /stage (or active LOP net), wired below the current LOP. One undo."""
    undos = getattr(hou, "undos", None)
    with undos.group("Add Web Export") if undos is not None else contextlib.nullcontext():
        return _add_web_export_node(kwargs)


def _add_web_export_node(kwargs):
    net = active_lop_network(kwargs, create=True)
    if net is None:
        _status("Web Export: could not find or create a Solaris LOP network.",
                getattr(hou.severityType, "Error", None))
        return None

    upstream = None
    for node in hou.selectedNodes():
        if _is_lop_node(node) and node.parent() == net and not _is_web_export_node(node):
            upstream = node
            break
    if upstream is None and hasattr(net, "displayNode"):
        disp = net.displayNode()
        if _is_lop_node(disp) and not _is_web_export_node(disp):
            upstream = disp

    try:
        export_node = net.createNode(HDA_TYPE, "web_export1")
    except Exception as exc:
        _status(f"Web Export: HDA {HDA_TYPE} is not installed ({exc}).",
                getattr(hou.severityType, "Error", None))
        return None

    if upstream is not None:
        export_node.setInput(0, upstream)
        if hasattr(export_node, "moveToGoodPosition"):
            export_node.moveToGoodPosition()
    elif hasattr(net, "layoutChildren"):
        net.layoutChildren([export_node])

    if hasattr(export_node, "setDisplayFlag"):
        export_node.setDisplayFlag(True)
    if hasattr(export_node, "setCurrent"):
        export_node.setCurrent(True, clear_all_selected=True)

    _status(f"Web Export: created {export_node.path()}"
            + (f" wired from {upstream.name()}." if upstream is not None else "."))
    return export_node


def open_report_panel(kwargs: dict[str, Any] | None = None, node=None):
    """Show the Web Export panel and point it at the node. None without a Houdini desktop."""
    from webexport.panel import open_panel

    panel_widget = open_panel(interface_name=PANEL_INTERFACE)
    if panel_widget is None:
        _status("Web Export: the panel needs the Houdini desktop.",
                getattr(hou.severityType, "Warning", None))
        return None
    target = node or find_web_export_node(kwargs) or find_lop_node(kwargs)
    if target is not None:
        panel_widget.set_target_node(target)
    return panel_widget


def _message(node) -> str:
    return node.parm("check_message").evalAsString() if node.parm("check_message") else ""


def check_stage(kwargs: dict[str, Any] | None = None):
    """Check the Web Export node, or any selected LOP, in the panel. Never writes files."""
    node = find_web_export_node(kwargs) or find_lop_node(kwargs)
    if node is None:
        _status("Web Export: select a node in /stage first.",
                getattr(hou.severityType, "Warning", None))
        return None
    panel_widget = open_report_panel(kwargs, node=node)
    if panel_widget is not None:
        panel_widget.run_check()
    elif _is_web_export_node(node):
        from webexport import hou_node
        hou_node.on_check({"node": node})
        _status(f"Web Export: checked {node.path()}. {_message(node)}".strip())
    return node


def export_stage(kwargs: dict[str, Any] | None = None):
    """Export from the Web Export node, in the panel. A format with a FIX FIRST writes nothing."""
    node = find_web_export_node(kwargs)
    if node is None:
        _status("Web Export: there is no Web Export node here. Add one from the shelf first.",
                getattr(hou.severityType, "Warning", None))
        return None
    panel_widget = open_report_panel(kwargs, node=node)
    if panel_widget is not None:
        panel_widget.run_export()
    else:
        from webexport import hou_node
        hou_node.on_export({"node": node})
        _status(f"Web Export: finished {node.path()}. {_message(node)}".strip())
    return node


def preview_viewer(kwargs: dict[str, Any] | None = None):
    """Show the last export in the panel, or in a browser when there is no panel."""
    node = find_web_export_node(kwargs)
    if node is None:
        _status("Web Export: there is no Web Export node here. Add one from the shelf first.",
                getattr(hou.severityType, "Warning", None))
        return None
    panel_widget = open_report_panel(kwargs, node=node)
    if panel_widget is not None:
        panel_widget.run_preview()
    else:
        from webexport import hou_node
        hou_node.on_preview({"node": node})
    return node


def show_shelf(kwargs: dict[str, Any] | None = None):
    """Put the Web Export shelf in the first shelf set on screen. Houdini keeps it there."""
    shelf = hou.shelves.shelves().get("web_export")
    sets = hou.ui.curDesktop().shelfDock().shelfSets()
    if shelf is None or not sets:
        _status("Web Export: no shelf set is showing. Turn one on, then try again.",
                getattr(hou.severityType, "Warning", None))
        return None
    if not any(s.name() == shelf.name() for group in sets for s in group.shelves()):
        sets[0].setShelves(tuple(sets[0].shelves()) + (shelf,))
    _status("Web Export: the shelf is in your shelf set.")
    return shelf


def run_preflight(kwargs: dict[str, Any] | None = None):
    """Run scripts/doctor.py checks from inside Houdini 22 and show a clear summary dialog."""
    import os
    from pathlib import Path
    import sys

    root = hou.getenv("WEBEXPORT_ROOT")
    if not root:
        root = str(Path(__file__).resolve().parents[3])
    scripts_dir = str(Path(root) / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)

    import doctor

    report = doctor.run_checks(Path(root))
    summary = doctor.render_report(report)
    ui = getattr(hou, "ui", None)
    if ui is not None and hasattr(ui, "displayMessage"):
        sev = (getattr(hou.severityType, "Message", None)
               if report["ok"] else getattr(hou.severityType, "Warning", None))
        try:
            ui.displayMessage(
                "Web Export Preflight Check: " + ("READY" if report["ok"] else "NEEDS ATTENTION"),
                details=summary,
                details_expanded=True,
                severity=sev,
                title="Web Export — Houdini 22 Preflight",
            )
        except TypeError:
            ui.displayMessage(summary, title="Web Export — Houdini 22 Preflight")
    else:
        print(summary)
    return report

