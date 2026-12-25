"""Pictures over the send limit: what they become, and how several share one request.
Twin of nanoodle-js tests/inline-image-fit.test.mjs."""

import io
import json
import os
import unittest
import warnings

from PIL import Image

from nanoodle import NanoodleError
from nanoodle.engine import Engine
from nanoodle.graph import Node
from nanoodle.inline_images import INLINE_IMAGE_BUDGET, _equal_share, fit_picture
from nanoodle.media import MEDIA_INLINE_MAX, make_data_url, parse_data_url
from nanoodle.transport import HttpResponse


def noise(width, height, fmt, see_through=False, **options):
    """A picture of random pixels, solid ones or some of them see-through."""
    mode = "RGBA" if see_through else "RGB"
    image = Image.frombytes(mode, (width, height), os.urandom(width * height * len(mode)))
    out = io.BytesIO()
    image.save(out, fmt, **({"compress_level": 1} if fmt == "PNG" else {"quality": 100}), **options)
    return make_data_url(out.getvalue(), "image/" + fmt.lower())


def inline(mime, length):
    """A file of about this many characters that nothing can read."""
    return ("data:%s;base64," % mime).ljust(length, "A")


def opened(url):
    return Image.open(io.BytesIO(parse_data_url(url)[1]))


def send(kind, fields, inp, catalog=None, answers=()):
    """Run one step against an offline provider: (bodies it posted, codes of its notices, the error or None).

    ``answers``: (status, JSON) of the first requests. The others are accepted."""
    bodies, answers = [], list(answers)

    def http(method, url, headers=None, body=None, timeout=None):
        status, answer = 200, {"data": {"status": "COMPLETED", "output": {
            "kind": "3d", "format": "glb", "model_url": "https://cdn.example/m.glb",
            "video": {"url": "https://cdn.example/v.mp4"}}}}
        if method == "POST":
            text = body.encode("utf-8") if isinstance(body, str) else body
            bodies.append({"length": len(text), **json.loads(text)})
            status, answer = answers.pop(0) if answers else (200, {
                "runId": "r", "data": [{"url": "https://cdn.example/x.png"}], "choices": [{"message": {"content": "ok"}}]})
        return HttpResponse(status, {"content-type": "application/json"}, json.dumps(answer).encode())

    engine = Engine("test-key", "https://api.invalid", http, poll_intervals={"video": 0.001, "model3d": 0.001})
    engine.catalog, error = catalog, None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            engine.run_node(Node("n", kind, {"model": "m", "prompt": "p", **fields}), inp, lambda *a, **k: None)
        except NanoodleError as failure:
            error = failure
    return bodies, engine.notices, error


class PictureCase(unittest.TestCase):
    def same(self, sent, expected, what=""):
        """Never compare such long texts in an assertion that prints them."""
        self.assertEqual(len(sent), len(expected), what)
        self.assertTrue(sent == expected, what)


