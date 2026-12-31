"""Resize, Composite images and the pixels of Depth shift. None of it needs ffmpeg."""

import io
import math
import random
import unittest
from unittest import mock

from PIL import Image

from tests._util import tripwire_http

from nanoodle import MediaRef, NanoodleError, RunError, Workflow
from nanoodle.media import make_data_url
from nanoodle.pictures import DepthShift, composite_images, layer_place, resize_crop_image


def data_url(image, kind="PNG", **options):
    out = io.BytesIO()
    image.save(out, kind, **options)
    return make_data_url(out.getvalue(), "image/" + kind.lower())


def opened(url):
    return Image.open(io.BytesIO(MediaRef(url).bytes()))


def graph(pictures, node):
    """A Workflow that wires ``pictures`` {port: url} into one step."""
    nodes, links = [node], []
    for i, (port, url) in enumerate(pictures.items()):
        nodes.append({"id": "u%d" % i, "type": "upload", "fields": {"image": url}})
        links.append({"id": "l%d" % i, "from": {"node": "u%d" % i, "port": "image"},
                      "to": {"node": node["id"], "port": port}})
    return Workflow.from_dict({"nodes": nodes, "links": links}, api_key="", http=tripwire_http)


class ResizeTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch("nanoodle.local_media.shutil.which", return_value=None).start()

    def size(self, source, mode, width, height, **options):
        return opened(resize_crop_image(data_url(Image.new("RGB", source), **options), mode, width, height)).size

    def test_half_a_pixel_rounds_up(self):
        self.assertEqual(self.size((100, 25), "fit", 50, 0), (50, 13))
        self.assertEqual(self.size((100, 45), "exact", 50, 0), (50, 23))

    def test_the_format_follows_the_bytes_and_not_the_label(self):
        picture = Image.new("RGB", (20, 10), (200, 30, 40))
        self.assertEqual(opened(resize_crop_image(data_url(picture), "fit", 10, 0)).format, "PNG")
        mislabelled = data_url(picture, "JPEG").replace("image/jpeg", "image/png")
        self.assertEqual(opened(resize_crop_image(mislabelled, "fit", 10, 0)).format, "JPEG")

    def test_png_with_a_palette_keeps_its_colours_and_transparency(self):
        picture = Image.new("P", (8, 8), 1)
        picture.putpalette([0, 0, 0, 250, 120, 10])
        picture.paste(0, (0, 0, 4, 8))
        out = opened(resize_crop_image(data_url(picture, transparency=0), "exact", 16, 16)).convert("RGBA")
        self.assertEqual(out.getpixel((2, 8))[3], 0)
        self.assertEqual(out.getpixel((13, 8)), (250, 120, 10, 255))

    def test_neighbours_are_blended(self):
        picture = Image.new("RGB", (2, 1))
        picture.putpixel((1, 0), (200, 200, 200))
        row = [opened(resize_crop_image(data_url(picture), "exact", 8, 1)).convert("RGB").getpixel((x, 0))[0]
               for x in range(8)]
        self.assertEqual(row, sorted(row))
        self.assertGreater(len(set(row)), 3)

    def test_camera_orientation_counts(self):
        exif = Image.Exif()
        exif[0x0112] = 6        # to be shown turned a quarter clockwise
        self.assertEqual(self.size((40, 20), "fit", 10, 0, kind="JPEG", exif=exif), (10, 20))

    def test_a_result_above_4_mb_is_returned(self):
        noise = Image.frombytes("RGB", (1200, 1200), random.Random(1).randbytes(1200 * 1200 * 3))
        self.assertGreater(len(resize_crop_image(data_url(noise), "exact", 1200, 1200)), 5_000_000)

    def test_the_picture_is_downloaded_once(self):
        fetch = mock.Mock(return_value=MediaRef(data_url(Image.new("RGB", (4, 4)))).bytes())
        resize_crop_image("https://files.invalid/a.png", "fit", 2, 2, fetcher=fetch)
        fetch.assert_called_once_with("https://files.invalid/a.png")

    def test_impossible_sizes_are_settings_errors(self):
        for source, target in (((10, 10), (8193, 0)), ((10, 1), (8000, 0)), ((10, 10), (0, 0))):
            with self.subTest(target=target), self.assertRaises(NanoodleError) as ctx:
                resize_crop_image(data_url(Image.new("RGB", source[::-1])), "exact", *target)
            self.assertEqual(ctx.exception.code, "invalid-setting")

    def test_a_damaged_picture(self):
        with self.assertRaises(NanoodleError) as ctx:
            resize_crop_image(make_data_url(b"\x89PNG\r\n\x1a\nxx", "image/png"), "fit", 5, 5)
        self.assertEqual(ctx.exception.code, "media-failed")

    def test_too_wide_is_refused_before_the_run(self):
        url = data_url(Image.new("RGB", (4, 4)))
        with self.assertRaises(NanoodleError) as ctx:
            graph({"image": url}, {"id": "r", "type": "resize", "fields": {"width": 9000}}).run()
        self.assertNotIsInstance(ctx.exception, RunError)
        self.assertEqual((ctx.exception.code, ctx.exception.node_id), ("invalid-setting", "r"))


