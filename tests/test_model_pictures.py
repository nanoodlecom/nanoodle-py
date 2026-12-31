"""Pictures in the form and size that a model takes (inline_images.py, picture_size.py). The shared cases show what goes
out; this is about every header, every size and what cannot be redrawn. Twin of nanoodle-js
tests/model-pictures.test.mjs."""

import io
import json
import os
import random
import threading
import time
import unittest
import warnings

from PIL import Image

from nanoodle import NanoodleError
from nanoodle.engine import Engine, NodeCancelled
from nanoodle.graph import CHAT_MAKERS, Node
from nanoodle.inline_images import model_image
from nanoodle.media import MEDIA_INLINE_MAX, make_data_url, parse_data_url
from nanoodle.picture_size import header_size, picture_limit, size_limit
from nanoodle.transport import HttpResponse


def made(size, fmt, mode="RGBA", **options):
    image, out = Image.new(mode, size, (10, 200, 30, 128)[:len(mode)]), io.BytesIO()
    image.save(out, fmt, **options)
    return out.getvalue()


def turned(orientation):
    exif = Image.Exif()
    exif[0x0112] = orientation
    return exif


class SizeTest(unittest.TestCase):
    def test_the_size_of_a_picture_is_read_from_its_first_bytes(self):
        for fmt, mode, options in (("PNG", "RGBA", {}), ("JPEG", "RGB", {}), ("WEBP", "RGB", {}),
                                   ("WEBP", "RGB", {"lossless": True}), ("WEBP", "RGBA", {}), ("GIF", "RGB", {})):
            with self.subTest(fmt=fmt, mode=mode, options=options):
                data = made((301, 77), fmt, mode, **options)
                self.assertEqual(header_size(data), (301, 77))
                self.assertIsNone(header_size(data[:8]), "cut off")
        self.assertEqual(header_size(made((301, 77), "JPEG", "RGB", exif=turned(6))), (77, 301))
        self.assertIsNone(header_size(b"<svg/>"))

    def test_a_limit_never_enlarges_keeps_the_shape_and_counts_rounded_sides(self):
        fit = size_limit({"id": "m", "supported_parameters": {"input_image_constraints": {
            "provider": {"max_total_pixels": 1_000_000}}}}, {})
        for _ in range(500):
            width, height = random.randint(1, 6000), random.randint(1, 6000)
            new_width, new_height = fit((width, height))
            with self.subTest(size=(width, height), made=(new_width, new_height)):
                # The shorter side may be rounded up by half a pixel, which the 0.2% cover unless the picture is a very
                # narrow strip.
                self.assertLessEqual(new_width * new_height, max(1_000_000, 998_000 + max(new_width, new_height) / 2))
                self.assertTrue(new_width <= width and new_height <= height)
                if width * height <= 1_000_000:
                    self.assertEqual((new_width, new_height), (width, height))
        self.assertIsNone(size_limit({"id": "m"}, {}), "nothing listed, no limit")

    def test_the_limit_of_a_chat_model_counts_in_every_step_that_shows_it_pictures(self):
        catalog = {"chat": [{"id": "m", "supported_parameters": {"input_image_constraints": {"provider": {"max_width": 100}}}}]}
        self.assertIsNone(picture_limit(catalog, Node("x", "moveset", {"model": "m"})))
        for kind in ("llm", "vision", *CHAT_MAKERS):
            with self.subTest(kind):
                self.assertEqual(picture_limit(catalog, Node("x", kind, {"model": "m"}))((400, 200)), (100, 50))


class RedrawnTest(unittest.TestCase):
    def test_a_picture_that_is_only_too_large_goes_out_as_it_is_when_it_cannot_be_redrawn(self):
        url = make_data_url(made((300, 200), "PNG")[:60], "image/png")
        self.assertEqual(model_image(url, lambda size: (30, 20))[0], url)

    def test_a_redrawn_picture_that_has_to_lose_pixels_takes_its_mask_along(self):
        # See-through noise: as a PNG it is far over the limit, and it cannot become a JPEG.
        noise, tiff = Image.frombytes("RGBA", (1300, 1000), os.urandom(1300 * 1000 * 4)), io.BytesIO()
        noise.save(tiff, "TIFF")
        mask, sent = make_data_url(made((13, 10), "PNG"), "image/png"), []

        def http(method, url, headers=None, body=None, timeout=None):
            sent.append(json.loads(body))
            return HttpResponse(200, {"content-type": "application/json"},
                                b'{"data": [{"url": "https://cdn.example/x.png"}]}')
        engine = Engine("k", "https://nano-gpt.com", http)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            engine.run_node(Node("n", "inpaint", {"model": "m", "prompt": "p", "mask": mask}),
                            {"image": make_data_url(tiff.getvalue(), "image/tiff")}, lambda *a: None)
        self.assertEqual(len(sent), 1)
        picture, over = (sent[0][key] for key in ("imageDataUrl", "maskDataUrl"))
        size = header_size(parse_data_url(picture)[1])
        self.assertEqual(size, header_size(parse_data_url(over)[1]))
        self.assertLess(size[0], 1300)
        self.assertLess(len(picture) + len(over), MEDIA_INLINE_MAX)
        self.assertEqual([notice["code"] for notice in engine.notices], ["image-resized"])

    def test_a_data_url_without_base64_is_read_as_a_browser_reads_it(self):
        for text, data in (('width="50%" fill="%23f00" 5%2 %zz %', b'width="50%" fill="#f00" 5%2 %zz %'),
                           ("%C3%A9\u00e9", "\u00e9\u00e9".encode()), ("%89PNG%0D%0a", b"\x89PNG\r\n")):
            self.assertEqual(parse_data_url("data:image/svg+xml," + text)[1], data)


class StoppedTest(unittest.TestCase):
    def test_a_slow_link_does_not_hold_up_a_step_once_the_run_is_stopped(self):
        looking, over, sent = threading.Event(), threading.Event(), []
        self.addCleanup(over.set)

        def http(method, url, headers=None, body=None, timeout=None):
            if method == "POST":
                sent.append(body)
            looking.set()
            while not over.wait(0.01):
                engine.check_cancel()
            raise NanoodleError("too late", code="network")
        engine = Engine("k", "https://nano-gpt.com", http)
        engine.catalog = {"image": [{"id": "m", "supported_parameters": {"resolutions": ["1:1", "16:9"]}}]}
        threading.Thread(target=lambda: (looking.wait(5), engine.cancel()), daemon=True).start()
        started = time.monotonic()
        with self.assertRaises(NodeCancelled):
            engine.run_node(Node("n", "edit", {"model": "m", "prompt": "p", "matchSource": True}),
                            {"image": "https://pictures.example/a.png"}, lambda *a: None)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
