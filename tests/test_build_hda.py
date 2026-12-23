"""The node's layout, read from scripts/build_hda.py with a stand-in for hou.

Only hython can build the asset. This catches a lost parameter or a changed order before that.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

# every parameter v1.0 had: scenes hold values under these names
V1_PARMS = {"fmt_usd", "fmt_gltf", "fmt_x3d", "fmt_usdz", "outdir", "web_title", "web_camera", "web_hudvs",
            "web_showproxy", "web_bgblur", "web_exposure", "web_showhud", "web_hudvs_limit", "report",
            "check_verdict", "check_enable", "check_message", "check", "export", "preview"}


class Template:
    def __init__(self, name, label="", *_args, **options):
        self.name, self.label, self.options, self.children = name, label, options, []

    def addParmTemplate(self, child):
        self.children.append(child)

    def setConditional(self, *_args):
        pass


class Group(list):
    pass


def layout():
    names = ("Folder", "Toggle", "String", "Float", "Int", "Button", "Label", "Separator")
    fake = types.SimpleNamespace(ParmTemplateGroup=Group, **{f"{n}ParmTemplate": Template for n in names},
                                 **{n: mock.Mock() for n in ("folderType", "stringParmType", "fileType",
                                                             "scriptLanguage", "parmCondType")})
    spec = importlib.util.spec_from_file_location("build_hda_under_test", ROOT / "scripts" / "build_hda.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"hou": fake}):
        spec.loader.exec_module(module)
        return module.parm_group()


class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.top = layout()
        self.all = [t for parent in self.top for t in (parent, *parent.children)]

    def test_no_parameter_a_scene_can_hold_was_lost(self):
        self.assertEqual(V1_PARMS - {t.name for t in self.all}, set())
        self.assertEqual(len(self.all), len({t.name for t in self.all}))

    def test_actions_then_the_answer_then_what_goes_out_then_what_can_wait(self):
        shown = [t.name for t in self.top if not t.options.get("is_hidden")]
        self.assertEqual(shown, ["check", "export", "preview", "status_line", "sep_answer", "fmt_usd", "fmt_gltf",
                                 "fmt_x3d", "fmt_usdz", "outdir", "websettings", "report_folder"])

    def test_labels_are_words_and_not_our_shorthand(self):
        for t in self.all:
            if not t.options.get("is_hidden"):
                self.assertNotRegex(t.label, r"HUD|_|Offset")


if __name__ == "__main__":
    unittest.main()
