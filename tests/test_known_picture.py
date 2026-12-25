"""What is known of a picture before the run. The kit pins which runs that refuses (mask.json and qr.json in
conformance/cases/media)."""

import io
import unittest

from PIL import Image

from tests.test_pictures import data_url

from nanoodle.known_picture import KnownPicture, picture_head
from nanoodle.media import make_data_url

SIZE = (300, 200)
SOLID, OPEN, NOTHING = KnownPicture(True, 200), KnownPicture(False, 200), KnownPicture()


def picture(mode="RGB", *color):
    return Image.new(mode, SIZE, color or (200, 90, 20))


def file_of(image, kind, **options):
    out = io.BytesIO()
    image.save(out, kind, **options)
    return out.getvalue()


class PictureHeadTest(unittest.TestCase):
    def test_the_shorter_side_and_what_is_sure_to_be_solid(self):
        turned = Image.Exif()
        turned[0x0112] = 6
        half = picture("RGBA", 200, 90, 20, 128)
        for name, image, kind, options, expected in (
                ("RGB", picture(), "PNG", {}, SOLID),
                ("palette", picture().convert("P"), "PNG", {}, SOLID),
                ("grey", picture().convert("L"), "PNG", {}, SOLID),
                ("a channel for opacity, though every pixel is solid", picture("RGBA", 200, 90, 20, 255), "PNG", {}, OPEN),
                ("a palette with a clear color", picture().convert("P"), "PNG", {"transparency": 0}, OPEN),
                ("JPEG", picture(), "JPEG", {}, SOLID),
                ("progressive", picture(), "JPEG", {"progressive": True}, SOLID),
                ("turned", picture(), "JPEG", {"exif": turned}, SOLID),
                ("WebP", picture(), "WEBP", {}, SOLID),
                ("WebP with opacity", half, "WEBP", {}, NOTHING),
                ("lossless WebP", picture(), "WEBP", {"lossless": True}, NOTHING),
                ("GIF", picture().convert("P"), "GIF", {}, NOTHING)):
            with self.subTest(name):
                self.assertEqual(picture_head(data_url(image, kind, **options)), expected)

    def test_a_file_that_is_cut_off_says_nothing_it_cannot_know(self):
        for file in (file_of(picture(), "JPEG"), file_of(picture(), "PNG"), file_of(picture(), "WEBP")):
            for length in range(min(300, len(file))):
                self.assertIn(picture_head(make_data_url(file[:length], "image/png")).short, (None, 200))

    def test_the_first_bytes_count_and_not_the_stated_type(self):
        self.assertEqual(picture_head(make_data_url(b"\xff\xd8\xff\xe0\0\x10", "image/png")), KnownPicture(True))

    def test_no_picture(self):
        for value in ("", None, "https://files.example/a.jpg", "data:image/png,%", "data:text/plain,hello",
                      "data:image/png;base64,A"):
            with self.subTest(value=value):
                self.assertEqual(picture_head(value), NOTHING)