class FitPictureTest(PictureCase):
    def test_a_turn_that_is_noted_in_a_webp_is_not_applied_as_in_browsers(self):
        turned = Image.Exif()
        turned[0x0112] = 6
        for fmt, shape in (("WEBP", 2), ("JPEG", 0.5)):
            url = noise(3000, 1500, fmt, exif=turned)
            made = opened(fit_picture(url, budget=len(url) - 1)[0])
            self.assertEqual(made.width / made.height, shape, fmt)

    def test_what_fits_and_links_stay_as_they_are(self):
        for url in (inline("image/png", INLINE_IMAGE_BUDGET), "https://cdn.example/large.png"):
            fitted, before, after = fit_picture(url)
            self.assertIs(fitted, url)
            self.assertEqual((before, after), (None, None))

    def test_an_opaque_picture_becomes_a_jpeg_of_its_own_size_whatever_it_was(self):
        for fmt, size in (("PNG", (1500, 1000)), ("JPEG", (2400, 1700)), ("WEBP", (2400, 1700))):
            with self.subTest(fmt):
                url = noise(*size, fmt)
                self.assertGreater(len(url), INLINE_IMAGE_BUDGET)
                fitted, before, after = fit_picture(url)
                made = opened(fitted)
                self.assertEqual((made.format, made.size, before, after), ("JPEG", size, size, size))
                self.assertLessEqual(len(fitted), INLINE_IMAGE_BUDGET)

    def test_an_alpha_channel_that_hides_nothing_does_not_count(self):
        image = Image.frombytes("RGB", (1300, 1000), os.urandom(1300 * 1000 * 3)).convert("RGBA")
        out = io.BytesIO()
        image.save(out, "PNG", compress_level=1)
        made = opened(fit_picture(make_data_url(out.getvalue(), "image/png"))[0])
        self.assertEqual((made.format, made.size), ("JPEG", (1300, 1000)))

    def test_pixels_go_only_when_a_jpeg_of_the_full_size_is_too_large_and_a_photo_stays_upright(self):
        exif = Image.Exif()
        exif[0x0112] = 6
        fitted, before, after = fit_picture(noise(2400, 1200, "JPEG", exif=exif), 1_000_000)
        self.assertEqual(before, (1200, 2400))
        self.assertLess(after[1], 2400)
        self.assertEqual(after[1], 2 * after[0])
        made = opened(fitted)
        self.assertEqual((made.format, made.size, made.getexif().get(0x0112, 1)), ("JPEG", after, 1))
        self.assertLessEqual(len(fitted), 1_000_000)

    def test_see_through_pixels_stay(self):
        fitted, before, after = fit_picture(noise(1200, 1100, "PNG", see_through=True))
        made = opened(fitted)
        self.assertEqual((made.format, made.mode, before), ("PNG", "RGBA", (1200, 1100)))
        self.assertLess(after[0], 1200)
        self.assertLess(made.getextrema()[3][0], 255)

    def test_a_jpeg_keeps_the_profile_of_its_colours(self):
        from PIL import ImageCms
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        made = opened(fit_picture(noise(1500, 1000, "PNG", icc_profile=profile))[0])
        self.assertEqual(made.info.get("icc_profile"), profile)

    def test_a_picture_that_cannot_be_read_is_refused(self):
        with self.assertRaises(NanoodleError) as ctx:
            fit_picture(inline("image/png", MEDIA_INLINE_MAX))
        self.assertEqual(ctx.exception.code, "body-too-large")
        self.assertIn("couldn't be made smaller", str(ctx.exception))

    def test_the_run_can_be_stopped_while_a_picture_is_made_smaller(self):
        looks = []

        def stop():
            looks.append(1)
            if len(looks) == 3:
                raise NanoodleError("run cancelled", code="cancelled")
        with self.assertRaises(NanoodleError) as ctx:
            fit_picture(noise(1300, 1100, "PNG"), 1000, stop)
        self.assertEqual(ctx.exception.code, "cancelled")


