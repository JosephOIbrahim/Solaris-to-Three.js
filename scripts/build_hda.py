"""Build houdini/otls/web_export.hda, the Web Export LOP asset.

Run it with the oldest supported build, so newer builds can load what it writes:

    "C:/Program Files/Side Effects Software/Houdini 22.0.400/bin/hython.exe" -B \
        scripts/build_hda.py [--out <path>] [--keep-open]

The script is the source of truth for the asset: parameters, sections, callbacks and
the in-chain badge all live here, so a change to the node is a change to this file and a
rebuild, never a hand edit in Houdini. The HDA itself holds no logic: its buttons call
`webexport.hou_node` (blueprint principles 3 and 4).

What the 2026-11-11 probes on 22.0.400 settled, and this script relies on:
- `createDigitalAsset` leaves a subnet asset with no parameters and no `Tools.shelf`.
- Tools.shelf must be SideFX's shape, with no `<toolshelf>` wrapper, or the TAB entry
  silently disappears.
- A badge listed in MessageNodes reports only when it sits in the cook chain.
"""
from __future__ import annotations

import argparse
import os
import sys

import hou

TYPE = "mythandlogic::web_export::1.0"
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHELF = os.path.join(REPO, "tests", "hou", "web_export_tools.shelf")
DEFAULT_OUT = os.path.join(REPO, "houdini", "otls", "web_export.hda")
BADGE = "verdict_badge"
# the script inside the asset is two lines and calls the module, so no logic lives in the HDA
BADGE_CODE = """import hou
from webexport import hou_node
hou_node.badge(hou.pwd())
"""

# The page's settings, the most used first. Names are for good: scenes and scripts hold them. Labels are not.
WEB_SETTINGS = (
    # name, label, kind, default, help
    ("web_title", "Title", "string", "", "The page's title. Empty: the stage's file name."),
    ("web_camera", "Camera", "cam", "", "The camera the page opens with. Empty: the first on the stage."),
    ("web_exposure", "Exposure", "float", 0.0, "In stops, on top of the stage's own exposure."),
    ("web_bgblur", "Background Blur", "float", 0.35, "How soft the dome looks behind the scene."),
    ("web_showhud", "Show Title and Look Buttons", "toggle", True, "Off: the picture alone."),
    ("web_hudvs_limit", "Only These Variant Sets", "toggle", False, "Off: every variant set gets look buttons."),
    ("web_hudvs", "Look Buttons For", "string", "", "Variant set names, with a space or a comma between."),
    ("web_showproxy", "Show Proxy Geometry", "toggle", False, "Starts the USD viewer with proxy prims visible."),
)
NOT_CHECKED = "Not checked yet. Check reads the stage and writes nothing."


def lop_network():
    stage = hou.node("/stage")
    if isinstance(stage, hou.LopNetwork):
        return stage
    return hou.node("/obj").createNode("lopnet", "webexport_build", exact_type_name=True)


def build_contents(sub):
    """indirect input -> badge (in the cook chain) -> output0."""
    out = sub.node("output0") or sub.createNode("output", "output0", exact_type_name=True)
    out.parm("outputidx").set(0)
    # The badge is a Python Script LOP in the cook chain: it shows the verdict as a node
    # message, as a warning, so the stage stays in the viewport (Joe, 2026-12-23). The script is two lines and calls webexport.hou_node, so no logic
    # lives in the HDA.
    badge = sub.createNode("pythonscript", BADGE, exact_type_name=True)
    badge.parm("python").set(BADGE_CODE)
    badge.setInput(0, sub.indirectInputs()[0])
    out.setInput(0, badge)
    return badge


