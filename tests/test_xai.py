import os
import tempfile
import unittest

import helpers  # noqa: F401
from fake_grok import FakeGrok

from toonkit import xai
from toonkit.util import ToonError


def client(base_url, **kw):
    cfg = xai.Config.from_env({"XAI_API_KEY": "test-key", "XAI_BASE_URL": base_url}, **kw)
    return xai.Client(cfg, sleep=lambda s: None)


class ConfigTest(unittest.TestCase):
    def test_default_host_needs_key(self):
        with self.assertRaises(ToonError):
            xai.Client(xai.Config.from_env({}))

    def test_custom_host_without_key_is_allowed(self):
        xai.Client(xai.Config.from_env({"XAI_BASE_URL": "http://127.0.0.1:9/v1"}))

    def test_bad_style_is_rejected(self):
        with self.assertRaises(ToonError):
            xai.Config.from_env({"INSTATOON_GROK_API_STYLE": "foo"})

    def test_describe_hides_key(self):
        d = xai.Config.from_env({"XAI_API_KEY": "secret-value"}).describe()
        self.assertNotIn("secret-value", str(d))


class ImageTest(unittest.TestCase):
    def setUp(self):
        self.ref = os.path.join(tempfile.mkdtemp(), "sheet.png")
        helpers.make_image(self.ref)

    def test_generate_sends_portrait_request(self):
        with FakeGrok() as g:
            raw, meta = client(g.base_url).generate_image("a cat", resolution="2k")
        req = g.requests[0]
        self.assertTrue(req["path"].endswith("/images/generations"))
        self.assertEqual(req["body"]["aspect_ratio"], "3:4")
        self.assertEqual(req["body"]["response_format"], "b64_json")
        self.assertEqual(req["headers"].get("Authorization"), "Bearer test-key")
        self.assertTrue(raw.startswith(b"\x89PNG"))
        self.assertEqual(meta["endpoint"], "generations")

    def test_edit_uses_xai_image_objects(self):
        with FakeGrok() as g:
            client(g.base_url).edit_image("same girl", [self.ref])
        img = g.requests[0]["body"]["images"][0]
        self.assertEqual(img["type"], "image_url")
        self.assertTrue(img["url"].startswith("data:image/png;base64,"))

    def test_edit_openai_style(self):
        with FakeGrok() as g:
            client(g.base_url, api_style="openai").edit_image("same girl", [self.ref])
        img = g.requests[0]["body"]["images"][0]
        self.assertEqual(list(img), ["image_url"])

    def test_edit_rejects_more_than_five_refs(self):
        with self.assertRaises(ToonError):
            client("http://127.0.0.1:9/v1").edit_image("x", [self.ref] * 6)

    def test_bad_resolution(self):
        with self.assertRaises(ToonError):
            client("http://127.0.0.1:9/v1").generate_image("x", resolution="4k")


class RetryTest(unittest.TestCase):
    def test_retries_temporary_errors(self):
        with FakeGrok(fail_first=[429, 503]) as g:
            client(g.base_url).generate_image("x")
        self.assertEqual(len(g.requests), 3)

    def test_does_not_retry_client_errors(self):
        with FakeGrok(fail_first=[400]) as g:
            with self.assertRaises(ToonError) as cm:
                client(g.base_url).generate_image("x")
        self.assertEqual(len(g.requests), 1)
        self.assertIn("HTTP 400", str(cm.exception))
        self.assertIn("temporary failure", str(cm.exception))


class VisionTest(unittest.TestCase):
    def test_ask_about_images(self):
        ref = helpers.make_image(os.path.join(tempfile.mkdtemp(), "p.png"))
        with FakeGrok(answers=["hello"]) as g:
            text = client(g.base_url).ask_about_images("what?", [ref])
        self.assertEqual(text, "hello")
        content = g.requests[0]["body"]["input"][0]["content"]
        self.assertEqual(content[0]["type"], "input_image")
        self.assertEqual(content[-1], {"type": "input_text", "text": "what?"})


if __name__ == "__main__":
    unittest.main()
