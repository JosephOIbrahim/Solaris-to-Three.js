"""A Solaris stage states no start or end time. These stages are shaped like the ones LOPs cook.

Measured in Houdini 22.0.508: a network that changes over time cooks to one time sample, at the frame
Houdini is on. A Cache LOP set to Always Cache All Frames gives a sample per frame. Neither authors
startTimeCode or endTimeCode, and a still network authors no time sample at all.
"""
from __future__ import annotations

import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

try:
    from pxr import Gf, Usd, UsdGeom
except ImportError as exc:
    raise unittest.SkipTest("pxr is not installed (pip install usd-core)") from exc

from webexport import api  # noqa: E402

QUAD = [Gf.Vec3f(0, 0, 0), Gf.Vec3f(1, 0, 0), Gf.Vec3f(1, 0, 1), Gf.Vec3f(0, 0, 1)]


def lop_stage(frames) -> Usd.Stage:
    """/scene/ball/mesh, moved up one unit per frame by a sample at each of these frames."""
    stage = Usd.Stage.CreateInMemory()
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
    stage.SetDefaultPrim(UsdGeom.Xform.Define(stage, "/scene").GetPrim())
    move = UsdGeom.Xform.Define(stage, "/scene/ball").AddTranslateOp()
    for frame in frames:
        move.Set(Gf.Vec3d(0, frame, 0), frame)
    mesh = UsdGeom.Mesh.Define(stage, "/scene/ball/mesh")
    mesh.CreatePointsAttr(QUAD)
    mesh.CreateFaceVertexCountsAttr([4])
    mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
    mesh.CreateSubdivisionSchemeAttr("none")
    return stage


class SolarisTimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)

    def export(self, stage, fmt):
        result = api.export(stage, [fmt], self.out / fmt)[0]
        self.assertTrue(result.validated, result.report.render_text())
        return result, {item.feature: item for item in result.report.items}

    def gltf(self, stage):
        result, items = self.export(stage, "gltf")
        data = Path(result.entry_file).read_bytes()
        length = struct.unpack_from("<I", data, 12)[0]
        return json.loads(data[20:20 + length]), items

    def x3d(self, stage):
        result, items = self.export(stage, "x3d")
        return ET.parse(str(result.entry_file)).getroot(), items

    def test_a_cached_network_keeps_its_motion_in_gltf(self):
        doc, items = self.gltf(lop_stage(range(1, 25)))
        self.assertEqual(len(doc["animations"]), 1)
        sampler = doc["animations"][0]["samplers"][0]
        times = doc["accessors"][sampler["input"]]
        self.assertEqual(times["count"], 24)
        self.assertAlmostEqual(times["min"][0], 0.0)
        self.assertAlmostEqual(times["max"][0], 23 / 24, places=5)
        self.assertEqual(items["animation"].severity, "note")
        self.assertNotIn("one_frame", items)

    def test_a_cached_network_keeps_its_motion_in_x3d(self):
        root, items = self.x3d(lop_stage(range(1, 25)))
        self.assertEqual(len(list(root.iter("PositionInterpolator"))), 1)
        self.assertIn("animation", items)

    def test_an_uncached_network_says_it_is_a_still(self):
        for fmt in api.FORMATS:
            with self.subTest(fmt=fmt):
                _result, items = self.export(lop_stage([12]), fmt)
                self.assertEqual(items["one_frame"].severity, "changes")
                self.assertEqual(list(items["one_frame"].examples), ["/scene/ball/mesh"])
                self.assertNotIn("animation", items)

    def test_a_cached_network_states_its_range_in_usd(self):
        moving, deforming = lop_stage(range(1, 25)), lop_stage([])
        points = UsdGeom.Mesh.Get(deforming, "/scene/ball/mesh").GetPointsAttr()
        for frame in range(1, 25):
            points.Set([p + Gf.Vec3f(0, frame, 0) for p in QUAD], frame)
        for fmt in ("usd_folder", "usdz"):
            for name, stage in (("moving", moving), ("deforming", deforming)):
                with self.subTest(fmt=fmt, stage=name):
                    result = api.export(stage, [fmt], self.out / name / fmt)[0]
                    written = Usd.Stage.Open(str(result.entry_file))
                    self.assertEqual((written.GetStartTimeCode(), written.GetEndTimeCode()), (1.0, 24.0))
            self.assertFalse(stage.HasAuthoredTimeCodeRange(), "the artist's stage was changed")

    def test_deforming_points_say_so_too(self):
        stage = lop_stage([])
        points = UsdGeom.Mesh.Get(stage, "/scene/ball/mesh").GetPointsAttr()
        points.Clear()
        points.Set(QUAD, 12)
        self.assertIn("one_frame", {i.feature for i in api.check(stage, ["gltf"])[0].items})

    def test_an_uncached_network_stays_where_houdini_has_it_in_x3d(self):
        root, _items = self.x3d(lop_stage([12]))
        points = [float(n) for n in next(root.iter("Coordinate")).get("point").replace(",", " ").split()]
        self.assertEqual(set(points[1::3]), {12.0})

    def test_a_saved_layer_with_one_sample_is_not_lost_motion(self):
        """Many published USD files hold one sample per attribute. Nothing about them moves."""
        saved = self.out / "saved.usda"
        source = lop_stage([12])
        source.GetRootLayer().Export(str(saved))
        live = Usd.Stage.CreateInMemory()  # what a Sublayer LOP gives: the file under a layer in memory
        live.GetRootLayer().subLayerPaths.append(str(saved))
        self.assertTrue(live.GetPrimAtPath("/scene/ball/mesh"))
        self.assertNotIn("one_frame", {i.feature for i in api.check(live, ["gltf"])[0].items})

    def test_check_reads_a_binary_copy_of_a_live_stage(self):
        """A 1,600 mesh shot took 45 of Check's 66 seconds to write and read a text copy of itself."""
        seen = []
        real = api.gather
        with mock.patch.object(api, "gather", lambda live, **k: seen.append(live.GetRootLayer().realPath) or real(live, **k)):
            stage = lop_stage([])
            api.check(stage)
            api.export(stage, ["gltf"], self.out / "g")
            entry = api.export(stage, ["usd_folder"], self.out / "u")[0].entry_file
        self.assertEqual([Path(p).suffix for p in seen], [".usdc", ".usdc", ".usda"])
        self.assertEqual(entry.name, "scene.usda", "the exported name stays")

    def test_a_still_network_reports_nothing(self):
        doc, items = self.gltf(lop_stage([]))
        self.assertFalse(doc.get("animations"))
        self.assertFalse({"animation", "one_frame", "animated_attribute"} & set(items))


if __name__ == "__main__":
    unittest.main()
