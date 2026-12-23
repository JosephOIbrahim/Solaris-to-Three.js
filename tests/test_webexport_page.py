"""The three.js page written beside a .glb: a folder that can be hosted as it is. Needs pxr.

    py -3.12 -m unittest tests.test_webexport_page -v

tests/browser/page.mjs opens the same folder in a browser; this checks what is on disk.
"""
import importlib
import importlib.util
import json
import math
import re
import shutil
import struct
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from pxr import Usd, UsdGeom, UsdLux

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

from webexport import api  # noqa: E402
from webexport.writers.page import LIBRARY, write_page  # noqa: E402

FIXTURE = ROOT / "fixtures" / "stage" / "shot.usda"
IMPORT = re.compile(r"""(?:from|import)\s*\(?\s*["']([^"']+)["']""")


def lights_of(result) -> dict:
    raw = result.entry_file.read_bytes()
    length = struct.unpack("<I", raw[12:16])[0]
    doc = json.loads(raw[20:20 + length])
    return {n["name"]: n["extras"]["web"]["light"] for n in doc.get("nodes", []) if "web" in n.get("extras", {})}


class ExportedFolder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.out = Path(cls.tmp.name) / "out"
        cls.result = api.export(Usd.Stage.Open(str(FIXTURE)), ["gltf"], cls.out, jev_on=False)[0]

    def test_the_result_lists_every_file(self):
        on_disk = {p for p in self.out.rglob("*") if p.is_file()}
        self.assertEqual(set(self.result.files), on_disk)
        self.assertEqual(self.result.bytes, sum(p.stat().st_size for p in on_disk))
        self.assertEqual(self.result.entry_file.name, "hero.glb")
        for name in ("hero.html", "hero_sky.hdr", f"{LIBRARY}/solaris-three.js", f"{LIBRARY}/three/LICENSE"):
            self.assertTrue((self.out / name).is_file(), name)

    def test_nothing_points_outside_the_folder(self):
        """Every import resolves to a file in the folder: no CDN, no node_modules, nothing from Needle."""
        page = (self.out / "hero.html").read_text(encoding="utf-8")
        imports = json.loads(re.search(r'<script type="importmap">(.*?)</script>', page, re.S)[1])["imports"]
        self.assertNotRegex(page, r"https?://")
        self.assertNotIn("{{", page)
        queue = [(self.out / "hero.html", name) for name in IMPORT.findall(page)]
        seen = set()
        while queue:
            source, name = queue.pop()
            self.assertNotIn("needle", name)
            prefix = next((p for p in sorted(imports, key=len, reverse=True)
                           if name == p or (p.endswith("/") and name.startswith(p))), None)
            target = (self.out / (imports[prefix] + name[len(prefix):]) if prefix else source.parent / name).resolve()
            self.assertTrue(target.is_file(), f"{source.name} imports {name}")
            if target not in seen:
                seen.add(target)
                text = re.sub(r"/\*.*?\*/|^\s*//.*?$", "", target.read_text(encoding="utf-8"), flags=re.S | re.M)
                queue += [(target, n) for n in re.findall(r"""^\s*(?:import|export|\})[^;"']*?from\s*["']([^"']+)["']""",
                                                          text, re.M)]
        self.assertGreaterEqual(len(seen), 10)

    def test_the_fixture_lights_travel(self):
        lights = lights_of(self.result)
        self.assertEqual(lights["/lights/key"]["type"], "rect")
        self.assertEqual((lights["/lights/key"]["radiance"], lights["/lights/key"]["width"]), (80.0, 2.0))
        self.assertEqual(lights["/lights/dome"]["uri"], "hero_sky.hdr")
        features = {i.feature: i for i in self.result.report.items}
        self.assertEqual(features["area_light"].severity, "changes")
        self.assertIn("no shadow", features["area_light"].becomes)
        self.assertNotIn("light_dropped", features)

    def test_names_and_title_are_escaped(self):
        page = write_page(self.out / "shot #1.glb", "<b>&")[0]
        text = page.read_text(encoding="utf-8")
        page.unlink()
        self.assertIn('loadSolaris("./shot%20%231.glb"', text)
        self.assertIn("<title>&lt;b&gt;&amp;</title>", text)

    def test_preview_url_opens_the_page(self):
        self.assertIsNone(self.result.preview_url)
        page = ROOT / "stages" / "my hero" / "hero.html"
        self.assertEqual(api.preview_url(page), f"http://127.0.0.1:{api.PORT}/stages/my%20hero/hero.html")


