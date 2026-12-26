"""Mask: how it grows, and what the kit cannot see. The kit pins the pixels (conformance/cases/media/mask.json)."""

import random
import struct
import threading
import unittest
import zlib

from PIL import Image

from tests.test_pictures import data_url, opened

from nanoodle import NanoodleError
from nanoodle.mask import mask_image, mask_of
from nanoodle.pictures import open_upright


def clear_where(marked, size, mark=255):
    """A black picture that is opaque where ``marked`` is true, or the other way round with ``mark`` 0."""
    image = Image.new("RGBA", size)
    image.putdata([(0, 0, 0, mark if one else 255 - mark) for one in marked])
    return image


def grey_png(depth, clear, values):
    """One row of grey pixels, the color ``clear`` of which is marked as clear."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    row = "".join(format(value, "0%db" % depth) for value in values)
    row = row.ljust((len(row) + 7) // 8 * 8, "0")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", len(values), 1, depth, 0, 0, 0, 0)) + chunk(
        b"tRNS", struct.pack(">H", clear)) + chunk(
        b"IDAT", zlib.compress(b"\0" + int(row, 2).to_bytes(len(row) // 8, "big"))) + chunk(b"IEND", b"")


class MaskTest(unittest.TestCase):
    def test_it_grows_and_shrinks_by_every_pixel_within_the_distance(self):
        chance, (w, h) = random.Random(7), (37, 23)
        marked = [chance.random() < 0.02 for _ in range(w * h)]
        spots = [(i % w, i // w) for i, one in enumerate(marked) if one]
        for reach in (1, 3, 8):
            near = [any((i % w - x) ** 2 + (i // w - y) ** 2 <= reach * reach for x, y in spots) for i in range(w * h)]
            grown = mask_of(clear_where(marked, (w, h)), grow=reach).tobytes()
            self.assertTrue(grown == bytes(255 if one else 0 for one in near), "%d pixels wider" % reach)
            if reach == 8:      # nothing white would be left
                continue
            shrunk = mask_of(clear_where(marked, (w, h), 0), grow=-reach).tobytes()
            self.assertTrue(shrunk == bytes(0 if one else 255 for one in near), "%d pixels narrower" % reach)

    def test_a_large_picture_and_a_long_distance(self):
        size = (1500, 1200)
        image = Image.new("RGBA", size)
        for x in range(0, size[0], 97):
            for y in range(0, size[1], 7):
                image.putpixel((x, y), (0, 0, 0, 255))
        out = opened(mask_image(data_url(image), grow=1000, cancel_check=lambda: None, deadline=None))
        self.assertEqual((out.size, out.getextrema()), (size, ((255, 255),) * 3))

    def test_it_stops_when_the_run_is_cancelled(self):
        stopped, asked = threading.Event(), []

        def check():
            asked.append(1)
            if len(asked) == 5:     # while it grows
                stopped.set()
            if stopped.is_set():
                raise NanoodleError("stopped", code="cancelled")
        with self.assertRaises(NanoodleError) as ctx:
            mask_image(data_url(clear_where([True] + [False] * 9999, (100, 100))), grow=50, cancel_check=check,
                       deadline=None)
        self.assertEqual((ctx.exception.code, len(asked)), ("cancelled", 5))

    def test_a_clear_grey_counts_at_every_depth(self):
        for depth in (1, 2, 4, 8, 16):
            most = (1 << depth) - 1
            with self.subTest(depth=depth):
                out = open_upright(grey_png(depth, most, [0, most, 0, most]))
                self.assertEqual([out.getpixel((x, 0)) for x in range(4)], [(0, 0, 0, 255), (255, 255, 255, 0)] * 2)

    def test_a_clear_color_of_16_bits_is_not_its_neighbour(self):
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        clear, near = struct.pack(">HHH", 0x1234, 0x5678, 0x9abc), struct.pack(">HHH", 0x1234, 0x5678, 0x9abd)
        png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 16, 2, 0, 0, 0)) + chunk(
            b"tRNS", clear) + chunk(b"IDAT", zlib.compress(b"\0" + clear + near)) + chunk(b"IEND", b"")
        self.assertEqual([open_upright(png).getpixel((x, 0)) for x in range(2)], [(0x12, 0x56, 0x9a, 0), (0x12, 0x56, 0x9a, 255)])
