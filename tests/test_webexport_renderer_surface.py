"""A material with a renderer's own surface: the web draws the stand-in beside it, and the report says so."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

try:
    from pxr import Sdf, Usd, UsdGeom, UsdShade
except ImportError as exc:
    raise unittest.SkipTest("pxr is not installed (pip install usd-core)") from exc

from webexport import api  # noqa: E402
from webexport.findings import group  # noqa: E402

IDS = {"": "UsdPreviewSurface", "mtlx": "ND_standard_surface_surfaceshader", "ri": "PxrSurface",
       "arnold": "arnold:standard_surface", "studio": "StudioGlass"}


def stage(*contexts, materials=1, shared=False) -> Usd.Stage:
    """/scene/glass0, glass1 ...: each with one surface per render context ("" is the universal one)."""
    out = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(out, UsdGeom.Tokens.y)
    out.SetDefaultPrim(UsdGeom.Xform.Define(out, "/scene").GetPrim())
    for n in range(materials):
        mesh = UsdGeom.Mesh.Define(out, f"/scene/mesh{n}")
        mesh.CreatePointsAttr([(0, 0, 0), (1, 0, 0), (0, 1, 0)])
        mesh.CreateFaceVertexCountsAttr([3])
        mesh.CreateFaceVertexIndicesAttr([0, 1, 2])
        mesh.CreateSubdivisionSchemeAttr("none")
        material = UsdShade.Material.Define(out, f"/scene/glass{n}")
        for context in contexts:
            shader = UsdShade.Shader.Define(out, f"/scene/glass{n}/{'one' if shared else context or 'preview'}")
            shader.CreateIdAttr(IDS["" if shared else context])
            surface = material.CreateSurfaceOutput(context) if context else material.CreateSurfaceOutput()
            surface.ConnectToSource(shader.ConnectableAPI(), "surface")
        UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)
    return out


def rows(live, feature="renderer_surface"):
    return [f for f in group(api.check(live, jev_on=False)) if f.topic == feature]


class RendererSurfaceTest(unittest.TestCase):
    def test_renderman_beside_a_preview_surface(self):
        [row] = rows(stage("", "ri"))
        self.assertEqual((row.severity, row.things, set(row.formats)), ("changes", ["/scene/glass0"], set(api.FORMATS) - {"gltf"}))
        [fix] = row.fixes
        self.assertIn("RenderMan PxrSurface", fix)
        self.assertIn("shows the UsdPreviewSurface", fix)
        [row] = rows(stage("", "ri"), "renderer_translated")  # glTF draws the PxrSurface itself
        self.assertEqual((row.things, set(row.formats)), (["/scene/glass0"], {"gltf"}))

    def test_it_never_holds_an_export_back(self):
        self.assertEqual({r.verdict for r in api.check(stage("", "ri"), jev_on=False)}, {"GO, WITH NOTES"})

    def test_every_render_context_not_only_ri(self):
        [row] = rows(stage("mtlx", "arnold", "studio"))
        [fix] = row.fixes
        for words in ("Arnold standard_surface", "studio StudioGlass", "shows the MaterialX surface"):
            self.assertIn(words, fix)

    def test_one_row_names_every_material_it_is_true_of(self):
        [row] = rows(stage("", "arnold", materials=3))
        self.assertEqual(row.things, ["/scene/glass0", "/scene/glass1", "/scene/glass2"])
        [row] = rows(stage("", "arnold", materials=30))
        self.assertEqual(row.count, 30)

    def test_only_a_renderer_surface_is_reported_as_unreadable(self):
        live = stage("ri")
        self.assertEqual(rows(live), [])  # there is no stand-in
        [row] = rows(live, "shader_not_read")
        self.assertEqual((row.severity, row.things, set(row.formats)),
                         ("changes", ["/scene/glass0"], {"x3d", "usdz"}))
        folder = api.check(live, ["usd_folder"], jev_on=False)[0]
        self.assertIn("PxrSurface", [e for i in folder.items if i.severity == "changes" for e in i.examples])

    def test_a_replaced_shader_is_not_also_called_grey(self):
        """The USD folder shows the stand-in, so nobody has to check the RenderMan nodes behind it."""
        live = stage("", "ri")
        pattern = UsdShade.Shader.Define(live, "/scene/glass0/pattern")
        pattern.CreateIdAttr("PxrFractal")
        surface = UsdShade.Shader.Get(live, "/scene/glass0/ri")
        surface.CreateInput("color", Sdf.ValueTypeNames.Color3f).ConnectToSource(pattern.ConnectableAPI(), "out")
        report = api.check(live, ["usd_folder"], jev_on=False)[0]
        self.assertEqual([i.feature for i in report.items if i.severity == "changes"], ["renderer_surface"])
        UsdShade.Material.Get(live, "/scene/glass0").GetSurfaceOutput().ClearSources()  # no stand-in left
        report = api.check(live, ["usd_folder"], jev_on=False)[0]
        self.assertNotIn("renderer_surface", [i.feature for i in report.items])
        self.assertIn("PxrFractal", [e for i in report.items for e in i.examples])

    def test_nothing_is_lost_when_the_web_reads_the_same_shader(self):
        for contexts, shared in ((("",), False), (("mtlx",), False), (("", "ri"), True)):
            with self.subTest(contexts=contexts, shared=shared):
                self.assertEqual(rows(stage(*contexts, shared=shared)), [])


if __name__ == "__main__":
    unittest.main()
