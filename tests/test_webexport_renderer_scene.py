"""A scene lit and shaded for another renderer: what Check counts must be what the file holds."""
import json
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

try:
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdShade
except ImportError as exc:
    raise unittest.SkipTest(f"usd-core is not installed: {exc}")

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "python"))
from webexport import api  # noqa: E402
from webexport.lights import link_queries  # noqa: E402


def shader(stage, path, shader_id, file=None):
    out = UsdShade.Shader.Define(stage, path)
    out.CreateIdAttr(shader_id)
    if file:
        out.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(file))
    return out


class RendererSceneTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        for name in ("grain.tex", "colour.png"):
            (self.dir / name).write_bytes(b"x")
        self.stage = Usd.Stage.CreateNew(str(self.dir / "scene.usda"))
        mesh = UsdGeom.Mesh.Define(self.stage, "/w/tri")
        mesh.CreatePointsAttr([(0, 0, 0), (1, 0, 0), (0, 1, 0)])
        mesh.CreateFaceVertexCountsAttr([3])
        mesh.CreateFaceVertexIndicesAttr([0, 1, 2])
        self.mat = UsdShade.Material.Define(self.stage, "/w/mat")
        UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(self.mat)
        ri = shader(self.stage, "/w/mat/ri", "PxrSurface")
        grain = shader(self.stage, "/w/mat/grain", "PxrTexture", "./grain.tex")
        ri.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).ConnectToSource(
            grain.CreateOutput("rgb", Sdf.ValueTypeNames.Color3f))
        self.mat.CreateSurfaceOutput("ri").ConnectToSource(ri.CreateOutput("out", Sdf.ValueTypeNames.Token))
        self.preview = shader(self.stage, "/w/mat/preview", "UsdPreviewSurface")
        self.mat.CreateSurfaceOutput().ConnectToSource(self.preview.CreateOutput("surface", Sdf.ValueTypeNames.Token))

    def features(self, fmt="gltf"):
        return {i.feature: i for i in api.check(self.stage, [fmt])[0].items}

    def test_a_texture_only_the_renderer_reads_is_neither_blocked_nor_counted(self):
        shader(self.stage, "/w/mat/loose", "PxrTexture", "./grain.tex")  # connected to nothing
        for fmt in ("gltf", "x3d"):
            found = self.features(fmt)
            self.assertNotIn("image_format", found, fmt)
            self.assertNotIn("embedded_image", found, fmt)

    def test_a_texture_the_export_reads_is_still_counted(self):
        """The file sits on the material's own interface, the way Houdini's builders author it."""
        self.mat.CreateInput("map", Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath("./colour.png"))
        tex = shader(self.stage, "/w/mat/colour", "UsdUVTexture")
        tex.CreateInput("file", Sdf.ValueTypeNames.Asset).ConnectToSource(self.mat.GetInput("map"))
        self.preview.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).ConnectToSource(
            tex.CreateOutput("rgb", Sdf.ValueTypeNames.Float3))
        self.assertEqual(self.features()["embedded_image"].examples, ["./colour.png"])
        self.mat.GetInput("map").Set(Sdf.AssetPath("./grain.tex"))
        self.assertEqual(self.features()["image_format"].severity, "blocks")

    def test_linked_lights_are_named(self):
        UsdLux.RectLight.Define(self.stage, "/w/free")
        self.assertNotIn("light_linking", self.features())
        key = UsdLux.RectLight.Define(self.stage, "/w/key")
        UsdLux.LightAPI(key.GetPrim()).GetLightLinkCollectionAPI().CreateIncludeRootAttr(False)
        rim = UsdLux.SphereLight.Define(self.stage, "/w/rim")
        UsdLux.LightAPI(rim.GetPrim()).GetShadowLinkCollectionAPI().CreateExcludesRel().AddTarget("/w/tri")
        self.assertEqual(self.features("usd_folder")["light_linking"].examples, ["/w/key", "/w/rim"])
        found = self.features("gltf")  # the page keeps light links; nothing keeps shadow links
        self.assertNotIn("light_linking", found)
        self.assertEqual((found["light_links"].severity, found["light_links"].examples), ("note", ["/w/key"]))
        self.assertEqual((found["shadow_linking"].severity, found["shadow_linking"].examples), ("changes", ["/w/rim"]))

    def test_the_file_says_which_objects_a_linked_light_skips(self):
        def export():
            with tempfile.TemporaryDirectory() as out:
                data = Path(api.export(self.stage, ["gltf"], out)[0].entry_file).read_bytes()
            nodes = json.loads(data[20:20 + struct.unpack_from("<I", data, 12)[0]])["nodes"]
            return {n["name"]: n.get("extras", {}).get("web", {}) for n in nodes}

        key = UsdLux.LightAPI(UsdLux.RectLight.Define(self.stage, "/w/key").GetPrim()).GetLightLinkCollectionAPI()
        UsdLux.SphereLight.Define(self.stage, "/w/free")
        self.assertNotIn("unlit", export()["/w/tri"])
        key.CreateIncludeRootAttr(False)
        nodes = export()
        self.assertEqual(nodes["/w/tri"]["unlit"], [nodes["/w/key"]["light"]["link"]])
        self.assertNotIn("light", nodes["/w/free"])
        key.CreateIncludesRel().AddTarget("/w/tri")
        self.assertNotIn("unlit", export()["/w/tri"])
        key.CreateExcludesRel().AddTarget("/w/tri")
        self.assertIn("unlit", export()["/w/tri"])

    def test_a_link_written_as_an_expression_counts(self):
        key = UsdLux.LightAPI(UsdLux.RectLight.Define(self.stage, "/w/key").GetPrim()).GetLightLinkCollectionAPI()
        key.CreateMembershipExpressionAttr(Sdf.PathExpression("/w/other//"))
        key.CreateIncludeRootAttr(False)
        self.assertIn("light_links", self.features())
        UsdGeom.Mesh.Define(self.stage, "/w/other/thing")  # an expression only matches what exists
        query = link_queries(self.stage, [SimpleNamespace(path="/w/key")])["/w/key"][1]
        self.assertFalse(query.IsPathIncluded("/w/tri"))
        self.assertTrue(query.IsPathIncluded("/w/other/thing"))

    def test_a_link_to_part_of_a_mesh_is_named(self):
        tri = UsdGeom.Mesh(self.stage.GetPrimAtPath("/w/tri"))
        UsdGeom.Subset.CreateGeomSubset(tri, "part", "face", [0])
        key = UsdLux.LightAPI(UsdLux.RectLight.Define(self.stage, "/w/key").GetPrim()).GetLightLinkCollectionAPI()
        key.CreateExcludesRel().SetTargets(["/w/tri/part", "/w/gone"])
        self.assertEqual(self.features()["light_link_part"].examples, ["/w/tri/part"])

    def test_a_light_filter_is_named(self):
        lamp = UsdLux.SphereLight.Define(self.stage, "/w/lamp")
        UsdLux.LightFilter.Define(self.stage, "/w/barn")
        UsdLux.LightAPI(lamp.GetPrim()).CreateFiltersRel().AddTarget("/w/barn")
        self.assertEqual(self.features()["light_shaping"].examples, ["/w/lamp (light filter)"])

    def clip(self, metres, scale=1.0):
        UsdGeom.SetStageMetersPerUnit(self.stage, metres)
        cam = UsdGeom.Camera.Define(self.stage, "/rig/cam")
        cam.CreateClippingRangeAttr((1.0, 2000.0))
        rig = UsdGeom.Xform.Define(self.stage, "/rig")
        rig.ClearXformOpOrder()
        rig.MakeMatrixXform().Set(Gf.Matrix4d().SetScale(scale))
        with tempfile.TemporaryDirectory() as out:
            entry = api.export(self.stage, ["gltf"], out)[0].entry_file
            data = Path(entry).read_bytes()
        persp = json.loads(data[20:20 + struct.unpack_from("<I", data, 12)[0]])["cameras"][0]["perspective"]
        return round(persp["znear"], 6), round(persp["zfar"], 6)

    def test_the_clipping_range_is_in_metres_like_the_rest_of_the_file(self):
        """A centimetre scene with a near clip of 1 came out black: everything was nearer than 1 metre."""
        self.assertEqual(self.clip(1.0), (1.0, 2000.0))
        self.assertEqual(self.clip(0.01), (0.01, 20.0))
        self.assertEqual(self.clip(0.01, scale=10.0), (0.1, 200.0), "a scaled rig scales the camera's own units")


