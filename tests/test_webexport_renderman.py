"""RenderMan surfaces in the .glb: the values written, and a report that says the same thing."""
from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

try:
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade
except ImportError as exc:
    raise unittest.SkipTest("pxr is not installed (pip install usd-core)") from exc

from webexport import api  # noqa: E402
from webexport.meshes import mean_depth  # noqa: E402

CUBE = [(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
FACES = [0, 1, 3, 2, 4, 6, 7, 5, 0, 4, 5, 1, 2, 3, 7, 6, 0, 2, 6, 4, 1, 5, 7, 3]
T = Sdf.ValueTypeNames
TYPES = {float: T.Float, int: T.Int, tuple: T.Color3f}


def png(path: Path) -> Path:
    chunk = lambda k, d: struct.pack(">I", len(d)) + k + d + struct.pack(">I", zlib.crc32(k + d))  # noqa: E731
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(b"\0\xff\x80\x40")) + chunk(b"IEND", b""))
    return path


class RenderManTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="webexport_")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def stage(self, shader="PxrSurface", stand_in=True, wires=(), scale=0.01, **values):
        """A two-unit cube with one material. `wires`: (input, pattern id, its output, its inputs)."""
        self.dir = Path(tempfile.mkdtemp(dir=self.root))
        (self.dir / "src").mkdir()
        stage = Usd.Stage.CreateNew(str(self.dir / "src" / "scene.usda"))
        UsdGeom.SetStageMetersPerUnit(stage, scale)
        UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
        stage.SetDefaultPrim(UsdGeom.Xform.Define(stage, "/s").GetPrim())
        mesh = UsdGeom.Mesh.Define(stage, "/s/cube")
        mesh.CreatePointsAttr(CUBE)
        mesh.CreateFaceVertexCountsAttr([4] * 6)
        mesh.CreateFaceVertexIndicesAttr(FACES)
        mesh.CreateSubdivisionSchemeAttr("none")
        UsdGeom.PrimvarsAPI(mesh).CreatePrimvar("st", T.TexCoord2fArray, "vertex").Set([(0, 0)] * 8)
        material = self.material = UsdShade.Material.Define(stage, "/s/m")
        node = self.node = UsdShade.Shader.Define(stage, "/s/m/pxr")
        node.CreateIdAttr(shader)
        for name, value in values.items():
            node.CreateInput(name, TYPES[type(value)]).Set(value)
        for name, kind, output, inputs in wires:
            pattern = UsdShade.Shader.Define(stage, f"/s/m/{name}_pattern")
            pattern.CreateIdAttr(kind)
            for key, value in inputs.items():
                pattern.CreateInput(key, T.Asset if isinstance(value, str) else TYPES[type(value)]).Set(value)
            node.CreateInput(name, T.Color3f).ConnectToSource(pattern.ConnectableAPI(), output)
        material.CreateSurfaceOutput("ri").ConnectToSource(node.ConnectableAPI(), "outputs:out")
        if stand_in:
            preview = UsdShade.Shader.Define(stage, "/s/m/preview")
            preview.CreateIdAttr("UsdPreviewSurface")
            preview.CreateInput("diffuseColor", T.Color3f).Set((1, 0, 1))
            material.CreateSurfaceOutput().ConnectToSource(preview.ConnectableAPI(), "surface")
        UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)
        return stage

    def export(self, stage):
        """(the glTF material, its extensions with short names, the report's lines about materials)."""
        result = api.export(stage, ["gltf"], str(self.dir / "out"), jev_on=False)[0]
        self.assertTrue(result.validated, result.report.render_text())
        raw = next((self.dir / "out").glob("*.glb")).read_bytes()
        self.gltf = json.loads(raw[20:20 + struct.unpack("<I", raw[12:16])[0]])
        [material] = self.gltf["materials"]
        ext = {k.removeprefix("KHR_materials_"): v for k, v in material.get("extensions", {}).items()}
        self.assertLessEqual({k for k in material.get("extensions", {})}, set(self.gltf.get("extensionsUsed", [])))
        self.items = result.report.items
        self.rows = [i for i in result.report.items
                     if i.feature in ("renderer_translated", "renderer_surface", "material_input", "shader_not_read")]
        return material, ext, " | ".join(f"{i.feature}: {i.becomes} {i.fix}" for i in self.rows)

    def test_glass(self):
        material, ext, said = self.export(self.stage(diffuseGain=0.0, reflectionGain=1.0, refractionGain=1.0, glassRoughness=0.3))
        pbr = material["pbrMetallicRoughness"]
        self.assertEqual((pbr["baseColorFactor"], pbr["metallicFactor"]), ([1, 1, 1, 1], 0))
        self.assertAlmostEqual(pbr["roughnessFactor"], 0.3, 5)
        self.assertEqual(ext["transmission"]["transmissionFactor"], 1)
        self.assertAlmostEqual(ext["volume"]["thicknessFactor"], 4 * 8 / 24, 3)  # 4 V / S, in the mesh's own units
        self.assertNotIn("attenuationDistance", ext["volume"])
        self.assertIn("translated to glass", said)
        self.assertEqual(len(self.rows), 1)

    def test_a_value_houdini_left_out_is_renderman_s_default(self):
        material, ext, _ = self.export(self.stage(diffuseGain=0.0, reflectionGain=1.0, refractionGain=1.0))
        self.assertAlmostEqual(material["pbrMetallicRoughness"]["roughnessFactor"], 0.1, 5)
        self.assertEqual(ext.get("ior", {"ior": 1.5})["ior"], 1.5)
        material, *_ = self.export(self.stage())
        self.assertAlmostEqual(material["pbrMetallicRoughness"]["baseColorFactor"][0], 0.18, 5)

    def test_index_tint_and_fog(self):
        _, ext, _ = self.export(self.stage(diffuseGain=0.0, reflectionGain=1.0, refractionGain=1.0, glassIor=1.8,
                                           extinction=(0.5, 0.25, 0.0)))
        self.assertAlmostEqual(ext["ior"]["ior"], 1.8, 5)
        self.assertAlmostEqual(ext["volume"]["attenuationDistance"], 2 * 0.01, 6)  # metres, not stage units
        for got, want in zip(ext["volume"]["attenuationColor"], (math.exp(-1), math.exp(-0.5), 1.0)):
            self.assertAlmostEqual(got, want, 4)

    def test_thin_glass_does_not_bend_light(self):
        _, ext, _ = self.export(self.stage(diffuseGain=0.0, reflectionGain=1.0, refractionGain=1.0, thinGlass=1))
        self.assertNotIn("volume", ext)

    def test_half_glass_keeps_both_amounts(self):
        material, ext, said = self.export(self.stage(diffuseColor=(0.5, 0.5, 0.5), refractionGain=0.5, reflectionGain=1.0))
        self.assertAlmostEqual(material["pbrMetallicRoughness"]["baseColorFactor"][0], 1.0, 4)
        self.assertAlmostEqual(ext["transmission"]["transmissionFactor"], 0.5, 4)
        self.assertIn("share one colour", said)

    def test_paint_with_a_highlight(self):
        material, ext, said = self.export(self.stage(diffuseColor=(0.3, 0.32, 0.35), specularFaceColor=(0.04, 0.04, 0.04),
                                                     specularEdgeColor=(1.0, 1.0, 1.0), specularRoughness=0.45))
        self.assertNotIn("transmission", ext)
        self.assertAlmostEqual(material["pbrMetallicRoughness"]["roughnessFactor"], 0.45, 5)
        self.assertIn("Beckmann", said)
        self.assertNotIn("glass", said)

    def test_no_specular_means_no_highlight(self):
        _, ext, _ = self.export(self.stage())
        self.assertEqual(ext["specular"]["specularFactor"], 0)

    def test_metal(self):
        material, _, _ = self.export(self.stage(diffuseGain=0.0, specularFaceColor=(1.0, 0.7, 0.3), specularEdgeColor=(1.0, 1.0, 1.0)))
        pbr = material["pbrMetallicRoughness"]
        self.assertEqual(pbr["metallicFactor"], 1)
        self.assertAlmostEqual(pbr["baseColorFactor"][1], 0.7, 5)

    def test_physical_fresnel_takes_the_edge_colour_as_its_amount(self):
        _, ext, _ = self.export(self.stage(specularFresnelMode=1, specularFaceColor=(0.9, 0.9, 0.9), specularEdgeColor=(1.0, 1.0, 1.0)))
        self.assertAlmostEqual(ext.get("specular", {}).get("specularColorFactor", [1])[0], 1.0, 4)

    def test_what_has_no_place_is_named(self):
        _, _, said = self.export(self.stage(subsurfaceGain=0.5, singlescatterGain=0.2, specularEdgeColor=(1.0, 1.0, 1.0),
                                            specularAnisotropy=0.5))
        self.assertIn("left out: single scatter, anisotropy", said)
        self.assertIn("without the soft glow", said)

    def test_an_image_on_the_colour_goes_in(self):
        file = png(self.root / "wood.png")
        material, _, said = self.export(self.stage(wires=[("diffuseColor", "PxrTexture", "resultRGB", {"filename": str(file)})]))
        self.assertIn("baseColorTexture", material["pbrMetallicRoughness"])
        self.assertEqual(material["pbrMetallicRoughness"].get("baseColorFactor", [1, 1, 1, 1]), [1, 1, 1, 1])
        self.assertIn("renderer_translated", said)

    def test_a_pattern_no_file_can_hold_gives_way_to_the_stand_in(self):
        wires = [("diffuseColor", "PxrFractal", "resultRGB", {})]
        material, _, said = self.export(self.stage(wires=wires))
        self.assertEqual(material["pbrMetallicRoughness"]["baseColorFactor"], [1, 0, 1, 1])
        self.assertIn("renderer_surface", said)
        self.assertIn("diffuseColor, driven by PxrFractal", said)
        self.assertNotIn("renderer_translated", said)

    def test_with_no_stand_in_it_is_flat_and_says_so(self):
        _, _, said = self.export(self.stage(stand_in=False, wires=[("diffuseColor", "PxrFractal", "resultRGB", {})]))
        self.assertIn("left out: diffuseColor, driven by PxrFractal", said)
        self.assertNotIn("web:materials", said)
        self.assertNotIn("shader_not_read", said)

    def test_a_wire_on_a_small_lobe_is_named_but_does_not_block(self):
        _, _, said = self.export(self.stage(wires=[("glassBumpNormal", "PxrBump", "resultN", {}), ("fuzzColor", "PxrFractal", "resultRGB", {})],
                                            diffuseGain=0.0, reflectionGain=1.0, refractionGain=1.0))
        self.assertIn("left out: the pattern on glassBumpNormal", said)
        self.assertNotIn("fuzzColor", said)  # the fuzz is off

    def test_the_stand_in_can_be_asked_for(self):
        for where in ("/s/m", "/WebSettings"):
            with self.subTest(where=where):
                stage = self.stage(diffuseGain=0.0, refractionGain=1.0)
                prim = stage.GetPrimAtPath(where) or stage.DefinePrim(where)
                prim.CreateAttribute("web:materials", T.Token).Set("standin")
                material, ext, said = self.export(stage)
                self.assertEqual(material["pbrMetallicRoughness"]["baseColorFactor"], [1, 0, 1, 1])
                self.assertNotIn("transmission", ext)
                self.assertIn("web:materials asks for", said)

    def test_the_stand_in_s_missing_texture_does_not_hold_the_glass_back(self):
        stage = self.stage(diffuseGain=0.0, refractionGain=1.0)
        texture = UsdShade.Shader.Define(stage, "/s/m/glow")
        texture.CreateIdAttr("UsdUVTexture")
        texture.CreateInput("file", T.Asset).Set("./gone.png")
        UsdShade.Shader.Get(stage, "/s/m/preview").CreateInput("emissiveColor", T.Color3f).ConnectToSource(texture.ConnectableAPI(), "rgb")
        material, _, _ = self.export(stage)
        self.assertNotIn("emissiveTexture", material)

    def pattern(self, kind="PxrTexture", output="resultRGB", to="diffuseColor", manifold=None, **inputs):
        """Export a material with one image pattern on it, placed by an optional PxrManifold2D."""
        file = inputs.pop("filename", str(png(self.root / "wood.png")))
        stage = self.stage(wires=[(to, kind, output, {"filename": file})], stand_in=False)
        nodes = [(UsdShade.Shader.Get(stage, f"/s/m/{to}_pattern"), inputs)]
        if manifold is not None:
            place = UsdShade.Shader.Define(stage, "/s/m/place")
            place.CreateIdAttr("PxrManifold2D")
            nodes[0][0].CreateInput("manifold", T.Token).ConnectToSource(place.ConnectableAPI(), "result")
            nodes.append((place, manifold))
        for node, values in nodes:
            for name, value in values.items():
                node.CreateInput(name, T.String if isinstance(value, str) else TYPES[type(value)]).Set(value)
        primvars = UsdGeom.PrimvarsAPI(stage.GetPrimAtPath("/s/cube"))
        primvars.CreatePrimvar("st2", T.TexCoord2fArray, "vertex").Set([(0.25, 0.25)] * 8)
        return self.export(stage)

    def test_a_layer_surface_has_its_own_defaults(self):
        glass = dict(diffuseGain=0.0, reflectionGain=1.0, refractionGain=1.0, glassRoughness=0.4)
        for shader, rough in (("PxrSurface", 0.4), ("PxrLayerSurface", 0.1)):  # -1 follows the reflection; 0.1 does not
            with self.subTest(shader=shader):
                material, ext, _ = self.export(self.stage(shader, **glass))
                self.assertAlmostEqual(material["pbrMetallicRoughness"]["roughnessFactor"], rough, 5)
                self.assertEqual("clearcoat" in ext, shader == "PxrLayerSurface")

    def test_texture_settings_that_stop_the_image(self):
        for words, settings in (("other channels", {"firstChannel": 1}), ("upside down", {"invertT": 0}),
                                ("graded", {"colorScale": (0.5, 0.5, 0.5)}), ("graded", {"saturation": 0.5}),
                                ("UDIM", {"filename": "wood.<UDIM>.png"}), ("UDIM", {"filename": "wood_u<U>_v<V>.png"}),
                                ("UDIM", {"filename": "wood_u<u>_v<v>.png"}),
                                ("resultNG output", {"output": "resultNG"})):
            with self.subTest(**settings):
                material, _, said = self.pattern(**settings)
                self.assertNotIn("baseColorTexture", material["pbrMetallicRoughness"])
                self.assertIn(words, said)

    def test_texture_settings_that_are_only_named(self):
        for words, settings in (("texture blur", {"blur": 0.2}), ("black outside the texture", {"swrap": "black"}),
                                ("somethingNew on PxrTexture", {"somethingNew": 1.0})):
            with self.subTest(**settings):
                material, _, said = self.pattern(**settings)
                self.assertIn("baseColorTexture", material["pbrMetallicRoughness"])
                self.assertIn(words, said)

    def test_texture_settings_at_their_defaults_say_nothing(self):
        material, _, said = self.pattern(firstChannel=0, invertT=1, linearize=1, swrap="default", twrap="periodic", blur=0.0,
                                         colorScale=(1.0, 1.0, 1.0), saturation=1.0, alphaScale=1.0, alphaOffset=0.0)
        self.assertIn("baseColorTexture", material["pbrMetallicRoughness"])
        self.assertNotIn("left out", said)
        self.assertNotIn("read as sRGB", said)  # linearize is what glTF does

    def test_alpha_grading_matters_only_to_alpha(self):
        self.assertNotIn("graded", self.pattern(alphaScale=0.5)[2])
        self.assertIn("graded", self.pattern(alphaScale=0.5, output="resultA", to="presence")[2])

    def test_linearize(self):
        self.assertIn("read as sRGB", self.pattern(linearize=0)[2])
        self.assertIn("linearize on the presence texture", self.pattern(linearize=1, output="resultR", to="presence")[2])

    def test_clamp_reaches_the_sampler(self):
        self.pattern(swrap="clamp")
        [sampler] = self.gltf["samplers"]
        self.assertEqual((sampler["wrapS"], sampler["wrapT"]), (33071, 10497))

    def test_normal_map_settings(self):
        normal = dict(kind="PxrNormalMap", output="resultN", to="bumpNormal")
        self.assertIn("normalTexture", self.pattern(**normal)[0])
        self.assertIn("normalTexture", self.pattern(**normal, orientation=0)[0])
        for words, settings in (("DirectX", {"orientation": 1}), ("flipX", {"flipX": 1}), ("flipY", {"flipY": 1}),
                                ("invertBump", {"invertBump": 1}), ("reverse", {"reverse": 1}),
                                ("other channels", {"firstChannel": 1}), ("upside down", {"invertT": 0})):
            with self.subTest(**settings):
                material, _, said = self.pattern(**normal, **settings)
                self.assertNotIn("normalTexture", material)
                self.assertIn(words, said)
        for settings in ({"bumpScale": 0.5}, {"adjustAmount": 0.5}, {"surfaceNormalMix": 0.5}):
            with self.subTest(**settings):
                material, _, said = self.pattern(**normal, **settings)
                self.assertIn("normalTexture", material)
                self.assertIn("normal map strength", said)
        material, _, said = self.pattern(**normal, disable=1)
        self.assertNotIn("normalTexture", material)
        self.assertNotIn("left out", said)  # RenderMan does not draw it either

    def test_manifold_settings(self):
        for words, manifold in (("moved or tiled", {"scaleS": 2.0}), ("moved or tiled", {"angle": 90.0}),
                                ("back to front", {"invertS": 1}), ("upside down", {"invertT": 0}),
                                ("placed by randomize", {"randomize": 1}),
                                ("moved or tiled", {"center": (0.5, 0.5, 0.0), "angle": 45.0}), ("placed by warp", {"warp": 0.5}),
                                ("placed by primvarS", {"primvarS": "u"})):
            with self.subTest(**manifold):
                material, _, said = self.pattern(manifold=manifold)
                self.assertNotIn("baseColorTexture", material["pbrMetallicRoughness"])
                self.assertIn(words, said)
        for manifold in ({}, {"randomize": 0, "rAngleMax": 90.0, "seed": 7, "source": 1, "varName": "id", "probability": 0.5,
                              "scaleNormalizedPrimvar": 1, "enableRScaleT": 1},
                         {"calcRadius": 1, "jacobianRadiusMult": 2.0, "verbosity": 1, "center": (0.5, 0.5, 0.0)},
                         {"enableTransforms": 0, "center": (0.5, 0.5, 0.0), "angle": 45.0}, {"warpAmount": 0.5}, {"scaleS": 1.0, "invertT": 1, "name_uvSet": ""}, {"enableTransforms": 0, "scaleS": 4.0, "angle": 90.0}):
            with self.subTest(**manifold):  # RenderMan ignores transforms that are switched off
                self.assertIn("baseColorTexture", self.pattern(manifold=manifold)[0]["pbrMetallicRoughness"])

    def test_the_manifold_s_uv_set_is_the_one_used(self):
        for manifold, want in ({}, 0.0), ({"name_uvSet": "st2"}, 0.25):
            self.pattern(manifold=manifold)
            raw = next((self.dir / "out").glob("*.glb")).read_bytes()
            at = 28 + struct.unpack("<I", raw[12:16])[0]
            [primitive] = self.gltf["meshes"][0]["primitives"]
            accessor = self.gltf["accessors"][primitive["attributes"]["TEXCOORD_0"]]
            view = self.gltf["bufferViews"][accessor["bufferView"]]
            self.assertAlmostEqual(struct.unpack_from("<f", raw, at + view.get("byteOffset", 0) + accessor.get("byteOffset", 0))[0], want, 5)

    def test_udim_tiles_give_their_average(self):
        for tile in (1001, 1002):
            png(self.root / f"wood.{tile}.png")
        material, _, said = self.pattern(filename=str(self.root / "wood.<UDIM>.png"))
        self.assertAlmostEqual(material["pbrMetallicRoughness"]["baseColorFactor"][1], 0.2159, 3)
        self.assertIn("UDIM tiles (its average colour is used)", said)

    def test_a_uv_set_the_mesh_does_not_have(self):
        for name, missing in (("uv9", True), ("st2", False), ("", False)):
            with self.subTest(name=name):
                self.pattern(manifold={"name_uvSet": name})
                self.assertEqual(any(i.feature == "uv_set" and "uv9" in i.examples[0] for i in self.items), missing)

    def test_houdini_s_own_grey_preview_does_not_beat_a_partial_translation(self):
        file = png(self.root / "wood.png")  # one pixel: ff 80 40
        moved = [("diffuseColor", "PxrTexture", "resultRGB", {"filename": str(file), "saturation": 0.5})]
        noise = [("diffuseColor", "PxrFractal", "resultRGB", {})]
        grey, orange = (0.8, 0.8, 0.8), (0.8, 0.4, 0.1)
        for wires, colour, name, want, words in (
                (moved, grey, "pxr_preview", (1.0, 0.2159, 0.0513), "its average colour is used"),
                (noise, grey, "pxr_preview", (0.18, 0.18, 0.18), "RenderMan's default is used, so it is flat grey"),
                (noise, orange, "pxr_preview", orange, "one flat colour with no texture"),
                (noise, grey, "surf_preview", grey, "one flat colour with no texture")):
            with self.subTest(name=name, words=words):
                stage = self.stage(wires=wires, stand_in=False)
                preview = UsdShade.Shader.Define(stage, f"/s/m/{name}")
                preview.CreateIdAttr("UsdPreviewSurface")
                preview.CreateInput("diffuseColor", T.Color3f).Set(colour)
                self.material.CreateSurfaceOutput().ConnectToSource(preview.ConnectableAPI(), "surface")
                material, _, said = self.export(stage)
                for got, expected in zip(material["pbrMetallicRoughness"]["baseColorFactor"], want):
                    self.assertAlmostEqual(got, expected, 3)
                self.assertIn(words, said)

    def test_disney(self):
        material, ext, said = self.export(self.stage("PxrDisneyBsdf", baseColor=(0.8, 0.2, 0.1), metallic=1.0, roughness=0.4))
        self.assertEqual(material["pbrMetallicRoughness"]["metallicFactor"], 1)
        self.assertIn("RenderMan PxrDisneyBsdf", said)

    def test_a_shader_it_cannot_translate_still_says_so(self):
        stage = self.stage("LamaSurface")
        [report] = api.check(stage, ["gltf"], jev_on=False)
        self.assertIn("renderer_surface", [i.feature for i in report.items])

    def test_depth(self):
        points = [Gf.Vec3f(*p) for p in CUBE]
        tris = [FACES[4 * f + k] for f in range(6) for k in (0, 1, 2, 0, 2, 3)]
        self.assertAlmostEqual(mean_depth(points, tris), 4 / 3, 5)
        self.assertEqual(mean_depth(points, tris[:-3]), 0.0)  # open: it has no inside
        split = [points[i] for i in tris]
        self.assertAlmostEqual(mean_depth(split, list(range(len(tris)))), 4 / 3, 5)  # hard edges are still closed


if __name__ == "__main__":
    unittest.main()
