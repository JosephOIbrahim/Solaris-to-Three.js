"""Drive the Web Export UI inside a real Houdini window. scripts/test_houdini.py --gui starts it.

It is copied into a throwaway prefs folder as scripts/123.py, which Houdini runs at startup. From
there it works one step per tick of Houdini's own event loop, so the window draws between steps, and
it presses the real things: the shelf tools' own scripts and the panel's own buttons.

It writes WEBEXPORT_GUI_OUT/gui.json after every step (so a hang shows where it stopped), panel.png
and window.png, then closes the Houdini it runs in. It never touches a scene file.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback
import urllib.request

import hou

OUT = Path(os.environ["WEBEXPORT_GUI_OUT"])
REPO = Path(os.environ["WEBEXPORT_GUI_REPO"])
WEB = REPO / "stages" / "_gui_test"
TOOLS = ("webexport_add_node", "webexport_open_panel", "webexport_check", "webexport_export", "webexport_preview")
STATE = {"checks": [], "done": False, "step": "start", "houdini": hou.applicationVersionString()}
SERVERS = []
G = {}


def save():
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "gui.json").write_text(json.dumps(STATE, indent=1), encoding="utf-8", newline="\n")


def check(name, ok):
    STATE["checks"].append([str(name), bool(ok)])


def tool(name):
    """Run a shelf tool's own script, as a click on the shelf does."""
    exec(compile(hou.shelves.tool(name).script(), name, "exec"), {"kwargs": {"pane": None}, "hou": hou})


def web_files():
    return sorted(p.name for p in WEB.iterdir()) if WEB.is_dir() else []


def identity():
    import webexport
    check("webexport is loaded from the checkout under test",
          Path(webexport.__file__).resolve().is_relative_to(REPO.resolve()))
    kind = hou.nodeType(hou.lopNodeTypeCategory(), "mythandlogic::web_export::1.0")
    check("the node type is installed", kind is not None)
    library = Path(kind.definition().libraryFilePath()).resolve()
    check("the node comes from the checkout under test", library.is_relative_to(REPO.resolve()))
    check("the TAB menu entry is in the node", "Tools.shelf" in kind.definition().sections())
    check("every shelf tool is registered", all(hou.shelves.tool(t) for t in TOOLS))
    check("the panel is registered", "web_export_panel" in hou.pypanel.interfaces())


def scene():
    sys.path.insert(0, str(REPO / "tests" / "hou"))
    import karma_scene
    G["last"] = karma_scene.build(OUT / "tex")
    G["last"].setDisplayFlag(True)
    hou.setFrame(1)


def add_node():
    tool("webexport_add_node")
    made = [n for n in hou.node("/stage").children() if n.type().name().startswith("mythandlogic::web_export")]
    check(f"the shelf adds one Web Export node ({len(made)})", len(made) == 1)
    G["node"] = made[0]
    check("it is wired under the node that was displayed", made[0].inputs() and made[0].inputs()[0] == G["last"])
    made[0].parm("outdir").set(WEB.as_posix())
    for parm, on in (("fmt_usd", 0), ("fmt_gltf", 1), ("fmt_x3d", 0), ("fmt_usdz", 0)):
        made[0].parm(parm).set(on)


def open_panel():
    tool("webexport_open_panel")


def panel_ready():
    from webexport.panel import widget
    panels = list(widget._LIVE_PANELS)
    check(f"the shelf opens one report panel ({len(panels)})", len(panels) == 1)
    G["panel"] = panels[0]
    check("the panel is visible", panels[0].isVisible())
    check("the panel follows the new node", panels[0]._node == G["node"])


def press_check():
    G["before"] = web_files()
    G["panel"].btn_check.click()


def checked():
    snap = G["panel"]._snapshot
    check(f"Check fills the panel ({len(snap.reports)} report, error {snap.error!r})", len(snap.reports) == 1 and not snap.error)
    check("Check writes nothing", web_files() == G["before"])


def press_export():
    G["panel"].btn_export.click()


def exported():
    files = web_files()
    check(f"Export writes the .glb and its page ({files})",
          any(f.endswith(".glb") for f in files) and any(f.endswith(".html") for f in files))
    check("the node's own report says so too", "Export" in G["node"].parm("report").unexpandedString()
          or "Exported" in G["node"].parm("report").unexpandedString())
    G["panel"].grab().save(str(OUT / "panel.png"))
    hou.qt.mainWindow().grab().save(str(OUT / "window.png"))


def press_preview():
    from webexport import hou_node
    real = subprocess.Popen

    def remember(*args, **kwargs):  # so the server Preview starts can be stopped again
        process = real(*args, **kwargs)
        SERVERS.append(process)
        return process
    hou_node.subprocess.Popen = remember
    if hasattr(G["panel"], "_open_browser"):  # the panel serves its own page: keep the address the browser would get
        G["panel"]._open_browser = lambda url: G.__setitem__("opened", url)
    begin = time.time()
    try:
        G["panel"].btn_preview.click()
    finally:
        hou_node.subprocess.Popen = real
    STATE["previewSeconds"] = round(time.time() - begin, 2)
    check(f"Preview does not hold the window up ({STATE['previewSeconds']} s)", STATE["previewSeconds"] < 3)


def previewed():
    from webexport import hou_node
    if hasattr(G["panel"], "_open_browser"):
        url = G.get("opened", "http://127.0.0.1:0/preview-opened-nothing")
    else:
        url = hou_node._preview_url_for(G["node"], str(REPO))
    try:
        with urllib.request.urlopen(url, timeout=3) as reply:
            body = reply.read().decode("utf-8", "replace")
            check(f"Preview serves the exported page ({url.split('/', 3)[3]})",
                  reply.status == 200 and "solaris-three.js" in body)
    except OSError as exc:
        check(f"Preview serves the exported page ({url}: {exc})", False)


STEPS = [identity, scene, add_node, open_panel, panel_ready, press_check, checked,
         press_export, exported, press_preview, previewed]
PAUSE = 1.0  # seconds of ordinary event loop between steps
_next = [time.time() + 3.0, 0]


def finish():
    hou.ui.removeEventLoopCallback(tick)
    for server in SERVERS:
        server.kill()
    STATE["done"] = True
    save()
    hou.exit(0, suppress_save_prompt=True)


def tick():
    if time.time() < _next[0]:
        return
    index = _next[1]
    if index >= len(STEPS):
        finish()
        return
    STATE["step"] = STEPS[index].__name__
    save()
    try:
        STEPS[index]()
    except Exception:
        check(f"{STEPS[index].__name__}: {traceback.format_exc()[-1200:]}", False)
        _next[1] = len(STEPS)
    else:
        _next[1] = index + 1
    save()
    _next[0] = time.time() + PAUSE


if hou.isUIAvailable():
    save()
    hou.ui.addEventLoopCallback(tick)
