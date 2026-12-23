"""What the glTF and X3D files drop has to be in the report, and what they claim to carry has to be right.

    py -3.12 -m unittest tests.test_webexport_honest_report -v

Each stage here is a small one that used to come out wrong behind a GO. test_nothing_is_lost_silently
is the general rule: every visible prim on a mixed stage is either in the file or named in the report.
"""
import json
import math
import struct
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from unittest import mock

from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdShade

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

from webexport import api, images  # noqa: E402
from webexport.meshes import triangulate_corners  # noqa: E402

T = Sdf.ValueTypeNames


def png(path: Path, rgb=(255, 128, 64), grey=None, size=2):
    pixel = bytes([grey]) if grey is not None else bytes(rgb)

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    head = struct.pack(">IIBBBBB", size, size, 8, 0 if grey is not None else 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head)
                     + chunk(b"IDAT", zlib.compress((b"\0" + pixel * size) * size)) + chunk(b"IEND", b""))


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.src = self.dir / "src"
        self.src.mkdir()
        self.stage = Usd.Stage.CreateNew(str(self.src / "s.usda"))
        self.stage.SetDefaultPrim(UsdGeom.Xform.Define(self.stage, "/w").GetPrim())
        UsdGeom.SetStageUpAxis(self.stage, "Y")
        UsdGeom.SetStageMetersPerUnit(self.stage, 1.0)

    def quads(self, path, n=1):
        mesh = UsdGeom.Mesh.Define(self.stage, path)
        points = [p for k in range(n) for p in ((k, 0, 0), (k + 1, 0, 0), (k + 1, 1, 0), (k, 1, 0))]
        mesh.CreatePointsAttr(points)
        mesh.CreateFaceVertexCountsAttr([4] * n)
        mesh.CreateFaceVertexIndicesAttr(range(4 * n))
        mesh.CreateSubdivisionSchemeAttr("none")
        UsdGeom.PrimvarsAPI(mesh).CreatePrimvar("st", T.TexCoord2fArray, "vertex").Set([p[:2] for p in points])
        return mesh

    def material(self, path, shader="UsdPreviewSurface", **inputs):
        material = UsdShade.Material.Define(self.stage, path)
        surface = UsdShade.Shader.Define(self.stage, path + "/surf")
        surface.CreateIdAttr(shader)
        for name, value in inputs.items():
            surface.CreateInput(name, T.Color3f if isinstance(value, tuple) else T.Float).Set(value)
        context = "mtlx" if shader.startswith("ND_") else ""
        output = material.CreateSurfaceOutput(context) if context else material.CreateSurfaceOutput()
        output.ConnectToSource(surface.ConnectableAPI(), "surface")
        return material, surface

    def image(self, material, surface, name, file, channel="rgb"):
        tex = UsdShade.Shader.Define(self.stage, material.GetPath().AppendChild(f"tex_{name}"))
        tex.CreateIdAttr("UsdUVTexture")
        tex.CreateInput("file", T.Asset).Set(f"./{file}")
        kind = T.Float3 if channel == "rgb" else T.Float
        surface.CreateInput(name, kind).ConnectToSource(tex.CreateOutput(channel, kind))
        return tex

    def bind(self, prim, material):
        UsdShade.MaterialBindingAPI.Apply(prim.GetPrim()).Bind(material)

    def export(self, fmt="gltf"):
        self.stage.Save()
        result = api.export(self.stage, [fmt], self.dir / f"out_{fmt}", jev_on=False)[0]
        self.assertTrue(result.validated, result.report.render_text())
        self.features = {item.feature: item for item in result.report.items}
        self.report = result.report
        if fmt == "x3d":
            return ET.parse(result.entry_file).getroot()
        raw = result.entry_file.read_bytes()
        length = struct.unpack("<I", raw[12:16])[0]
        self.blob = raw[28 + length:]
        return json.loads(raw[20:20 + length])

    def floats(self, doc, index):
        accessor = doc["accessors"][index]
        view = doc["bufferViews"][accessor["bufferView"]]
        width = {"VEC2": 2, "VEC3": 3}[accessor["type"]]
        values = struct.unpack_from(f"<{accessor['count'] * width}f", self.blob, view["byteOffset"])
        return [values[i:i + width] for i in range(0, len(values), width)]


