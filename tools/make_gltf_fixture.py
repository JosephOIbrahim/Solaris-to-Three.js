"""Write the glTF fixture the player and the browser test load.

    python tools/make_gltf_fixture.py

It exports fixtures/stage/shot.usda through the real writer (webexport.api.export) into
fixtures/stage-flat/hero.glb with its sky, so the player never loads a hand-made file: what the test sees
is what the exporter produces. Needs usd-core (or hython for the same OpenUSD 26.05).
"""
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

from pxr import Usd  # noqa: E402

from webexport import api  # noqa: E402


def main():
    stage = Usd.Stage.Open(str(ROOT / "fixtures" / "stage" / "shot.usda"))
    with tempfile.TemporaryDirectory() as folder:
        result = api.export(stage, ["gltf"], folder, jev_on=False)[0]
        print(f"{result.format}: {result.entry_file.name} "
              f"({result.bytes} bytes, validated={result.validated}) {result.report.verdict}")
        if not result.validated:
            print(result.report.render_text())
            return 1
        for file in result.files:  # the page and its three.js are viewer/page already
            if file.suffix in (".glb", ".hdr"):
                shutil.copyfile(file, ROOT / "fixtures" / "stage-flat" / file.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
