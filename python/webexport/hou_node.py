"""hou_node.py: the only module in webexport that imports hou.

The Web Export HDA's buttons call these functions, and nothing else lives here. Every
decision about what an export means is in webexport.api (blueprint principles 3 and 4).
The functions read the node's parameters, call the API, and write the answer back into
the node's own parameters, so the report is data first and text second (principle 5).

    on_check(kwargs)    Check: the report only. Writes nothing, ever.
    on_export(kwargs)   Export: the report, then the folder when nothing blocks.
    on_preview(kwargs)  Preview: start the repo's server on a free port and open it.

The in-chain badge reads three hidden parameters this module writes: `check_verdict`
(0 GO, 1 GO WITH NOTES, 2 FIX FIRST), `check_message` (what the checks found, in the
panel's words) and `check_enable`. `status` is the line the artist reads. A button writes it;
the cook never does, because a node that sets its own parameter while cooking cooks again.
"""
from __future__ import annotations

import contextlib
from datetime import datetime
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from time import monotonic
import webbrowser

import hou  # the one place this is allowed

from . import preview
from .progress import Cancelled, watched

PORT = int(os.environ.get("WEBEXPORT_PORT", "5180"))  # 5180 is the repo default; tests use their own
VERDICT_CODE = {"GO": 0, "GO, WITH NOTES": 1, "FIX FIRST": 2}


def _repo_root(node) -> str:
    """WEBEXPORT_ROOT from the package, the node's own module path, or the installed copy."""
    root = hou.getenv("WEBEXPORT_ROOT")
    if root:
        return root
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # .../python
    return os.path.dirname(here)


def incoming_stage(node):
    """The stage on input 0. Read it there, never from node.stage(): the asset may not have cooked."""
    conns = node.inputConnections()
    if not conns:
        return None
    c = conns[0]
    return c.inputNode().stage(output_index=c.outputIndex())


def web_settings(node):
    """The seven /WebSettings values, as the core's WebSettings."""
    from webexport.settings import WebSettings
    limit_parm = node.parm("web_hudvs_limit")
    if limit_parm is not None and not limit_parm.eval():
        hud_sets = None
    else:
        hub = node.parm("web_hudvs")
        raw = hub.evalAsString() if hub else ""
        hud_sets = [s.strip() for s in raw.replace(",", " ").split()] or None
    return WebSettings(
        title=(node.parm("web_title").evalAsString() or None) if node.parm("web_title") else None,
        camera=(node.parm("web_camera").evalAsString() or None) if node.parm("web_camera") else None,
        hudVariantSets=hud_sets,
        showProxy=bool(node.parm("web_showproxy").eval()) if node.parm("web_showproxy") else False,
        backgroundBlur=float(node.parm("web_bgblur").eval()) if node.parm("web_bgblur") else 0.35,
        exposureOffset=float(node.parm("web_exposure").eval()) if node.parm("web_exposure") else 0.0,
        showHud=bool(node.parm("web_showhud").eval()) if node.parm("web_showhud") else True,
    )


def _put(node, parm_name, value):
    p = node.parmparent().parm(parm_name) if hasattr(node, "parmparent") else None
    p = p or node.parm(parm_name)
    if p:
        p.set(value)


def _no_undo():
    """The report is an answer, not an edit: Ctrl+Z after a Check must undo the artist's last change."""
    undos = getattr(hou, "undos", None)
    return undos.disabler() if undos is not None else contextlib.nullcontext()


_at_work = False


_starting = 0.0  # until when a click counts as one already waiting to start


def start_soon(widget, work) -> None:
    """Run work once the widget has painted. A second click in between does nothing.

    The wait ends by itself, so a window closed in between can't leave the buttons dead.
    """
    from .panel.notice import GIVE_UP, when_painted

    def go():
        global _starting
        _starting = 0.0
        work()
    global _starting
    _starting = monotonic() + GIVE_UP / 1000 + 1
    when_painted(widget, go)


def at_work() -> bool:
    """True while a check or an export runs, or is about to. Houdini can handle a click during either."""
    return _at_work or monotonic() < _starting


@contextlib.contextmanager
def working(name, say=None):
    """Let Esc stop a check or an export, by raising progress.Cancelled. say(text, fraction) shows how far it is.

    Houdini's own progress window reads Esc. It did not appear in 22.0.508, so it can't be what shows the progress.

    Everything stays on Houdini's thread, which owns the stage. Without a UI there is nothing to show.
    """
    global _at_work
    _at_work = True
    try:
        if not getattr(hou, "isUIAvailable", bool)():
            yield
            return
        with hou.InterruptableOperation("Press Esc to stop", long_operation_name=name, open_interrupt_dialog=True) as op:
            def show(text, fraction):
                if say is not None:
                    say(text, fraction)
                try:
                    op.updateLongProgress(fraction, text)
                except hou.OperationInterrupted:
                    return True
                return False
            with watched(show):
                yield
    finally:
        _at_work = False