class NothingIsLostSilently(Base):
    def test_nothing_is_lost_silently(self):
        """The rule: each drawn prim is in the file by path, or the report names it."""
        self.quads("/w/mesh")
        UsdGeom.Sphere.Define(self.stage, "/w/ball")
        curves = UsdGeom.BasisCurves.Define(self.stage, "/w/hair")
        curves.CreatePointsAttr([(0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 2, 0)])
        curves.CreateCurveVertexCountsAttr([4])
        hidden = UsdGeom.Cube.Define(self.stage, "/w/hidden")
        hidden.MakeInvisible()
        guide = UsdGeom.Cube.Define(self.stage, "/w/guide")
        guide.CreatePurposeAttr("guide")
        doc = self.export()
        self.assertEqual([n["name"] for n in doc["nodes"]], ["/w/mesh"])
        self.assertEqual(sorted(self.features["not_a_mesh"].examples), ["BasisCurves /w/hair", "Sphere /w/ball"])
        self.assertEqual(self.report.verdict, "GO, WITH NOTES")
        self.export("x3d")
        self.assertEqual(self.features["not_a_mesh"].count, 2)

    def test_a_mesh_the_writer_skips_is_reported(self):
        """settle() is the net under the profile: it reports a loss no check looked for."""
        from webexport.writers.gltf import GltfWriter
        self.quads("/w/a")
        self.quads("/w/b")
        real = GltfWriter._mesh
        with mock.patch.object(GltfWriter, "_mesh",
                               lambda self, glb, prim: None if prim.GetName() == "b" else real(self, glb, prim)):
            self.export()
        self.assertEqual(self.features["mesh_not_written"].examples, ["/w/b"])
        self.assertEqual(self.report.verdict, "GO, WITH NOTES")

    def test_a_clean_stage_is_still_a_go(self):
        mesh = self.quads("/w/mesh")
        self.bind(mesh, self.material("/w/m", diffuseColor=(1.0, 0.0, 0.0), roughness=0.3)[0])
        self.export()
        self.assertEqual((self.report.verdict, self.report.items), ("GO", []))

    def test_nested_instancer_and_moving_light_are_reported(self):
        outer = UsdGeom.PointInstancer.Define(self.stage, "/w/outer")
        inner = UsdGeom.PointInstancer.Define(self.stage, "/w/outer/protos/inner")
        leaf = self.quads("/w/outer/protos/inner/leaf")
        inner.CreatePrototypesRel().SetTargets([leaf.GetPath()])
        for one, target in ((inner, leaf), (outer, inner)):
            one.CreatePrototypesRel().SetTargets([target.GetPath()])
            one.CreatePositionsAttr([(0, 0, 0)])
            one.CreateProtoIndicesAttr([0])
        self.quads("/w/mesh")
        light = UsdLux.SphereLight.Define(self.stage, "/w/lamp")
        light.CreateIntensityAttr().Set(1.0, 1)
        light.CreateIntensityAttr().Set(9.0, 24)
        self.export()
        self.assertEqual(self.features["nested_instancer"].examples, ["/w/outer/protos/inner"])
        self.assertEqual(self.features["animated_attribute"].examples, ["/w/lamp"])


