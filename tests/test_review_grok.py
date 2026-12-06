import json
import os
import shutil
import unittest
from unittest import mock

import helpers
from fake_grok import FakeGrok

LOGO = json.dumps({"issues": [{"type": "logo", "severity": "error", "detail": "컵에 로고가 있음"}]})


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.dir, self.root = helpers.temp_series()
        sheet = helpers.make_image(os.path.join(self.dir, "sheet.png"))
        self.png = helpers.make_image(os.path.join(self.dir, "img.png"))
        self.t("character", "ingest", "yunseo", sheet)
        self.t("character", "approve", "yunseo")
        for n in (2, 3):
            self.assertEqual(self.t("ingest", "1", str(n), self.png)[0], 0)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def t(self, *a):
        return helpers.toon("--root", self.root, *a)

    def review(self, answers, *args):
        with FakeGrok(answers=answers) as g, mock.patch.dict(os.environ, {"XAI_API_KEY": "k", "XAI_BASE_URL": g.base_url}):
            code, o, e = self.t("review", "1", *args)
        return code, o, e, g

    def test_clean_page(self):
        code, o, e, g = self.review(['{"issues": []}'], "--pages", "2")
        self.assertEqual(code, 0, e)
        self.assertIn("[ok] 2장", o)
        content = g.requests[0]["body"]["input"][0]["content"]
        self.assertEqual([c["type"] for c in content], ["input_image", "input_image", "input_text"])
        self.assertIn("speech bubbles are added later", content[-1]["text"])

    def test_error_sets_exit_code_and_flows_into_qa(self):
        code, o, e, g = self.review([LOGO], "--pages", "2")
        self.assertEqual(code, 1)
        self.assertIn("컵에 로고가 있음", o)
        code, o, e = self.t("qa", "1")
        self.assertIn("Grok 검수(gen) logo: 컵에 로고가 있음", o)

    def test_new_version_hides_old_review(self):
        self.review([LOGO], "--pages", "2")
        other = helpers.make_image(os.path.join(self.dir, "other.png"), size=(1080, 1350))
        self.t("ingest", "1", "2", other)
        code, o, e = self.t("qa", "1")
        self.assertNotIn("컵에 로고가 있음", o)

    def test_lettered_stage_needs_lettering(self):
        code, o, e, g = self.review(['{"issues": []}'], "--pages", "2", "--stage", "lettered")
        self.assertEqual(code, 2)
        self.assertIn("toon letter", e)

    def test_non_json_answer_is_an_error(self):
        code, o, e, g = self.review(["looks fine to me"], "--pages", "2")
        self.assertEqual(code, 2)
        self.assertIn("JSON", e)

    def test_one_failed_page_keeps_the_other(self):
        code, o, e, g = self.review(['{"issues": []}', "not json"], "--pages", "2,3", "--parallel", "1")
        self.assertEqual(code, 1)
        self.assertIn("[ok] 2장", o)
        self.assertIn("검수 실패 3장", o)
        with open(os.path.join(self.root, "episodes/ep01/review.json"), encoding="utf-8") as f:
            self.assertEqual(list(json.load(f)["pages"]), ["2"])
    def test_without_pages_skips_pages_without_images(self):
        code, o, e, g = self.review(['{"issues": []}'])
        self.assertEqual(code, 0, e + o)
        self.assertIn("건너뜁니다: 1, 4, 5, 6, 7, 8", o)
        self.assertEqual(len(g.requests), 2)
    def test_lettered_question_lists_added_text(self):
        import json as _json
        from toonkit import review
        from toonkit.project import Project
        proj = Project.open(self.root)
        with open(os.path.join(self.root, "episodes/ep01/storyboard.json"), encoding="utf-8") as f:
            sb = _json.load(f)
        page = [p for p in sb["pages"] if p["n"] == 2][0]
        q = review.build_question(proj, page, "lettered")
        self.assertIn(page["lines"][0]["text"], q)
        self.assertIn("never report these as stray text", q)
        self.assertNotIn("Text added on purpose", review.build_question(proj, page, "gen"))


if __name__ == "__main__":
    unittest.main()
