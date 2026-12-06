import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import helpers
from fake_grok import FakeGrok
from PIL import Image


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.dir, self.root = helpers.temp_series()
        sheet = helpers.make_image(os.path.join(self.dir, "sheet.png"))
        self.assertEqual(self.t("character", "ingest", "yunseo", sheet)[0], 0)
        self.assertEqual(self.t("character", "approve", "yunseo")[0], 0)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def t(self, *a):
        return helpers.toon("--root", self.root, *a)

    def env(self, g):
        return mock.patch.dict(os.environ, {"XAI_API_KEY": "k", "XAI_BASE_URL": g.base_url})

    def page_json(self, n):
        with open(os.path.join(self.root, "episodes/ep01/pages/p%02d/page.json" % n), encoding="utf-8") as f:
            return json.load(f)

    def test_requires_prompt_first(self):
        code, o, e = self.t("render", "1")
        self.assertEqual(code, 2)
        self.assertIn("toon prompt", e)

    def test_dry_run_calls_nothing(self):
        self.assertEqual(self.t("prompt", "1")[0], 0)
        with FakeGrok() as g, self.env(g):
            code, o, e = self.t("render", "1", "--dry-run")
        self.assertEqual(code, 0, e)
        self.assertEqual(g.requests, [])
        self.assertIn("Grok 요청 8건", o)
        self.assertIn("/images/edits", o)

    def test_render_ingests_four_five_versions(self):
        self.assertEqual(self.t("prompt", "1")[0], 0)
        with FakeGrok() as g, self.env(g):
            code, o, e = self.t("render", "1", "--pages", "2,3")
        self.assertEqual(code, 0, e + o)
        self.assertEqual(len(g.requests), 2)
        self.assertTrue(all(r["path"].endswith("/images/edits") for r in g.requests))
        pj = self.page_json(2)
        ent = pj["versions"][-1]
        self.assertEqual(pj["chosen"], ent["v"])
        self.assertEqual(ent["origin"]["provider"], "grok")
        self.assertTrue(ent["origin"]["cropped"])
        with Image.open(os.path.join(self.root, "episodes/ep01/pages/p02", ent["file"])) as im:
            w, h = im.size
        self.assertAlmostEqual(w / float(h), 0.8, places=2)

    def test_landscape_result_is_regenerated(self):
        self.assertEqual(self.t("prompt", "1", "--pages", "2")[0], 0)
        with FakeGrok(image_sizes=[(1536, 1024), (1086, 1448)]) as g, self.env(g):
            code, o, e = self.t("render", "1", "--pages", "2")
        self.assertEqual(code, 0, e + o)
        self.assertEqual(len(g.requests), 2)
        versions = self.page_json(2)["versions"]
        self.assertTrue(versions[0].get("rejected"))
        self.assertFalse(versions[1].get("rejected"))

    def test_gives_up_after_retries(self):
        self.assertEqual(self.t("prompt", "1", "--pages", "2")[0], 0)
        with FakeGrok(image_sizes=[(1536, 1024)]) as g, self.env(g):
            code, o, e = self.t("render", "1", "--pages", "2", "--retries", "1")
        self.assertEqual(code, 1)
        self.assertEqual(len(g.requests), 2)
        self.assertIn("실패 1건", o)

    def test_ledger_records_origin(self):
        self.assertEqual(self.t("prompt", "1", "--pages", "2")[0], 0)
        with FakeGrok() as g, self.env(g):
            self.t("render", "1", "--pages", "2")
        with open(os.path.join(self.root, "ledger.jsonl"), encoding="utf-8") as f:
            rows = [json.loads(x) for x in f if x.strip()]
        self.assertEqual(rows[-1]["provider"], "grok")
        self.assertEqual(rows[-1]["endpoint"], "edits")
    def test_second_run_skips_pages_with_images(self):
        self.assertEqual(self.t("prompt", "1", "--pages", "2,3")[0], 0)
        with FakeGrok() as g, self.env(g):
            self.assertEqual(self.t("render", "1", "--pages", "2")[0], 0)
            code, o, e = self.t("render", "1")
            self.assertEqual(code, 0, e)
            self.assertIn("건너뜁니다: 2", o)
            self.assertEqual(len(g.requests), 2)
            self.assertTrue(g.requests[-1]["body"]["prompt"])
            code, o, e = self.t("render", "1")
            self.assertIn("새로 생성할 장이 없습니다", o)
            self.assertEqual(self.t("render", "1", "--force")[0], 0)
            self.assertEqual(len(g.requests), 4)

class PartialFailureTest(unittest.TestCase):
    def test_one_broken_result_does_not_drop_the_others(self):
        from toonkit import render
        d = tempfile.mkdtemp()
        prompt = os.path.join(d, "p.txt")
        with open(prompt, "w") as f:
            f.write("x")
        registered = []

        class Client(object):
            calls = 0

            def generate_image(self, prompt, resolution):
                Client.calls += 1
                if Client.calls == 2:
                    return b"broken", {"provider": "grok"}
                return FakeImage.png(), {"provider": "grok"}

        jobs = [render.Job("job%d" % i, "j%d" % i, prompt, [], lambda path, origin, i=i: registered.append(i))
                for i in range(3)]
        done, failed = render.run(jobs, Client(), parallel=1, out=lambda m: None)
        self.assertEqual(sorted(registered), [0, 2])
        self.assertEqual(list(failed), ["job1"])

    def test_too_many_refs_fail_before_any_request(self):
        from toonkit import render
        d = tempfile.mkdtemp()
        prompt = os.path.join(d, "p.txt")
        with open(prompt, "w") as f:
            f.write("x")
        ref = helpers.make_image(os.path.join(d, "r.png"))
        job = render.Job("job", "j", prompt, [ref] * 6, lambda path, origin: None)
        with self.assertRaises(render.ToonError):
            render.run([job], object(), out=lambda m: None)

class FakeImage(object):
    @staticmethod
    def png():
        import base64
        from fake_grok import png_b64
        return base64.b64decode(png_b64((1080, 1350)))


if __name__ == "__main__":
    unittest.main()
