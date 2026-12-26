"""QR code: what it holds, and the squares. The kit reads the pictures (conformance/cases/media/qr.json)."""

import hashlib
import math
import random
import re
import time
import unittest

from tests.test_page_drawing import needs_browser, page

from nanoodle import NanoodleError, Workflow
from nanoodle.qr_code import check_qr_picture, plain_qr, qr_code, qr_contents, tile_place
from nanoodle.unset import js_trim

LINK = "https://nanoodle.com"
PARTS = ("a", "Z", "9", "-", ".", ".com", ".Io", ".museum", "www.", "/", "?", "#", ":", ":80", " ", "\n", "\ufeff", "é",
         "end.Then", "@", "https://", "HTTP://", "\ud800", "\u212a", "ſ", "\u0085", "\x1c", "\u00a0")
LIMITS = ("x" * 666, "x" * 667, "é" * 333, "é" * 334, "\ud800" * 222, "\ud800" * 223,
          "example.com/".ljust(658, "x"), "example.com/".ljust(659, "x"))


def answer(work, *args):
    """What it returned, or the code of its error."""
    try:
        return work(*args)
    except NanoodleError as error:
        return error.code


class ContentsTest(unittest.TestCase):
    def test_bare_links(self):
        for text, held in (("nanoodle.com", LINK), (" Nanoodle.COM\n", "https://Nanoodle.COM"), ("www.x.museum", "https://www.x.museum"),
                           ("x.museum/a b", None), ("x.museum/a", "https://x.museum/a"), ("X.museum/a", None),
                           ("end.Then", None), ("a.de:80?é", "https://a.de:80?é"), ("a.de?\u00a0", "https://a.de?"),
                           ("a.de?\u00a0b", None), ("a.de?\u0085b", "https://a.de?\u0085b"), ("bücher.de", None),
                           ("nas", None), ("-a.de", None), ("a.de.", None), (LINK, None), ("me@a.de", None)):
            with self.subTest(text=text):
                self.assertEqual(qr_contents(text), held or js_trim(text))

    def test_the_limit_counts_bytes_with_https(self):
        self.assertEqual([answer(qr_contents, text) == "invalid-input" for text in LIMITS], [False, True] * 4)
        for none in ("", " \n\ufeff", None):
            self.assertEqual(answer(qr_contents, none), "missing-input")

    def test_a_very_long_text_is_refused_at_once(self):
        started = time.monotonic()
        for text in ("a" * 5_000_000, "a." * 2_000_000):
            self.assertEqual(answer(qr_contents, text), "invalid-input")
        self.assertLess(time.monotonic() - started, 5)


class CodeTest(unittest.TestCase):
    def test_the_squares_are_those_of_the_shared_module(self):
        # Of every seventh length, as page_assets/qr/qr.mjs makes them. BrowserTest below compares more.
        squares = hashlib.sha256()
        for length in range(1, 667, 7):
            squares.update(qr_code("x" * length).squares)
        self.assertEqual(squares.hexdigest(), "dee33105926580827eb67a611b9cb609871f7d217ed45920426676b1e0fbc287")

    def test_the_smallest_square_is_6_pixels_and_the_tile_at_most_60_percent_of_the_short_side(self):
        self.assertEqual(tile_place(370, 1000, 37, "top left"), (6, 222, 17, 17))
        self.assertEqual(answer(tile_place, 369, 1000, 37, "top left"), "media-failed")
        self.assertEqual(tile_place(2000, 1001, 37, "center"), (8, 296, 852, 352))

    def test_the_check_before_the_run_refuses_what_the_step_would(self):
        for length in range(1, 667, 5):
            text = "x" * length
            n = qr_code(text).bordered()[0]
            least = math.ceil(n * 6 / 0.6)
            check_qr_picture(text, least)
            tile_place(least, least, n, "")
            self.assertEqual(answer(check_qr_picture, text, least - 1), "media-failed")
            self.assertEqual(answer(tile_place, least - 1, least, n, ""), "media-failed")
        check_qr_picture(LINK, None)        # a picture of unknown size

    def test_it_stops_when_the_run_is_cancelled(self):
        def stopped():
            raise NanoodleError("stopped", code="cancelled")
        self.assertEqual(answer(lambda: plain_qr(LINK, cancel_check=stopped, deadline=None)), "cancelled")


@needs_browser
class BrowserTest(unittest.TestCase):
    def test_the_seed_changes_the_drawing_and_1_is_the_usual_one(self):
        steps = [{"id": name, "type": "qr", "fields": {"text": "nanoodle.com", **more}}
                 for name, more in (("a", {}), ("b", {"seed": 1}), ("c", {"seed": 2}))]
        nodes = Workflow.from_dict({"nodes": steps, "links": []}, api_key="").run().nodes
        a, b, c = (nodes[name].out["image"].url for name in "abc")
        self.assertTrue(a == b and a != c)

    def test_contents_and_squares_are_those_of_the_packaged_module(self):
        chance = random.Random(3)
        texts = [text for text in ("".join(chance.choices(PARTS, k=chance.randint(1, 6))) for _ in range(5000)) if js_trim(text)]
        texts += LIMITS
        codes = ["".join(chr(chance.randint(33, 126)) for _ in range(length)) for length in range(1, 667, 19)]
        with page() as opened:
            module = "async given => { const m = await import(new URL('./qr/qr.mjs', location.href)); %s }"
            held = opened.evaluate(module % "return given.map(text => { const words = m.contents(JSON.parse(text));"
                                   " try { m.qr(words); return JSON.stringify(words); } catch { return null; } });",
                                   ['"%s"' % "".join("\\u%04x" % int.from_bytes(pair, "big") for pair in _units(text)) for text in texts])
            squares = opened.evaluate(module % "return given.map(text => [...m.qr(text).modules].map(Number).join(''));", codes)
        links = 0
        for text, words in zip(texts, held, strict=True):
            got = answer(qr_contents, text)
            links += got not in (js_trim(text), "invalid-input")
            self.assertEqual("invalid-input" if words is None else re.sub(
                r"\\u([0-9a-f]{4})", lambda found: chr(int(found[1], 16)), words[1:-1]).replace("\\n", "\n"), got, ascii(text))
        self.assertGreater(links, 10)
        for text, drawn in zip(codes, squares, strict=True):
            self.assertTrue("".join(map(str, qr_code(text).squares)) == drawn, "%d bytes" % len(text))


def _units(text):
    data = text.encode("utf-16-be", "surrogatepass")
    return [data[at:at + 2] for at in range(0, len(data), 2)]