def stopped(node, action: str, exc: Cancelled) -> str:
    """Say on the node that it was stopped. The report and the badge keep the last full answer."""
    from .panel.model import stopped_text
    text = stopped_text(action, exc.written, formats_for(node), bool(node.parm("check_message") and node.parm("check_message").evalAsString()))
    if node.parm("status"):  # an older asset answers in the report, which holds the last full answer
        with _no_undo():
            _put(node, "status", text)
    return text


def _say(node, text):
    """Answer in the node's Status line, and leave the report alone. An asset built before it had a
    Status line answers in the report, as it used to."""
    _put(node, "status" if node.parm("status") else "report", text)


def publish(node, reports, headline=""):
    """Write the report text and the hidden verdict the badge reads."""
    with _no_undo():
        _publish(node, reports, headline)


def _publish(node, reports, headline):
    from .findings import group
    from .panel.model import answer
    text = "\n\n".join(r.render_text() for r in reports) if reports else "No stage to report on."
    if headline:
        text = headline + "\n\n" + text
    _put(node, "report", text)
    worst = max((VERDICT_CODE.get(r.verdict, 0) for r in reports), default=0)
    _put(node, "check_verdict", worst)
    # The badge warns with this message, so it says what the checks found and never that an
    # export went well: some formats can be written while another is held back.
    message = " ".join(answer(group(reports), reports)) if reports else ""
    _put(node, "check_message", message)
    now = datetime.now().strftime("%H:%M")  # the stage can change after this, and Status does not follow it
    _put(node, "status", f"{headline} {message} ({now})".strip() if reports else headline or text)
    _put(node, "check_enable", 1 if worst else 0)


# the asset's format toggles, and the formats the core can write today
FORMAT_PARMS = {"usd_folder": "fmt_usd", "gltf": "fmt_gltf", "x3d": "fmt_x3d", "usdz": "fmt_usdz"}


def formats_for(node) -> list[str]:
    """The formats whose toggles are on, in the core's order. At least the USD folder."""
    from webexport.api import FORMATS
    chosen = [fmt for fmt in FORMATS
              if node.parm(FORMAT_PARMS[fmt]) and node.parm(FORMAT_PARMS[fmt]).eval()]
    return chosen or ["usd_folder"]


def _refresh_badge(node):
    """Cook once, so the in-chain badge reports now rather than at some later cook."""
    try:
        node.cook(force=True)
    except hou.OperationFailed:
        pass  # something upstream does not cook; the report already says what the checks found


def _out_dir(node) -> str:
    """Resolved export directory. evalAsString() already expands Houdini variables."""
    parm = node.parm("outdir")
    if parm is not None:
        return parm.evalAsString()
    return hou.text.expandString("$HIP/web_export")


def _publish_error(node, action: str, exc: Exception):
    """Record an unexpected failure loudly on the node so a stale GO verdict never remains."""
    msg = f"Error: {exc}"
    with _no_undo():
        _put(node, "report", f"{action}: {msg}")
        _put(node, "check_verdict", VERDICT_CODE["FIX FIRST"])
        _put(node, "check_message", msg)
        _put(node, "check_enable", 1)
        if node.parm("status"):
            _put(node, "status", f"{action} did not work: {exc}")
    _refresh_badge(node)


def _with_notice(node, action: str, work) -> None:
    """work(node, say), behind a small window that says what is going on. Without a UI: work, now."""
    if at_work():
        return
    if not getattr(hou, "isUIAvailable", bool)():
        work(node, None)
        return
    from .panel.notice import notice
    path, window = node.path(), notice(action, hou.qt.mainWindow())

    def go():
        try:
            live = hou.node(path)  # it can be deleted, or its scene closed, before the window has painted
            if live is not None:
                work(live, window.say)
        finally:
            window.hide()
    start_soon(window, go)


def on_check(kwargs):
    """The report only. This function never writes a file."""
    _with_notice(kwargs["node"], "Check", _check)


def _check(node, say):
    from webexport import api
    stage = incoming_stage(node)
    if stage is None:
        publish(node, [], "Check: nothing is connected to the input.")
        return
    try:
        with working("Web Export: Check", say):
            reports = api.check(stage, formats_for(node), jev_on=api.ASK_JEV)
    except Cancelled as exc:
        stopped(node, "Check", exc)
        return
    except Exception as exc:
        _publish_error(node, "Check", exc)
        return
    publish(node, reports)
    _refresh_badge(node)


def on_export(kwargs):
    """Write the folder when nothing blocks, then show the result in the same report."""
    _with_notice(kwargs["node"], "Export", _export)


def _export(node, say):
    from webexport import api
    stage = incoming_stage(node)
    if stage is None:
        publish(node, [], "Export: nothing is connected to the input.")
        return
    out_dir = _out_dir(node)
    try:
        with working("Web Export: Export", say):
            results = api.export(stage, formats_for(node), out_dir, web_settings(node), jev_on=api.ASK_JEV)
    except Cancelled as exc:
        stopped(node, "Export", exc)
        return
    except Exception as exc:
        _publish_error(node, "Export", exc)
        return
    wrote = [r for r in results if r.files]
    headline = (f"Export: wrote {sum(len(r.files) for r in wrote)} file(s) to {out_dir}."
                if wrote else "Export: nothing was written (see the report).")
    publish(node, [r.report for r in results], headline)
    _refresh_badge(node)


