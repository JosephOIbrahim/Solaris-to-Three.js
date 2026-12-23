#!/usr/bin/env python
"""Test Web Export in the Houdini on this machine, start to finish, with one command.

    python scripts/test_houdini.py                 headless Houdini, Karma, then the browser on the GPU
    python scripts/test_houdini.py --gui           and a real Houdini window, which closes itself
    python scripts/test_houdini.py --hip shot.hip  your own scene instead of the built one
    python scripts/test_houdini.py --build 22.0.400   one installed build (default: the newest 22)

It tests THIS checkout. Houdini runs with a throwaway prefs folder, so your own prefs, packages and
desktop are neither read nor changed, and your scene is opened but never saved. TYPESAFE_API_KEY is
taken out of the environment, so nothing about a scene leaves the machine.

Pictures and results land in shots/houdini/<build>/ (git-ignored). Exit code 0 when all pass.
Needs: npm ci, and Playwright with a Chromium (npm install --no-save playwright), or CHROME=<path>.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
WINDOWS = sys.platform == "win32"
EXE = ".exe" if WINDOWS else ""


def houdini_installs() -> dict[str, Path]:
    """{build: folder} for every Houdini 22 found, or the one $HFS names."""
    found = {}
    if os.environ.get("HFS"):
        hfs = Path(os.environ["HFS"])
        match = re.search(r"(22\.\d+\.\d+)", hfs.name)
        if match:
            found[match.group(1)] = hfs
    roots = ([Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Side Effects Software"] if WINDOWS
             else [Path("/opt")])
    for root in roots:
        for folder in root.glob("*22.*") if root.is_dir() else ():
            match = re.fullmatch(r"(?:Houdini |hfs)(22\.\d+\.\d+)", folder.name)
            if match and (folder / "bin" / f"hython{EXE}").is_file():
                found.setdefault(match.group(1), folder)
    return found


def houdini_env(scratch: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("HOME", "TYPESAFE_API_KEY", "PYTHONPATH", "HOUDINI_PATH")}
    if not WINDOWS:
        env["HOME"] = str(scratch)
    env.update({
        # Houdini ignores this variable unless it holds the literal __HVER__
        "HOUDINI_USER_PREF_DIR": (scratch / "houdini__HVER__").as_posix(),
        "HOUDINI_PACKAGE_DIR": (REPO / "packages").as_posix(),
        "HOUDINI_ANONYMOUS_STATISTICS": "0",
        "HOUDINI_NO_SPLASH": "1",
        "HOUDINI_NO_START_PAGE_SPLASH": "1",
        "WEBEXPORT_NO_BROWSER": "1",
    })
    return env


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Run:
    def __init__(self, out: Path):
        self.out, self.results = out, []

    def leg(self, name: str, argv: list, env=None, timeout=180) -> bool:
        """Run one command, keep its log, and take its ok/FAIL lines as the result's detail."""
        begin = time.time()
        log = self.out / f"{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')}.log"
        try:
            done = subprocess.run([str(a) for a in argv], cwd=REPO, env=env, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout)
            text, code = done.stdout + done.stderr, done.returncode
        except subprocess.TimeoutExpired as exc:
            text, code = f"{exc.stdout or ''}\nstopped after {timeout} s", -1
        log.write_text(text, encoding="utf-8", newline="\n")
        failed = [line[4:].strip() for line in text.splitlines() if line.startswith("FAIL")]
        if code and not failed:
            failed = [(text.strip().splitlines() or ["no output"])[-1]]
        self.record(name, code == 0, failed, time.time() - begin, log.name)
        return code == 0

    def record(self, name, ok, failed, seconds, log):
        self.results.append({"name": name, "ok": ok, "failed": failed, "seconds": round(seconds, 1), "log": log})
        print(f"{'ok  ' if ok else 'FAIL'}  {name}  ({seconds:.0f} s)", flush=True)
        for line in failed:
            print(f"        {line[:400]}", flush=True)


def smoke(run: Run, env: dict):
    """The Hydra viewer needs its server; use a port of our own and stop it after."""
    port = free_port()
    server = subprocess.Popen(["node", "server/serve.mjs"], cwd=REPO, env={**env, "PORT": str(port)},
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1)
        run.leg("Hydra viewer in the browser", ["node", "tests/browser/smoke.mjs"],
                {**env, "BASE": f"http://127.0.0.1:{port}/"}, 400)
    finally:
        server.kill()