class AreaLightsAndSkies(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "src").mkdir()
        self.stage = Usd.Stage.CreateNew(str(self.dir / "src" / "s.usda"))
        self.stage.SetDefaultPrim(UsdGeom.Xform.Define(self.stage, "/w").GetPrim())
        UsdGeom.SetStageUpAxis(self.stage, "Y")
        UsdGeom.SetStageMetersPerUnit(self.stage, 0.01)

    def export(self):
        self.stage.Save()
        result = api.export(self.stage, ["gltf"], self.dir / "out", jev_on=False)[0]
        self.features = {i.feature: i for i in result.report.items}
        return lights_of(result)

    def test_sizes_are_metres_and_radiance_ignores_units(self):
        rect = UsdLux.RectLight.Define(self.stage, "/w/rect")
        rect.CreateWidthAttr(200)
        rect.CreateHeightAttr(100)
        rect.CreateIntensityAttr(20000)
        UsdGeom.Xformable(rect).AddScaleOp().Set((2, 1, 1))
        out = self.export()["/w/rect"]
        self.assertAlmostEqual(out["width"], 4.0, places=5)
        self.assertAlmostEqual(out["height"], 1.0, places=5)
        self.assertAlmostEqual(out["radiance"], 20000.0)
        rect.CreateNormalizeAttr(True)  # divided by 400 x 100 stage units
        self.assertAlmostEqual(self.export()["/w/rect"]["radiance"], 0.5, places=5)

    def test_disk_becomes_a_square_of_the_same_area(self):
        UsdLux.DiskLight.Define(self.stage, "/w/disk").CreateRadiusAttr(100)
        out = self.export()["/w/disk"]
        self.assertAlmostEqual(out["width"] * out["height"], math.pi, places=4)

    def test_skies_a_browser_cannot_read_are_reported(self):
        dome = UsdLux.DomeLight.Define(self.stage, "/w/dome")
        (self.dir / "src" / "sky.rat").write_bytes(b"rat")
        dome.CreateTextureFileAttr("./sky.rat")
        self.assertEqual(self.export(), {})
        self.assertEqual(self.features["sky_image"].severity, "changes")
        self.assertIn(".hdr", self.features["sky_image"].fix)
        dome.CreateTextureFileAttr("./gone.hdr")
        self.export()
        self.assertIn("sky_image", self.features)

    def test_an_even_dome_and_a_second_one(self):
        UsdLux.DomeLight.Define(self.stage, "/w/a").CreateColorAttr((0.5, 0.25, 0.0))
        UsdLux.DomeLight.Define(self.stage, "/w/b")
        lights = self.export()
        self.assertEqual(lights, {"/w/a": {"type": "dome", "color": [0.5, 0.25, 0.0], "radiance": 1.0}})
        self.assertEqual(self.features["second_dome"].examples, ["/w/b"])


class PreviewButton(unittest.TestCase):
    """hou_node picks the page when glTF is the ticked format. hou itself is stubbed."""

    def test_which_page_opens(self):
        patched = mock.patch.dict(sys.modules, {"hou": types.ModuleType("hou")})
        patched.start()
        self.addCleanup(patched.stop)
        hou_node = importlib.import_module("webexport.hou_node")
        folder = ROOT / "stages" / "_page_test"
        self.addCleanup(shutil.rmtree, folder, True)
        folder.mkdir(parents=True)
        for name in ("hero.usda", "hero.glb", "hero.html"):
            (folder / name).write_text("")

        def node(*formats):
            ticked = {hou_node.FORMAT_PARMS[f] for f in formats}

            class Parm:
                def __init__(self, name):
                    self.name = name

                def eval(self):
                    return self.name in ticked

                evalAsString = lambda self: str(folder)  # noqa: E731

            return types.SimpleNamespace(parm=Parm)

        real = hou_node._out_dir
        self.addCleanup(setattr, hou_node, "_out_dir", real)
        hou_node._out_dir = lambda n: str(folder)
        page = "/stages/_page_test/hero.html"
        self.assertTrue(hou_node._preview_url_for(node("gltf"), str(ROOT)).endswith(page))
        self.assertIn("?stage=", hou_node._preview_url_for(node("usd_folder", "gltf"), str(ROOT)))
        (folder / "hero.usda").unlink()
        self.assertTrue(hou_node._preview_url_for(node("usd_folder", "gltf"), str(ROOT)).endswith(page))


class VendoredThree(unittest.TestCase):
    def test_the_glass_shader_still_has_what_the_page_builds_on(self):
        """The page adds light to three's own glass. If a new three renames these, glass goes black again."""
        three = (ROOT / "viewer/page/three/three.module.js").read_text(encoding="utf-8")
        page = (ROOT / "viewer/page/solaris-three.js").read_text(encoding="utf-8")
        for text in ("#include <transmission_pars_fragment>", "#include <transmission_fragment>", "#include <begin_vertex>"):
            self.assertIn(text, page)
            self.assertIn(text, three)
        for text in ("RE_Direct_Physical(", "RE_Direct_RectArea_Physical(", "LTC_Uv(", "LTC_Evaluate(", "D_GGX(",
                     "V_GGX_SmithCorrelated(", "EnvironmentBRDF(", "getVolumeTransmissionRay(", "volumeAttenuation("):
            self.assertIn(text, page)
            self.assertRegex(three, r"(void|vec2|vec3|float) " + text.replace("(", r"\("))

    def test_the_light_lists_are_still_where_the_page_guards_them(self):
        """Light linking wraps each light in the shader. A new three that lists them another way ends it."""
        three = (ROOT / "viewer/page/three/three.module.js").read_text(encoding="utf-8")
        for kind in ("POINT", "SPOT", "DIR", "RECT_AREA"):
            self.assertIn(f"for ( int i = 0; i < NUM_{kind}_LIGHTS; i ++ ) {{", three)
        for text in ("#include <lights_fragment_begin>", "#include <lights_fragment_maps>",
                     "( lightB.castShadow ? 2 : 0 ) - ( lightA.castShadow ? 2 : 0 ) + ( lightB.map ? 1 : 0 )"):
            self.assertIn(text, three)

    def test_copies_match_the_installed_package(self):
        spec = importlib.util.spec_from_file_location("vendor_three", ROOT / "tools" / "vendor_three.py")
        vendor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(vendor)
        wanted = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["dependencies"]["three"]
        core = (vendor.TARGET / "three.core.js").read_text(encoding="utf-8")
        self.assertIn(f'const REVISION = \'{wanted.split(".")[1]}\'', core)
        if not vendor.SOURCE.is_dir():
            self.skipTest("node_modules/three is not installed")
        expected = vendor.files()
        copies = {p.relative_to(vendor.TARGET).as_posix() for p in vendor.TARGET.rglob("*") if p.is_file()}
        self.assertEqual(copies, set(expected))
        for name, source in expected.items():
            self.assertEqual((vendor.TARGET / name).read_bytes(), source.read_bytes(), name)


if __name__ == "__main__":
    unittest.main()
