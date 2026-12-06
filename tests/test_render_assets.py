import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import helpers
from fake_grok import FakeGrok


class StyleAndSheetRenderTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="toontest_")
        self.root = os.path.join(self.dir, "s")
        self.assertEqual(helpers.toon("init", self.root, "--title", "테스트")[0], 0)
        helpers.approve_plan(self.root)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def t(self, *a):
        return helpers.toon("--root", self.root, *a)

    def series(self):
        with open(os.path.join(self.root, "series.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_style_render_registers_one_sample_per_preset(self):
        self.assertEqual(self.t("style", "prompt", "--presets", "bw_manga,doodle")[0], 0)
        with FakeGrok() as g, mock.patch.dict(os.environ, {"XAI_API_KEY": "k", "XAI_BASE_URL": g.base_url}):
            code, o, e = self.t("style", "render")
        self.assertEqual(code, 0, e + o)
        self.assertEqual(len(g.requests), 2)
        self.assertTrue(all(r["path"].endswith("/images/generations") for r in g.requests))
        samples = self.series()["style"]["samples"]
        self.assertEqual(sorted(s["preset"] for s in samples), ["bw_manga", "doodle"])
        self.assertTrue(all(not s["rejected"] and s["origin"]["provider"] == "grok" for s in samples))

    def test_style_render_without_prompt(self):
        code, o, e = self.t("style", "render")
        self.assertEqual(code, 2)
        self.assertIn("toon style prompt", e)

    def test_character_render_uses_approved_sample_as_reference(self):
        self.assertEqual(self.t("style", "prompt", "--presets", "bw_manga")[0], 0)
        with FakeGrok() as g, mock.patch.dict(os.environ, {"XAI_API_KEY": "k", "XAI_BASE_URL": g.base_url}):
            self.assertEqual(self.t("style", "render")[0], 0)
            self.assertEqual(self.t("style", "approve")[0], 0)
            self.assertEqual(self.t("character", "add", "hero", "--name", "주인공")[0], 0)
            code, o, e = self.t("character", "render", "hero")
        self.assertEqual(code, 0, e + o)
        req = g.requests[-1]
        self.assertTrue(req["path"].endswith("/images/edits"))
        self.assertEqual(len(req["body"]["images"]), 1)
        with open(os.path.join(self.root, "characters/hero/character.json"), encoding="utf-8") as f:
            sheets = json.load(f)["sheets"]
        self.assertEqual(sheets[-1]["origin"]["endpoint"], "edits")
        self.assertFalse(sheets[-1]["origin"]["cropped"])


if __name__ == "__main__":
    unittest.main()