class ShareTest(PictureCase):
    def test_a_picture_that_needs_less_leaves_the_rest_to_the_others(self):
        self.assertEqual(_equal_share([5_000_000, 400_000, 0, 6_000_000], 4_400_000), 2_000_000)
        self.assertEqual(_equal_share([400_000, 0], 4_400_000), float("inf"))
        self.assertLess(_equal_share([], -5), 0)

    def test_pictures_that_are_each_too_large_go_out_together(self):
        wide, tall = noise(2400, 1600, "JPEG"), noise(1600, 2400, "JPEG")
        views = {"model3d": [{"id": "m", "modalities": ["image"], "supported_parameters": {
            "parameters": {"images": {"type": "array", "minItems": 2, "maxItems": 4}}}}]}
        clip, song = inline("video/mp4", 1_500_000), "data:audio/wav;base64," + "A" * 2_000_000

        def chat(body):
            return [part["image_url"]["url"] for part in body["messages"][-1]["content"] if "image_url" in part]

        def edited(body):
            return [body["imageDataUrl"], body["keyframes"][0]["image_url"]]
        for name, kind, inp, find, catalog in (
                ("edit", "edit", {"image": wide, "image2": tall}, lambda body: body["imageDataUrl"], None),
                ("start and end", "ivideo", {"image": wide, "endframe": tall},
                 lambda body: [body["imageDataUrl"], body["last_image"]], None),
                ("chat and a sound", "llm", {"img": wide, "img2": tall, "audio": song}, chat, None),
                ("beside a clip", "vedit", {"video": clip, "image": wide, "keyframe": tall}, edited, None),
                ("views", "model3d", {"image": wide, "image2": tall}, lambda body: body["images"], views)):
            with self.subTest(name):
                bodies, notices, error = send(kind, {}, inp, catalog)
                self.assertIsNone(error)
                self.assertEqual(len(bodies), 1)
                self.assertLessEqual(bodies[0]["length"], MEDIA_INLINE_MAX)
                first, second = map(opened, find(bodies[0]))
                self.assertEqual((first.format, second.format), ("JPEG", "JPEG"))
                self.assertTrue(first.width > first.height and second.height > second.width, "in their order")
                self.assertGreaterEqual(min(first.width, second.height), 1024)
                self.assertEqual([notice["code"] for notice in notices], ["image-resized"] * 2)
                self.assertRegex(notices[0]["message"], r"\d+×\d+ instead of 2400×1600")

    def test_a_small_picture_leaves_its_part_and_pictures_that_fit_are_not_touched(self):
        small, link = inline("image/png", 300_000), "https://cdn.example/i.png"
        bodies, _notices, error = send("edit", {}, {"image": small, "image2": noise(2400, 1600, "JPEG"), "image3": link})
        self.assertIsNone(error)
        sent = bodies[0]["imageDataUrl"]
        self.same(sent[0], small)
        self.assertGreater(len(sent[1]), 2_300_000, "more than half of the room")
        self.assertEqual(sent[2], link)
        # Over what is planned for pictures, but not over what a request may have.
        pair = [inline("image/png", 2_290_000), inline("image/png", 2_290_001)]
        bodies, notices, error = send("edit", {}, dict(zip(("image", "image2"), pair)))
        self.assertIsNone(error)
        for sent, original in zip(bodies[0]["imageDataUrl"], pair):
            self.same(sent, original)
        self.assertEqual(notices, [])

    def test_a_large_picture_leaves_room_for_a_long_text_to_a_chat_model(self):
        photo = noise(2400, 1600, "JPEG")
        for text in ('a "line"\n' * 60_000, "字" * 300_000):
            for kind, fields, inp in (("llm", {"prompt": text}, {"img": photo}), ("llm", {"system": text}, {"img": photo}),
                                      ("vision", {"q": text}, {"image": photo})):
                with self.subTest(kind, text=text[:3], fields=list(fields)):
                    bodies, _notices, error = send(kind, fields, inp)
                    self.assertIsNone(error)
                    self.assertEqual(len(bodies), 1)
        bodies, _notices, error = send("llm", {"prompt": "a" * 4_700_000}, {})
        self.assertEqual((error.code, bodies), ("body-too-large", []))
        self.assertRegex(str(error), "^request body is too large", "no picture is to blame")

    def test_files_that_do_not_fit_however_small_the_pictures_get_are_refused_before_anything_is_sent(self):
        photo, cutout = noise(2400, 1600, "JPEG"), noise(1200, 1100, "PNG", see_through=True)
        for what, kind, inp in (
                ("this video is too large to send", "vedit", {"video": inline("video/mp4", 4_475_000), "image": photo}),
                ("these pictures are too large to send", "edit", {"image%d" % i: cutout for i in range(1, 9)}),
                ("couldn't be made smaller", "edit", {"image": inline("image/png", 3_000_000), "image2": photo})):
            with self.subTest(what, kind=kind):
                bodies, notices, error = send(kind, {}, inp)
                self.assertEqual((error.code, bodies, notices), ("body-too-large", [], []))
                self.assertIn(what, str(error))

    def test_a_picture_that_kept_its_pixels_leaves_no_warning(self):
        bodies, notices, error = send("vision", {}, {"image": noise(1500, 1000, "PNG")})
        self.assertEqual((len(bodies), notices, error), (1, [], None))


if __name__ == "__main__":
    unittest.main()