class Materials(Base):
    def test_face_subsets_keep_their_materials(self):
        mesh = self.quads("/w/mesh", 3)
        colours = {0: (1.0, 0.0, 0.0), 1: (0.0, 0.0, 1.0)}
        for face, colour in colours.items():
            subset = UsdGeom.Subset.CreateGeomSubset(mesh, f"s{face}", "face", [face], "materialBind")
            self.bind(subset, self.material(f"/w/m{face}", diffuseColor=colour)[0])
        self.bind(mesh, self.material("/w/rest", diffuseColor=(0.0, 1.0, 0.0))[0])
        doc = self.export()
        primitives = doc["meshes"][0]["primitives"]
        self.assertEqual(len(primitives), 3)
        for primitive, colour, x in zip(primitives, [*colours.values(), (0.0, 1.0, 0.0)], (0, 1, 2)):
            pbr = doc["materials"][primitive["material"]]["pbrMetallicRoughness"]
            self.assertEqual(tuple(pbr["baseColorFactor"][:3]), colour)
            self.assertEqual({p[0] for p in self.floats(doc, primitive["attributes"]["POSITION"])}, {x, x + 1})
        root = self.export("x3d")
        self.assertEqual([m.get("baseColor") for m in root.iter("PhysicalMaterial")], ["1 0 0", "0 0 1", "0 1 0"])

    def test_subsets_inside_a_prototype(self):
        instancer = UsdGeom.PointInstancer.Define(self.stage, "/w/pi")
        mesh = self.quads("/w/pi/protos/a", 2)
        for face, colour in ((0, (1.0, 0.0, 0.0)), (1, (0.0, 0.0, 1.0))):
            subset = UsdGeom.Subset.CreateGeomSubset(mesh, f"s{face}", "face", [face], "materialBind")
            self.bind(subset, self.material(f"/w/m{face}", diffuseColor=colour)[0])
        instancer.CreatePrototypesRel().SetTargets([mesh.GetPath()])
        instancer.CreatePositionsAttr([(0, 0, 0), (9, 0, 0)])
        instancer.CreateProtoIndicesAttr([0, 0])
        self.assertEqual(len(self.export()["meshes"][0]["primitives"]), 2)
        root = self.export("x3d")
        self.assertEqual(len([g for g in root.iter("Group") if g.get("USE")]), 2)

    def test_every_map_is_carried(self):
        mesh = self.quads("/w/mesh")
        material, surface = self.material("/w/m")
        self.bind(mesh, material)
        png(self.src / "col.png")
        png(self.src / "rough.png", grey=200, size=4)
        png(self.src / "metal.png", rgb=(90, 0, 0))
        for name in ("nrm", "ao", "glow"):
            png(self.src / f"{name}.png")
        self.image(material, surface, "diffuseColor", "col.png")
        self.image(material, surface, "roughness", "rough.png", "r")
        self.image(material, surface, "metallic", "metal.png", "r")
        self.image(material, surface, "normal", "nrm.png")
        self.image(material, surface, "occlusion", "ao.png", "r")
        self.image(material, surface, "emissiveColor", "glow.png")
        doc = self.export()
        out = doc["materials"][0]
        self.assertNotIn("material_input", self.features)
        for key in ("normalTexture", "occlusionTexture", "emissiveTexture"):
            self.assertIn(key, out)
        source = doc["textures"][out["pbrMetallicRoughness"]["metallicRoughnessTexture"]["index"]]["source"]
        view = doc["bufferViews"][doc["images"][source]["bufferView"]]
        packed = self.dir / "packed.png"
        packed.write_bytes(self.blob[view["byteOffset"]:view["byteOffset"] + view["byteLength"]])
        self.assertEqual(images.read_channel(packed, "g"), (4, 4, bytes([200]) * 16))
        self.assertEqual(images.read_channel(packed, "b"), (4, 4, bytes([90]) * 16))
        self.export("x3d")
        self.assertIn("normal map", self.features["material_input"].examples[0])

    def test_a_map_that_cannot_be_packed_is_reported(self):
        mesh = self.quads("/w/mesh")
        material, surface = self.material("/w/m")
        self.bind(mesh, material)
        (self.src / "rough.jpg").write_bytes(b"\xff\xd8 not decodable here")
        self.image(material, surface, "roughness", "rough.jpg", "r")
        with mock.patch.object(images, "_pil", None):
            self.export()
        self.assertEqual(self.features["material_input"].examples, ["/w/m (roughness map)"])

    def test_png_decoder_matches_every_filter(self):
        """The no-Pillow decoder, on rows that use each of PNG's five filters."""
        rows = [bytes((x * 7 + y * 31 + x * y) % 256 for x in range(12)) for y in range(5)]

        def paeth(a, b, c):
            p = a + b - c
            return min((abs(p - a), 0, a), (abs(p - b), 1, b), (abs(p - c), 2, c))[2]

        raw = b""
        for y, row in enumerate(rows):
            up = rows[y - 1] if y else bytes(12)
            left = lambda r, i: r[i - 3] if i >= 3 else 0  # noqa: E731
            guess = [lambda i: 0, lambda i: left(row, i), lambda i: up[i],
                     lambda i: (left(row, i) + up[i]) // 2,
                     lambda i: paeth(left(row, i), up[i], left(up, i))][y]
            raw += bytes([y]) + bytes((row[i] - guess(i)) % 256 for i in range(12))
        file = self.dir / "filters.png"
        data = images.write_rgb(4, 5, b"".join(rows))
        head, idat = data[:33], zlib.compress(raw)
        file.write_bytes(head + struct.pack(">I", len(idat)) + b"IDAT" + idat
                         + struct.pack(">I", zlib.crc32(b"IDAT" + idat)) + data[-12:])
        with mock.patch.object(images, "_pil", None):
            for k, channel in enumerate("rgb"):
                self.assertEqual(images.read_channel(file, channel)[2], b"".join(r[k::3] for r in rows))

    def test_standard_surface_weights(self):
        mesh = self.quads("/w/mesh")
        self.bind(mesh, self.material("/w/m", "ND_standard_surface_surfaceshader", base=0.5, base_color=(1.0, 1.0, 1.0),
                                      emission=0.0, emission_color=(1.0, 1.0, 1.0), transmission=1.0)[0])
        material = self.export()["materials"][0]
        self.assertNotIn("emissiveFactor", material, "emission 0 must not glow")
        self.assertEqual(material["pbrMetallicRoughness"]["baseColorFactor"][:3], [0.5, 0.5, 0.5])
        self.assertEqual(self.features["material_input"].examples, ["/w/m (transmission)"])

    def test_bright_emission_keeps_its_strength(self):
        mesh = self.quads("/w/mesh")
        self.bind(mesh, self.material("/w/m", emissiveColor=(8.0, 4.0, 0.0))[0])
        material = self.export()["materials"][0]
        self.assertEqual(material["emissiveFactor"], [1.0, 0.5, 0.0])
        self.assertEqual(material["extensions"]["KHR_materials_emissive_strength"]["emissiveStrength"], 8.0)

    def test_display_colour_when_nothing_is_bound(self):
        mesh = self.quads("/w/mesh")
        mesh.CreateDisplayColorAttr([(1, 0, 0)])
        self.assertEqual(self.export()["materials"][0]["pbrMetallicRoughness"]["baseColorFactor"][:3], [1, 0, 0])
        self.assertEqual(self.report.verdict, "GO")
        mesh.CreateDisplayColorPrimvar("vertex").Set([(1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 1)])
        self.export()
        self.assertEqual(self.features["display_color"].examples, ["/w/mesh"])


