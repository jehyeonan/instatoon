import io
import os
import tempfile
import unittest

import helpers  # noqa: F401  (sys.path 설정)
from PIL import Image

from toonkit.imaging import fit_portrait


def png(size):
    buf = io.BytesIO()
    Image.new("RGB", size, (255, 255, 255)).save(buf, "PNG")
    return buf.getvalue()


class FitPortraitTest(unittest.TestCase):
    def setUp(self):
        self.dest = os.path.join(tempfile.mkdtemp(), "out.png")

    def fit(self, size):
        info = fit_portrait(png(size), self.dest)
        with Image.open(self.dest) as im:
            self.assertEqual(list(im.size), info["size"])
        return info

    def test_three_four_is_cropped_to_four_five(self):
        info = self.fit((1086, 1448))
        self.assertTrue(info["cropped"])
        self.assertEqual(info["size"], [1086, 1358])

    def test_two_three_is_cropped_to_four_five(self):
        info = self.fit((1024, 1536))
        self.assertEqual(info["size"], [1024, 1280])

    def test_four_five_is_kept(self):
        info = self.fit((1080, 1350))
        self.assertFalse(info["cropped"])
        self.assertEqual(info["size"], [1080, 1350])

    def test_landscape_is_left_for_ingest_to_reject(self):
        info = self.fit((1536, 1024))
        self.assertFalse(info["cropped"])
        self.assertEqual(info["size"], [1536, 1024])

    def test_crop_false_keeps_size(self):
        info = fit_portrait(png((1086, 1448)), self.dest, crop=False)
        self.assertFalse(info["cropped"])
        self.assertEqual(info["size"], [1086, 1448])

    def test_transparent_background_becomes_white(self):
        buf = io.BytesIO()
        Image.new("RGBA", (1080, 1350), (0, 0, 0, 0)).save(buf, "PNG")
        fit_portrait(buf.getvalue(), self.dest)
        with Image.open(self.dest) as im:
            self.assertEqual(im.mode, "RGB")
            self.assertEqual(im.getpixel((10, 10)), (255, 255, 255))

    def test_broken_bytes_raise(self):
        from toonkit.util import ToonError
        with self.assertRaises(ToonError):
            fit_portrait(b"not an image", self.dest)


if __name__ == "__main__":
    unittest.main()
