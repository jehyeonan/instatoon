import hashlib
import json
import os
import shutil
import unittest
from unittest import mock

import helpers
from fake_grok import FakeGrok

CLEAN = '{"issues": []}'
STRAY = json.dumps({"issues": [{"type": "stray_text", "severity": "error", "detail": "글자 있음"}]})


def tree_hash(root):
    """episodes/ 와 ledger.jsonl 의 내용 해시(bench 가 건드리지 않았는지 확인용)."""
    h = hashlib.sha1()
    for base, dirs, files in sorted(os.walk(os.path.join(root, "episodes"))):
        dirs.sort()
        for name in sorted(files):
            with open(os.path.join(base, name), "rb") as f:
                h.update(name.encode() + f.read())
    ledger = os.path.join(root, "ledger.jsonl")
    if os.path.isfile(ledger):
        with open(ledger, "rb") as f:
            h.update(f.read())
    return h.hexdigest()


class BenchTests(unittest.TestCase):
    def setUp(self):
        self.dir, self.root = helpers.temp_series()
        sheet = helpers.make_image(os.path.join(self.dir, "sheet.png"))
        self.t("character", "ingest", "yunseo", sheet)
        self.t("character", "approve", "yunseo")
        self.assertEqual(self.t("prompt", "1")[0], 0)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def t(self, *a):
        return helpers.toon("--root", self.root, *a)

    def bench(self, fake, *args):
        with mock.patch.dict(os.environ, {"XAI_API_KEY": "k", "XAI_BASE_URL": fake.base_url}):
            return self.t("bench", *args)

    def runs(self):
        return sorted(d for d in os.listdir(os.path.join(self.root, "bench")) if d[0].isdigit())

    def samples(self, run_id):
        with open(os.path.join(self.root, "bench", run_id, "samples.jsonl"), encoding="utf-8") as f:
            return [json.loads(x) for x in f]

    def test_run_records_samples_without_touching_episode_state(self):
        before = tree_hash(self.root)
        with FakeGrok(answers=[CLEAN]) as g:
            code, o, e = self.bench(g, "run", "1", "--pages", "2,3", "--runs", "2", "--review", "--label", "base")
        self.assertEqual(code, 0, e + o)
        self.assertEqual(tree_hash(self.root), before)
        self.assertEqual(len([r for r in g.requests if "/images/" in r["path"]]), 4)
        run_id = self.runs()[0]
        self.assertTrue(run_id.endswith("-base"))
        rows = self.samples(run_id)
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(r["cropped"] and not r["source_ratio_ok"] and r["final_ratio_ok"] for r in rows))
        self.assertTrue(all(r["issues"] == [] for r in rows))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "bench", run_id, "prompts", "p02.txt")))
        self.assertIn("원본 4:5: 0% (0/4", o)
        self.assertIn("검수 오류 판정: 0% (0/4", o)

    def test_first_attempt_errors_are_counted_not_retried(self):
        with FakeGrok(fail_first=[429]) as g:
            code, o, e = self.bench(g, "run", "1", "--pages", "2", "--runs", "2", "--parallel", "1")
        self.assertEqual(code, 0, e)
        rows = self.samples(self.runs()[0])
        self.assertEqual([r.get("error_kind") for r in rows], ["http_429", None])
        self.assertIn("http_429 1", o)

    def test_prompt_override_and_no_refs(self):
        prompt_dir = os.path.join(self.dir, "variant")
        os.makedirs(prompt_dir)
        with open(os.path.join(prompt_dir, "p02.txt"), "w", encoding="utf-8") as f:
            f.write("VARIANT PROMPT")
        with FakeGrok() as g:
            code, o, e = self.bench(g, "run", "1", "--pages", "2", "--runs", "1", "--prompt-dir", prompt_dir, "--no-refs")
        self.assertEqual(code, 0, e)
        req = [r for r in g.requests if "/images/" in r["path"]][0]
        self.assertTrue(req["path"].endswith("/images/generations"))
        self.assertEqual(req["body"]["prompt"], "VARIANT PROMPT")

    def test_report_compares_two_runs_and_warns_on_confounding(self):
        prompt_dir = os.path.join(self.dir, "variant")
        os.makedirs(prompt_dir)
        with open(os.path.join(prompt_dir, "p02.txt"), "w", encoding="utf-8") as f:
            f.write("VARIANT PROMPT")
        with FakeGrok() as g:
            self.bench(g, "run", "1", "--pages", "2", "--runs", "1", "--label", "a")
            self.bench(g, "run", "1", "--pages", "2", "--runs", "1", "--label", "b", "--no-refs", "--prompt-dir", prompt_dir)
        a, b = self.runs()
        code, o, e = self.t("bench", "report", a, b)
        self.assertEqual(code, 0, e)
        self.assertIn("use_refs True → False", o)
        self.assertIn("prompts", o.split("\n")[0])
        self.assertNotIn(", refs ", o.split("\n")[0])
        self.assertIn("경고: 조건이 2개", o)
        self.assertIn("2장:", o)

    def test_probe_measures_recall_and_false_positives(self):
        png = helpers.make_image(os.path.join(self.dir, "img.png"))
        self.t("ingest", "1", "2", png)
        with FakeGrok(answers=[CLEAN, STRAY, STRAY]) as g:
            code, o, e = self.bench(g, "probe", "1", "--parallel", "1")
        self.assertEqual(code, 0, e + o)
        self.assertIn("stray_text 재현율(전체): 100% (2/2", o)
        self.assertIn("오탐률(원본): 0% (0/1", o)
        variants = [r["variant"] for r in self.samples(self.runs()[0])]
        self.assertEqual(variants, ["clean", "big_dark", "small_light"])

    def test_probe_excludes_pages_flagged_on_clean_image(self):
        png = helpers.make_image(os.path.join(self.dir, "img.png"))
        self.t("ingest", "1", "2", png)
        with FakeGrok(answers=[STRAY, STRAY, STRAY]) as g:
            code, o, e = self.bench(g, "probe", "1", "--parallel", "1")
        self.assertEqual(code, 0, e + o)
        self.assertIn("장 2 제외", o)
        self.assertIn("재현율(전체): -", o)

    def test_probe_rejects_allowed_text(self):
        png = helpers.make_image(os.path.join(self.dir, "img.png"))
        self.t("ingest", "1", "6", png)
        with FakeGrok() as g:
            code, o, e = self.bench(g, "probe", "1", "--pages", "6", "--text", "결제하기")
        self.assertEqual(code, 2)
        self.assertIn("허용 글자", e)

    def test_blind_sheet_and_list(self):
        with FakeGrok() as g:
            self.bench(g, "run", "1", "--pages", "2", "--runs", "2", "--label", "a")
            self.bench(g, "run", "1", "--pages", "2", "--runs", "2", "--label", "b")
        a, b = self.runs()
        code, o, e = self.t("bench", "sheet", a, b, "--seed", "1")
        self.assertEqual(code, 0, e)
        stem = os.path.join(self.root, "bench", "sheets", "%s__vs__%s__seed1" % (a, b))
        self.assertTrue(os.path.isfile(stem + ".png"))
        with open(stem + ".key.json", encoding="utf-8") as f:
            key = json.load(f)
        self.assertEqual(len(key), 2)
        self.assertEqual(sorted([key[0]["L"], key[0]["R"]]), [a, b])
        code, o, e = self.t("bench", "sheet", a, b, "--seed", "1")
        self.assertEqual(code, 2)
        self.assertIn("덮어쓰지", e)
        code, o, e = self.t("bench", "list")
        self.assertIn(a, o)
        code, o, e = self.t("bench", "report", a, b, a)
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
