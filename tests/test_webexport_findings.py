"""Tests for python/webexport/findings.py: one row per problem, and never one row for two problems.

    python -m unittest tests.test_webexport_findings -v
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

from webexport.findings import group  # noqa: E402
from webexport.report import LossItem, LossReport  # noqa: E402

try:
    from pxr import Usd
    from webexport import api
except ImportError:
    Usd = None


def report(fmt, *items):
    return LossReport.from_items(fmt, [LossItem(*i) for i in items])


class Grouping(unittest.TestCase):
    def test_one_missing_file_under_two_keys_is_one_finding(self):
        found = group([
            report("usd_folder", ("blocks", "absolute_path", 1, ["D:/wood.png"], "not found", "fix the path")),
            report("gltf", ("blocks", "missing_image", 1, ["D:/wood.png"], "would not load")),
        ])
        self.assertEqual(len(found), 1)
        self.assertEqual(set(found[0].formats), {"usd_folder", "gltf"})
        self.assertEqual(found[0].title, "File not found")
        self.assertEqual(found[0].fixes, {"fix the path": ["usd_folder"]})

    def test_formats_that_need_different_fixes_each_keep_theirs(self):
        found = group([
            report("usd_folder", ("blocks", "texture_format", 1, ["a.rat"], "", "convert to .png or .exr")),
            report("gltf", ("blocks", "image_format", 1, ["a.rat"], "", "convert to PNG or JPEG")),
        ])
        self.assertEqual(found[0].fixes, {"convert to .png or .exr": ["usd_folder"], "convert to PNG or JPEG": ["gltf"]})

    def test_different_files_or_counts_stay_apart(self):
        a = ("blocks", "missing_image", 1, ["a.png"])
        self.assertEqual(len(group([report("gltf", a), report("x3d", ("blocks", "missing_image", 1, ["b.png"]))])), 2)
        # three examples can be equal while the lists behind them are not
        self.assertEqual(len(group([report("gltf", a), report("x3d", ("blocks", "missing_image", 5, ["a.png"]))])), 2)

    def test_a_file_that_was_copied_in_is_not_a_missing_file(self):
        found = group([report("usd_folder", ("note", "absolute_path", 1, ["D:/wood.png"], "copied in")),
                       report("gltf", ("blocks", "missing_image", 1, ["D:/wood.png"]))])
        self.assertEqual([f.topic for f in found], ["missing_file", "absolute_path"])

    def test_items_with_nothing_to_match_on_stay_apart(self):
        self.assertEqual(len(group([report("gltf", ("note", "x", 1)), report("x3d", ("note", "x", 1))])), 2)

    def test_two_keys_of_one_topic_in_one_format_both_survive(self):
        found = group([report("usd_folder", ("blocks", "absolute_path", 1, ["a.png"]),
                              ("blocks", "missing_file", 1, ["a.png"]))])
        self.assertEqual(sum(len(f.formats) for f in found), 2)

    def test_worst_severity_wins_and_silence_is_not_kept(self):
        f = group([report("usdz", ("note", "subdivision", 1, ["/a"], "kept")),
                   report("gltf", ("changes", "subdivision", 1, ["/a"], "the cage"))])[0]
        self.assertEqual(f.severity, "changes")
        self.assertEqual(f.cell("usdz"), ("note", "kept"))
        self.assertEqual(f.cell("x3d"), (None, "not reported"))

    @unittest.skipIf(Usd is None, "needs pxr (pip install usd-core)")
    def test_the_dirty_fixture_has_six_problems_and_loses_no_item(self):
        stage = Usd.Stage.Open(str(ROOT / "fixtures" / "stage-dirty" / "dirty.usda"))
        reports = api.check(stage, api.FORMATS, jev_on=False)
        found = group(reports)
        self.assertEqual(sum(i.severity == "blocks" for r in reports for i in r.items), 19)
        self.assertEqual(sum(f.severity == "blocks" for f in found), 6)
        self.assertEqual(sum(len(f.formats) for f in found), sum(len(r.items) for r in reports))


class WholeText(unittest.TestCase):
    def test_a_long_fix_is_wrapped_not_cut(self):
        fix = "tessellate in Houdini before export if the smooth shape matters to the shot you are sending"
        text = report("gltf", ("changes", "subdivision", 1, ["/a/" + "b" * 90], "the cage", fix)).render_text()
        self.assertIn("fix: " + fix, " ".join(text.split()))
        self.assertIn("/a/" + "b" * 90, text)


if __name__ == "__main__":
    unittest.main()