class HoudiniSessionPrimTest(unittest.TestCase):
    """A .usda saved from Houdini keeps /HoudiniLayerInfo, which names op: paths and session files."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name) / "src"
        self.dir.mkdir()
        self.out = Path(folder.name) / "out"
        for name in ("shared.png", "session.vdb"):
            (self.dir / name).write_bytes(b"x")
        (self.dir / "scene.usda").write_text("""#usda 1.0
(
    defaultPrim = "w"
)
def HoudiniLayerInfo "HoudiniLayerInfo" (
    customData = {
        asset[] HoudiniVolumeFilePaths = [@op:/stage/floor/sopnet/OUT.sop.volumes@, @./session.vdb@, @./shared.png@]
    }
)
{
}
def Xform "w"
{
    custom asset note = @./shared.png@
}
""", encoding="utf-8")
        self.stage = Usd.Stage.Open(str(self.dir / "scene.usda"))

    def test_it_holds_nothing_back(self):
        for report in api.check(self.stage):
            self.assertEqual([i.feature for i in report.items if i.severity == "blocks"], [], report.format)

    def test_it_is_not_exported_and_the_source_is_untouched(self):
        before = (self.dir / "scene.usda").read_bytes()
        result = api.export(self.stage, ["usd_folder"], self.out)[0]
        self.assertNotIn("HoudiniLayerInfo", Path(result.entry_file).read_text(encoding="utf-8"))
        names = {Path(f).name for f in result.files}
        self.assertIn("shared.png", names, "a file the scene uses as well still goes along")
        self.assertNotIn("session.vdb", names)
        self.assertEqual((self.dir / "scene.usda").read_bytes(), before)
        self.assertFalse(self.stage.GetRootLayer().dirty)

    def test_a_uri_the_scene_itself_uses_still_blocks(self):
        self.stage.GetPrimAtPath("/w").GetAttribute("note").Set(Sdf.AssetPath("op:/stage/tex"))
        self.stage.GetRootLayer().Save()
        self.assertIn("uri_path", {i.feature for i in api.check(self.stage, ["usd_folder"])[0].items})


if __name__ == "__main__":
    unittest.main()