class Geometry(Base):
    def test_concave_faces(self):
        points = [(4, 0, 0), (4, 4, 0), (2, 1, 0), (0, 4, 0), (0, 0, 0)]  # area 10; a fan covers 22
        dart = [(0, 0, 0), (2, 1, 0), (4, 0, 0), (2, 4, 0)]               # a quad with a notch at corner 1
        for polygon, area in ((points, 10.0), (points[::-1], 10.0), (dart, 6.0), (dart[1:] + dart[:1], 6.0)):
            for reverse in (False, True):
                tris, _, _ = triangulate_corners([len(polygon)], list(range(len(polygon))), reverse, polygon)
                signed = [((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / 2
                          for a, b, c in ([polygon[k] for k in tris[i:i + 3]] for i in range(0, len(tris), 3))]
                self.assertEqual(len(tris), 3 * (len(polygon) - 2))
                self.assertAlmostEqual(sum(map(abs, signed)), area)
                self.assertEqual(len({s > 0 for s in signed if s}), 1, "every triangle must face the same way")

    def test_faces_follow_the_authored_normals(self):
        """A mesh wound against its normals used to show its far wall from the inside."""
        mesh = self.quads("/w/mesh")  # winds towards +Z
        for z in (1.0, -1.0):
            mesh.CreateNormalsAttr([(0, 0, z)] * 4)
            mesh.SetNormalsInterpolation("vertex")
            doc = self.export()
            primitive = doc["meshes"][0]["primitives"][0]
            points = self.floats(doc, primitive["attributes"]["POSITION"])
            uvs = self.floats(doc, primitive["attributes"]["TEXCOORD_0"])
            view = doc["bufferViews"][doc["accessors"][primitive["indices"]]["bufferView"]]
            a, b, c = (points[i] for i in struct.unpack_from("<3I", self.blob, view["byteOffset"]))
            self.assertEqual((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]), z)
            self.assertTrue(all(uv == (p[0], 1.0 - p[1]) for p, uv in zip(points, uvs)), "UVs stay on their points")

    def test_prototype_root_transform(self):
        instancer = UsdGeom.PointInstancer.Define(self.stage, "/w/pi")
        mesh = self.quads("/w/pi/protos/a")
        UsdGeom.Xformable(mesh).AddTranslateOp().Set((0, 5, 0))
        instancer.CreatePrototypesRel().SetTargets([mesh.GetPath()])
        instancer.CreatePositionsAttr([(1, 0, 0)])
        instancer.CreateProtoIndicesAttr([0])
        doc = self.export()
        ys = {p[1] for p in self.floats(doc, doc["meshes"][0]["primitives"][0]["attributes"]["POSITION"])}
        self.assertEqual(ys, {5.0, 6.0})
        point = next(self.export("x3d").iter("Coordinate")).get("point")
        self.assertEqual(set(point.split()[1::3]), {"5", "6"})

    def test_shear_is_baked_into_the_points(self):
        mesh = self.quads("/w/mesh")
        UsdGeom.Xformable(mesh).AddTransformOp().Set(
            Gf.Matrix4d(1, 0, 0, 0, 1, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1))
        doc = self.export()
        node = doc["nodes"][0]
        self.assertFalse({"rotation", "scale", "translation"} & set(node))
        xs = {p[0] for p in self.floats(doc, doc["meshes"][0]["primitives"][0]["attributes"]["POSITION"])}
        self.assertEqual(xs, {0.0, 1.0, 2.0})

    def test_instances_share_geometry_unless_their_looks_differ(self):
        source = self.stage.CreateClassPrim("/_class")
        self.quads("/_class/m")
        for k in range(4):
            prim = UsdGeom.Xform.Define(self.stage, f"/w/i{k}").GetPrim()
            prim.GetReferences().AddInternalReference(source.GetPath())
            prim.SetInstanceable(True)
        self.assertEqual(len(self.export()["meshes"]), 1)
        self.bind(self.stage.GetPrimAtPath("/w/i3"), self.material("/w/m", diffuseColor=(1.0, 0.0, 0.0))[0])
        doc = self.export()
        self.assertEqual((len(doc["meshes"]), sum("mesh" in n for n in doc["nodes"])), (2, 4))


class Lights(Base):
    def lights(self):
        return self.export()["extensions"]["KHR_lights_punctual"]["lights"]

    def test_units(self):
        """The same lamp in a metre stage and a centimetre stage is the same candela."""
        self.quads("/w/mesh")
        lamp = UsdLux.SphereLight.Define(self.stage, "/w/lamp")
        lamp.CreateIntensityAttr(100)
        for metres in (1.0, 0.01):
            UsdGeom.SetStageMetersPerUnit(self.stage, metres)
            lamp.CreateRadiusAttr(0.1 / metres)
            self.assertAlmostEqual(self.lights()[0]["intensity"], math.pi, places=4)

    def test_normalize_colour_and_cone(self):
        self.quads("/w/mesh")
        lamp = UsdLux.SphereLight.Define(self.stage, "/w/a_lamp")
        lamp.CreateIntensityAttr(100)
        lamp.CreateNormalizeAttr(True)
        lamp.CreateColorAttr((2, 1, 0))
        shaping = UsdLux.ShapingAPI.Apply(lamp.GetPrim())
        shaping.CreateShapingConeAngleAttr(30)
        sun = UsdLux.DistantLight.Define(self.stage, "/w/b_sun")
        sun.CreateIntensityAttr(1000)
        spot, directional = self.lights()
        self.assertEqual((spot["type"], spot["color"], spot["intensity"]), ("spot", [1.0, 0.5, 0.0], 50.0))
        self.assertAlmostEqual(spot["spot"]["outerConeAngle"], math.radians(30))
        self.assertAlmostEqual(directional["intensity"], 1000 * math.pi * math.sin(math.radians(0.265)) ** 2, places=5)

    def test_shaping_nobody_carries_is_reported(self):
        self.quads("/w/mesh")
        lamp = UsdLux.SphereLight.Define(self.stage, "/w/lamp")
        UsdLux.ShapingAPI.Apply(lamp.GetPrim()).CreateShapingFocusAttr(3)
        self.export()
        self.assertEqual(self.features["light_shaping"].examples, ["/w/lamp (focus)"])


if __name__ == "__main__":
    unittest.main()