class CompositeTest(unittest.TestCase):
    def pictures(self):
        return [data_url(Image.new("RGB", (101, 51), (255, 0, 0))), data_url(Image.new("RGB", (40, 10), (0, 0, 255)))]

    def test_layouts(self):
        # Red is 101x51 and blue 40x10. (size, a red point, a blue point) of every layout.
        for layout, size, red, blue in (("over", (101, 76), (50, 25), (50, 65)),
                                        ("row", (305, 51), (50, 25), (200, 25)),
                                        ("grid", (202, 51), (50, 25), (150, 25))):
            with self.subTest(layout=layout):
                image = opened(composite_images(self.pictures(), layout))
                self.assertEqual((image.format, image.size), ("PNG", size))
                self.assertEqual(image.convert("RGBA").getpixel(red), (255, 0, 0, 255))
                self.assertEqual(image.convert("RGBA").getpixel(blue), (0, 0, 255, 255))

    def test_the_place_on_the_first_picture(self):
        # canvas, picture, then scale, x and y, and the place they give
        for canvas, size, place, expected in (((40, 20), (30, 30), (), (15, 5, 10, 10)),
                                              ((40, 20), (30, 30), (2000, 100, 100), (-160, -180, 200, 200)),
                                              ((40, 20), (30, 30), (-3, 0, 100), (0, 20 - 1, 1, 1)),
                                              ((100, 45), (45, 45), (70, 0, 0), (0, 0, 31, 31)),   # 31.499…, not 31.5
                                              ((10, 10), (10, 10), (100, 1e300, -1e300), (0, 0, 10, 10))):
            with self.subTest(size=size, place=place):
                self.assertEqual(layer_place(canvas, size, *place), expected)

    def test_gap_and_background(self):
        for background, colour in (("transparent", (0, 0, 0, 0)), ("dark", (24, 26, 32, 255)),
                                   ("light", (242, 243, 245, 255)), ("#102030", (16, 32, 48, 255))):
            with self.subTest(background=background):
                image = opened(composite_images(self.pictures(), "over", 10, background)).convert("RGBA")
                self.assertEqual((image.size, image.getpixel((50, 55))), ((101, 86), colour))

    def test_the_step_runs_in_port_order(self):
        red, blue = self.pictures()
        wf = graph({"image2": blue, "image": red}, {"id": "c", "type": "composite", "fields": {}})
        self.assertEqual([(s.field, s.default, s.when) for s in wf.settings],
                         [("layout", "over", None), ("scale", "50", ("layout", "layer")), ("x", "50", ("layout", "layer")),
                          ("y", "50", ("layout", "layer")), ("gap", "0", None), ("background", "transparent", None)])
        image = opened(wf.run().nodes["c"].out["image"].url).convert("RGB")
        self.assertEqual((image.getpixel((50, 25)), image.getpixel((50, 65))), ((255, 0, 0), (0, 0, 255)))

    def test_layer_positions_and_stack_order_follow_the_original_image_number(self):
        pictures = {port: data_url(Image.new("RGB", (8, 8), colour))
                    for port, colour in (("image", "red"), ("image7", "lime"), ("image2", "blue"))}
        fields = {"layout": "layer", "x": 0, "y": 0, "scale2": 25, "z7": 1, "z2": 2}
        wf = graph(pictures, {"id": "c", "type": "composite", "fields": fields})
        controls = {s.field: s.default for s in wf.settings}
        self.assertEqual(controls["x7"], 0)
        self.assertNotIn("scale3", controls)
        image = opened(wf.run().nodes["c"].out["image"].url).convert("RGB")
        self.assertEqual([image.getpixel((i, i)) for i in (1, 2, 4)], [(0, 0, 255), (0, 255, 0), (255, 0, 0)])

    def test_a_picture_that_is_too_large_to_lie_on(self):
        wide = data_url(Image.new("RGB", (8200, 1)))
        with self.assertRaises(NanoodleError) as ctx:
            composite_images([wide, wide], "layer")
        self.assertEqual((ctx.exception.code, str(ctx.exception)),
                         ("media-failed", "the picture is too large (8200×1, at most 8192 pixels a side)"))

    def test_one_picture_is_refused(self):
        with self.assertRaises(NanoodleError) as ctx:
            graph({"image": self.pictures()[0]}, {"id": "c", "type": "composite", "fields": {}}).run()
        self.assertEqual((ctx.exception.code, ctx.exception.node_id), ("missing-input", "c"))


class DepthShiftPixelsTest(unittest.TestCase):
    """Against the plain formula, which the JavaScript library runs pixel by pixel."""

    def expected(self, image, depth, shift_x, shift_y, x, y):
        w, h = image.size
        red, green, blue = depth.convert("RGB").getpixel((x * depth.width // w, y * depth.height // h))
        way = (299 * red + 587 * green + 114 * blue) / 1000 / 255 * 2 - 1
        at_x, at_y = max(0, min(w - 1, x - way * shift_x)), max(0, min(h - 1, y - way * shift_y))
        x0, y0 = math.floor(at_x), math.floor(at_y)
        x1, y1, fx, fy = min(w - 1, x0 + 1), min(h - 1, y0 + 1), at_x - x0, at_y - y0
        corners = [image.getpixel(p) for p in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))]
        return [a * (1 - fx) * (1 - fy) + b * fx * (1 - fy) + c * (1 - fx) * fy + d * fx * fy
                for a, b, c, d in zip(*corners)]

    def test_every_pixel(self):
        rng = random.Random(1)
        image = Image.frombytes("RGB", (23, 17), rng.randbytes(23 * 17 * 3))
        for mode, size in (("L", (23, 17)), ("L", (10, 7)), ("RGB", (23, 17)), ("RGB", (10, 7))):
            depth = Image.frombytes(mode, size, rng.randbytes(size[0] * size[1] * len(mode)))
            for shift in ((5.3, 0), (0, -7.7), (60, -40.5)):
                out = DepthShift(data_url(image), data_url(depth), shift).shifted(*shift)
                worst = max(abs(a - b) for y in range(17) for x in range(23)
                            for a, b in zip(out.getpixel((x, y)), self.expected(image, depth, *shift, x, y)))
                with self.subTest(depth=(mode, *size), shift=shift):
                    self.assertLess(worst, 2)


if __name__ == "__main__":
    unittest.main()
