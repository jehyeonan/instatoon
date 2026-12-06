import os
import unittest
from unittest import mock

import helpers
from fake_grok import FakeGrok


class DoctorTests(unittest.TestCase):
    def test_offline_without_key(self):
        with mock.patch.dict(os.environ, {"XAI_API_KEY": "", "XAI_BASE_URL": ""}):
            code, o, e = helpers.toon("doctor")
        self.assertEqual(code, 0, e)
        self.assertIn("Pretendard-Bold.otf", o)
        self.assertIn("XAI_API_KEY", o)

    def test_online_lists_models_and_hides_key(self):
        with FakeGrok() as g, mock.patch.dict(os.environ, {"XAI_API_KEY": "secret-key-123", "XAI_BASE_URL": g.base_url}):
            code, o, e = helpers.toon("doctor", "--online")
        self.assertEqual(code, 0, e)
        self.assertIn("모델 2개", o)
        self.assertNotIn("secret-key-123", o)
        self.assertTrue(g.requests[0]["path"].endswith("/models"))

    def test_online_warns_on_unknown_model(self):
        env = {"XAI_API_KEY": "k", "INSTATOON_GROK_IMAGE_MODEL": "nope"}
        with FakeGrok() as g, mock.patch.dict(os.environ, dict(env, XAI_BASE_URL=g.base_url)):
            code, o, e = helpers.toon("doctor", "--online")
        self.assertEqual(code, 0, e)
        self.assertIn("경고: 모델 'nope'", o)


if __name__ == "__main__":
    unittest.main()
