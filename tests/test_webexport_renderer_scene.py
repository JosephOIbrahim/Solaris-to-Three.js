"""A scene lit and shaded for another renderer: what Check counts must be what the file holds."""
import tempfile
import unittest
from pathlib import Path

try:
    from pxr import Sdf, Usd, UsdGeom, UsdLux, UsdShade
except ImportError as exc:
    raise unittest.SkipTest(f"usd-core is not installed: {exc}")

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "python"))
from webexport import api  # noqa: E402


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
        for fmt in ("gltf", "usd_folder"):
            self.assertEqual(self.features(fmt)["light_linking"].examples, ["/w/key", "/w/rim"], fmt)

    def test_a_light_filter_is_named(self):
        lamp = UsdLux.SphereLight.Define(self.stage, "/w/lamp")
        UsdLux.LightFilter.Define(self.stage, "/w/barn")
        UsdLux.LightAPI(lamp.GetPrim()).CreateFiltersRel().AddTarget("/w/barn")
        self.assertEqual(self.features()["light_shaping"].examples, ["/w/lamp (light filter)"])


if __name__ == "__main__":
    unittest.main()