def parm_group():
    """The whole interface, built once in memory and set on the definition in one call."""
    ptg = hou.ParmTemplateGroup()

    # what you do
    for name, label, tip in (
            ("check", "Check", "Reads the stage and reports. Writes no files."),
            ("export", "Export", "Writes every format that nothing stops."),
            ("preview", "Preview", "Opens the last exported page.")):
        ptg.append(hou.ButtonParmTemplate(
            name, label, join_with_next=(name != "preview"), help=tip,
            script_callback=f"__import__('webexport.hou_node').hou_node.on_{name}(kwargs)",
            script_callback_language=hou.scriptLanguage.Python))

    # the answer. A label, so it can't be typed over; a button's callback writes the string it shows.
    # "block" is Houdini's message look: the text sits left under the buttons, and the label isn't drawn.
    ptg.append(hou.LabelParmTemplate("status_line", "Status", column_labels=('`chs("status")`',),
                                     tags={"sidefx::look": "block"}))
    ptg.append(hou.StringParmTemplate("status", "status", 1, default_value=(NOT_CHECKED,), is_hidden=True))
    ptg.append(hou.SeparatorParmTemplate("sep_answer"))

    # what goes out, and where
    formats = (
        ("fmt_usd", "USD Folder", "The whole stage. Opens in the project's viewer and in any USD app."),
        ("fmt_gltf", "glTF", "One file and a finished web page. Opens in any browser."),
        ("fmt_x3d", "X3D", "The open web standard. Opens in X3D viewers."),
        ("fmt_usdz", "USDZ", "One file for Quick Look on iPhone, iPad and Mac."))
    for name, label, tip in formats:
        ptg.append(hou.ToggleParmTemplate(name, label, default_value=True, help=tip,
                                          join_with_next=(name != formats[-1][0])))
    ptg.append(hou.StringParmTemplate("outdir", "Output Folder", 1,
                                      default_value=("$HIP/web_export",),
                                      string_type=hou.stringParmType.FileReference,
                                      file_type=hou.fileType.Directory,
                                      tags={"filechooser_mode": "write"}))

    # what can wait: both folders start closed, because every default in them is good
    ws = hou.FolderParmTemplate("websettings", "Page Settings", folder_type=hou.folderType.Collapsible)
    for name, label, kind, default, tip in WEB_SETTINGS:
        if kind == "toggle":
            ws.addParmTemplate(hou.ToggleParmTemplate(name, label, default_value=default, help=tip))
        elif kind == "float":
            ws.addParmTemplate(hou.FloatParmTemplate(name, label, 1, default_value=(default,),
                                                     min=0.0 if name == "web_bgblur" else -5.0,
                                                     max=1.0 if name == "web_bgblur" else 5.0, help=tip))
        elif kind == "cam":
            ws.addParmTemplate(hou.StringParmTemplate(
                name, label, 1, default_value=(default,), help=tip,
                tags={"sidefx::usdpathtype": "prim",
                      "script_action": "import loputils\nloputils.selectPrimsInParm(kwargs, False)",
                      "script_action_icon": "BUTTONS_reselect"}))
        else:
            text = hou.StringParmTemplate(name, label, 1, default_value=(default,), help=tip)
            if name == "web_hudvs":
                text.setConditional(hou.parmCondType.DisableWhen, "{ web_hudvs_limit == 0 }")
            ws.addParmTemplate(text)
    ptg.append(ws)

    report = hou.FolderParmTemplate("report_folder", "Full Report", folder_type=hou.folderType.Collapsible)
    report.addParmTemplate(hou.StringParmTemplate("report", "Report", 1, default_value=("",), is_label_hidden=True,
                                                  tags={"editor": "1", "editorlines": "10-40"}))
    for name in ("check_verdict", "check_enable"):
        report.addParmTemplate(hou.IntParmTemplate(name, name, 1, default_value=(0,), is_hidden=True))
    report.addParmTemplate(hou.StringParmTemplate("check_message", "check_message", 1,
                                                  default_value=("",), is_hidden=True))
    ptg.append(report)
    return ptg


def build(out_path, keep_open=False):
    net = lop_network()
    for stale in ("web_export", "web_export_build"):
        old = net.node(stale)
        if old:
            old.destroy()
    sub = net.createNode("subnet", "web_export", exact_type_name=True)
    build_contents(sub)

    if os.path.exists(out_path):
        hou.hda.uninstallFile(out_path)
        os.remove(out_path)
    node = sub.createDigitalAsset(name=TYPE, hda_file_name=out_path, description="Web Export",
                                  min_num_inputs=1, max_num_inputs=1, create_backup=False)
    definition = node.type().definition()
    if not definition:
        raise RuntimeError("createDigitalAsset produced no definition")
    definition.enableCreateBackups(False)

    definition.setParmTemplateGroup(parm_group(), rename_conflicting_parms=False, create_backup=False)
    definition.setIcon("webexport")
    with open(SHELF, encoding="utf-8") as f:
        definition.addSection("Tools.shelf", f.read())
    definition.addSection("MessageNodes", BADGE)
    definition.addSection("Help", HELP)
    definition.setUserInfo(f"Built by scripts/build_hda.py from {os.path.basename(REPO)}; "
                           f"houdini {hou.applicationVersionString()}")
    definition.save(definition.libraryFilePath(), template_node=node, create_backup=False)

    readback = {
        "type": str(node.type().name()),
        "path": out_path,
        "sections": sorted(definition.sections().keys()),
        "parms": [t.name() for t in definition.parmTemplateGroup().entries()],
        "tools": list(definition.tools().keys()),
        "inputs": (definition.minNumInputs(), definition.maxNumInputs()),
        "backups": [f for f in os.listdir(os.path.dirname(out_path)) if "backup" in f.lower()],
    }
    if not keep_open:
        node.destroy()
    return readback


HELP = """= Web Export =

Takes a Solaris stage to the web, and tells you first what will look different there.

* **Check** reads the stage and writes no files.
* **Export** writes every format that nothing stops.
* **Preview** opens the last exported page.

**Status** has the answer. The Web Export panel lists each thing to fix, by its name in your scene.
"""


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build houdini/otls/web_export.hda")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--keep-open", action="store_true", help="leave the built node in the session")
    a = ap.parse_args(argv)
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    info = build(a.out, a.keep_open)
    import json
    print(json.dumps(info, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
