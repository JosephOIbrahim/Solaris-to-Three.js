"""Copy the parts of three.js the exported page needs from node_modules/three to viewer/page/three.

    npm ci
    python tools/vendor_three.py

The exported folder has to open on a machine that never ran npm, so these files are committed.
three.js is MIT; its LICENSE is copied with them. Run this again after changing three's version in
package.json: tests/test_webexport_page.py compares the copies with node_modules when it is there.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "node_modules" / "three"
TARGET = ROOT / "viewer" / "page" / "three"
BUILD = ("build/three.module.js", "build/three.core.js", "LICENSE")
ADDONS = ("loaders/GLTFLoader.js", "loaders/HDRLoader.js", "loaders/EXRLoader.js", "controls/OrbitControls.js",
          "lights/RectAreaLightUniformsLib.js", "environments/RoomEnvironment.js")


def files() -> dict[str, Path]:
    """name under viewer/page/three -> file in node_modules, following the addons' relative imports."""
    out = {Path(name).name: SOURCE / name for name in BUILD}
    jsm = (SOURCE / "examples" / "jsm").resolve()
    queue = [jsm / name for name in ADDONS]
    while queue:
        file = queue.pop()
        name = "addons/" + file.relative_to(jsm).as_posix()
        if name in out:
            continue
        out[name] = file
        for found in re.findall(r"""from\s+['"](\.[^'"]+)['"]""", file.read_text(encoding="utf-8")):
            queue.append((file.parent / found).resolve())
    return out


def main() -> None:
    if not SOURCE.is_dir():
        raise SystemExit("node_modules/three is missing: run npm ci first")
    shutil.rmtree(TARGET, ignore_errors=True)
    for name, source in files().items():
        target = TARGET / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        print(f"{target.stat().st_size:>8}  {name}")


if __name__ == "__main__":
    main()