def gui(run: Run, houdini: Path, timeout=240):
    """A real window. Only the process started here is ever stopped."""
    begin, out = time.time(), run.out / "gui"
    out.mkdir(exist_ok=True)
    result = out / "gui.json"
    result.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="webexport_gui_", ignore_cleanup_errors=True) as tmp:
        scripts = Path(tmp) / "houdini22.0" / "scripts"
        scripts.mkdir(parents=True)
        shutil.copyfile(REPO / "tests" / "hou" / "gui_driver.py", scripts / "123.py")
        env = houdini_env(Path(tmp))
        env.update(WEBEXPORT_GUI_OUT=str(out), WEBEXPORT_GUI_REPO=str(REPO), WEBEXPORT_PORT=str(free_port()))
        print("      a Houdini window opens now and closes itself; please leave it alone", flush=True)
        process = subprocess.Popen([str(houdini / "bin" / f"houdini{EXE}"), "-foreground"] if not WINDOWS
                                   else [str(houdini / "bin" / "houdini.exe")], env=env, cwd=tmp)
        try:
            code = process.wait(timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            code = None
    state = json.loads(result.read_text(encoding="utf-8")) if result.is_file() else {"checks": [], "step": "startup"}
    failed = [name for name, ok in state["checks"] if not ok]
    if not state.get("done"):
        failed.append(f"Houdini {'was stopped after ' + str(timeout) + ' s' if code is None else f'exited with {code}'} "
                      f"at step {state['step']}")
    elif code:
        failed.append(f"every step ran, then Houdini exited with {code}")
    run.record("Houdini window: shelf, node, panel, Preview", not failed, failed, time.time() - begin, "gui/gui.json")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Test Web Export in the Houdini on this machine.")
    ap.add_argument("--build", help="an installed Houdini build, e.g. 22.0.400; default is the newest 22")
    ap.add_argument("--hip", type=Path, help="test this scene instead of the built one; it is never saved")
    ap.add_argument("--node", help="with --hip: the LOP to export; default is the display node of /stage")
    ap.add_argument("--gui", action="store_true", help="also open a real Houdini window")
    ap.add_argument("--no-gpu", action="store_true", help="draw the browser tests in software")
    a = ap.parse_args(argv)

    installs = houdini_installs()
    build = a.build or max(installs, key=lambda v: tuple(map(int, v.split("."))), default=None)
    if build not in installs:
        print(f"Houdini {build or 22} not found. Installed: {', '.join(sorted(installs)) or 'none'}", file=sys.stderr)
        return 2
    houdini = installs[build]
    hython = houdini / "bin" / f"hython{EXE}"
    out = REPO / "shots" / "houdini" / build
    out.mkdir(parents=True, exist_ok=True)
    run = Run(out)
    browser_env = {k: v for k, v in os.environ.items() if k != "TYPESAFE_API_KEY"}
    browser_env["GPU"] = "0" if a.no_gpu else "1"
    print(f"Houdini {build}, this checkout: {REPO}\n", flush=True)

    with tempfile.TemporaryDirectory(prefix="webexport_test_", ignore_cleanup_errors=True) as tmp:
        def headless(name, script, *args):
            prefs = Path(tmp) / re.sub(r"\W+", "_", name)
            prefs.mkdir()
            return run.leg(name, [hython, "-B", script, *args], houdini_env(prefs), 300)

        def scene(name, folder, *args):
            shown = out / folder
            shutil.rmtree(shown, ignore_errors=True)  # last run's pictures must not stand in for this one's
            if headless(f"{name}: export", "tests/hou/karma_scene.py", "--out", shown, *args):
                run.leg(f"{name}: three.js page", ["node", "tests/browser/scene.mjs", shown], browser_env)

        jobs = [lambda: headless("Web Export node, all four formats", "tests/hou/test_hda.py")]
        if a.hip:
            own = ["--hip", a.hip.resolve()] + (["--node", a.node] if a.node else [])
            jobs.append(lambda: scene(a.hip.name, "scene", *own))
        else:
            jobs.append(lambda: scene("Karma scene", "scene"))
            jobs.append(lambda: scene("Karma scene, animation cached", "cached", "--cache", "--no-karma"))
        with ThreadPoolExecutor(3) as pool:  # each job is its own Houdini and its own prefs
            list(pool.map(lambda job: job(), jobs))
        smoke(run, browser_env)
    if a.gui:
        gui(run, houdini)

    bad = [r for r in run.results if not r["ok"]]
    (out / "summary.json").write_text(json.dumps({"houdini": build, "gpu": not a.no_gpu, "results": run.results},
                                                 indent=1), encoding="utf-8", newline="\n")
    print(f"\n{len(run.results) - len(bad)} of {len(run.results)} passed. Pictures and logs: "
          f"{out.relative_to(REPO).as_posix()}/")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