def port_free(port=PORT) -> bool:
    """Bind, not connect: connect waits two seconds on a refused port on this machine."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def badge(node):
    """The in-chain Python Script LOP's cook: render the hidden verdict as a node message.

    Both FIX FIRST and GO, WITH NOTES raise hou.NodeWarning; GO says nothing. A warning lets the
    stage through, so what needs fixing stays in the viewport (Joe, 2026-12-23, in place of the
    error chosen on 2026-11-11). Holding a file back is export's job, not the cook's. The code
    lives here, not in the HDA (principle 4).
    """
    parent = node.parent()
    code = parent.parm("check_verdict").eval() if parent.parm("check_verdict") else 0
    message = parent.parm("check_message").evalAsString() if parent.parm("check_message") else ""
    if code >= VERDICT_CODE["FIX FIRST"]:
        raise hou.NodeWarning(message or "Fix this first: the stage would not load, or would look wrong, on the web.")
    if code == VERDICT_CODE["GO, WITH NOTES"]:
        raise hou.NodeWarning(message or "GO, WITH NOTES: the web export will look different from your render.")


def _preview_url_for(node, root: str) -> str:
    """Deep-link to the export under <repo>/stages/, else the viewer root.

    The USD folder opens in the viewer. With USD Folder off and glTF on, the page the glTF export
    wrote opens instead; it is plain three.js and needs no npm install.
    """
    base = f"http://127.0.0.1:{PORT}/"
    out_dir = _out_dir(node)
    if not out_dir or not os.path.isdir(out_dir):
        return base
    order = (".usda", ".usdc", ".usd")
    entries = sorted(
        (p for p in Path(out_dir).iterdir() if p.is_file() and p.suffix.lower() in order),
        key=lambda p: (order.index(p.suffix.lower()), p.name),
    )
    pages = sorted(p for p in Path(out_dir).glob("*.html") if p.with_suffix(".glb").is_file())
    formats = formats_for(node)
    if pages and "gltf" in formats and ("usd_folder" not in formats or not entries):
        entries = pages
    if not entries:
        return base
    try:
        from webexport import api
        url = api.preview_url(entries[0])
        if url:
            return url.replace(f":{api.PORT}/", f":{PORT}/", 1)
    except ImportError:
        pass
    try:
        rel = entries[0].resolve().relative_to((Path(root) / "stages").resolve())
        return f"{base}stages/{rel.as_posix()}" if rel.suffix == ".html" else f"{base}?stage=/stages/{rel.as_posix()}"
    except ValueError:
        return base


def on_preview(kwargs):
    """Start the viewer server if the port is free, then open it. Never blocks Houdini."""
    node = kwargs["node"]
    root = _repo_root(node)
    server = os.path.join(root, "server", "serve.mjs")
    no_browser = bool(kwargs.get("webexport_no_browser")) or os.environ.get("WEBEXPORT_NO_BROWSER") == "1"
    url = _preview_url_for(node, root)
    if url == f"http://127.0.0.1:{PORT}/":
        # The viewer cannot reach this export (it serves only stages/), so opening it would show some
        # other scene. The page the glTF export wrote can be shown from any folder, without Node.js.
        page = preview.page_url(_out_dir(node))
        if page:
            if not no_browser:
                webbrowser.open(page)
            _say(node, f"Preview: {page} shows {_out_dir(node)}.")
            return
    if not port_free(PORT):
        if not no_browser:
            webbrowser.open(url)
        _say(node, f"Preview: {url} is already being served.")
        return
    if not os.path.exists(server):
        _say(node, f"Preview: no server at {server}. Set WEBEXPORT_ROOT to the repo.")
        return
    argv = node_and_module_argv()
    if not (shutil.which(argv[0]) or os.path.exists(argv[0])):
        _say(node, f"Preview: Node.js ({argv[0]}) was not found. Install Node.js 22+ or add it to PATH.")
        return
    env = dict(os.environ, PORT=str(PORT))  # serve.mjs reads PORT; WEBEXPORT_PORT only picks it here
    popen_kwargs = dict(
        cwd=root, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
    )
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    else:
        popen_kwargs["start_new_session"] = True
    subprocess.Popen([argv[0], server], **popen_kwargs)
    if not no_browser:
        webbrowser.open(url)
    _say(node, f"Preview: started {server} on {url}.")


def node_and_module_argv():
    """node beside Houdini's own runtime, so Preview does not depend on PATH."""
    name = "node.exe" if sys.platform == "win32" else "node"
    exe = os.path.join(os.path.dirname(sys.executable), name)
    return [exe if os.path.exists(exe) else "node"]
