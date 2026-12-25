"""What goes out for a step and how its answer is read: rules shared by all steps
of a kind, each checked through a run against the mock provider."""

import base64
import io
import json
import random
import unittest
from unittest import mock

from PIL import Image
from tests._util import FAST, MockedTest
from tests.harness import MockNanoGPT, chat_response, image_response, video_status

from nanoodle import NanoodleError, RunError
from nanoodle.inline_images import INLINE_IMAGE_BUDGET, fit_image_inline, mask_to_source
from nanoodle.media import MEDIA_INLINE_MAX, make_data_url, parse_data_url

CHAT = "/api/v1/chat/completions"
IMAGES = "/v1/images/generations"
SPEECH = "/api/v1/audio/speech"
LORA = "https://huggingface.co/acme/style/%s/main/style.safetensors"


def picture(size, mode="RGB", fmt="PNG", noise=False, orientation=None):
    if noise:
        bands = len(Image.new(mode, (1, 1)).getbands())
        image = Image.frombytes(mode, size, random.Random(1).randbytes(size[0] * size[1] * bands))
    else:
        image = Image.new(mode, size, "white")
    options = {}
    if orientation:
        exif = Image.Exif()
        exif[0x0112] = orientation
        options["exif"] = exif
    out = io.BytesIO()
    image.save(out, fmt, **options)
    return make_data_url(out.getvalue(), "image/" + fmt.lower())


def opened(url):
    return Image.open(io.BytesIO(parse_data_url(url)[1]))


class StepTest(MockedTest):
    def run_step(self, kind, fields, wires=(), **opts):
        """Run one step "n" with (port, source type, value) wired in."""
        field = {"upload": "image", "aupload": "audio", "vupload": "video", "text": "text"}
        nodes = [{"id": "n", "type": kind, "name": "Out", "fields": fields}]
        links = []
        for i, (port, source, value) in enumerate(wires):
            nodes.append({"id": "s%d" % i, "type": source, "fields": {field[source]: value}})
            links.append({"id": "l%d" % i, "from": {"node": "s%d" % i, "port": field[source]},
                          "to": {"node": "n", "port": port}})
        return self.wf_dict({"nodes": nodes, "links": links}, **{**FAST, **opts}).run()

    def refused(self, code, *args, **opts):
        """The step must fail before anything is sent."""
        with self.assertRaises(NanoodleError) as ctx:
            self.run_step(*args, **opts)
        self.assertEqual((ctx.exception.code, ctx.exception.node_id), (code, "n"))
        self.assertEqual(self.mock.requests, [])
        return str(ctx.exception)

    def sent(self, path):
        return self.mock.requests_to(path, "POST")[-1].json


class CatalogGateTest(StepTest):
    def catalog(self, **row):
        return {"chat": [dict({"id": "m"}, **row)]}

    def test_media_a_model_cannot_take_is_refused_before_paying(self):
        blind = self.catalog(capabilities={"vision": False})
        photo = picture((2, 2))
        self.refused("unsupported-model-input", "vision", {"model": "m", "prompt": "p"},
                     [("image", "upload", photo)], catalog=blind)
        self.refused("unsupported-model-input", "llm", {"model": "m", "prompt": "p"},
                     [("img1", "upload", photo)], catalog=blind)
        self.refused("unsupported-model-input", "llm", {"model": "m", "prompt": "p"},
                     [("audio", "aupload", "data:audio/wav;base64,UklGRg==")], catalog=blind)

    def test_what_the_catalog_does_not_say_is_no_reason_to_refuse(self):
        self.mock.script("POST", CHAT, chat_response("ok"))
        for catalog in (None, {"chat": []}, self.catalog(), {"chat": [{"id": "other", "capabilities": {}}]}):
            result = self.run_step("vision", {"model": "m", "prompt": "p"}, [("image", "upload", picture((2, 2)))],
                                   catalog=catalog)
            self.assertEqual(result["Out"], "ok")

    def test_more_edit_sources_than_the_model_takes_are_left_out_with_a_notice(self):
        self.mock.script("POST", IMAGES, image_response(urls=["https://x/1.png"]))
        photos = [picture((n, 1)) for n in (1, 2, 3)]
        with self.assertWarnsRegex(RuntimeWarning, "dropped 1 image"):
            result = self.run_step(
                "edit", {"model": "m", "prompt": "p"},
                [(port, "upload", url) for port, url in zip(("image", "image2", "image3"), photos)],
                catalog={"image": [{"id": "m", "supported_parameters": {"max_input_images": 2}}]})
        self.assertEqual(self.sent(IMAGES)["imageDataUrl"], photos[:2])
        self.assertEqual([(n["code"], n["node_id"]) for n in result.notices], [("input-dropped", "n")])


class CostTest(StepTest):
    def test_the_price_comes_from_the_body_then_the_headers_in_order(self):
        pricing = json.dumps({"amount": 0.4})
        for body, headers, usd in (
                ({"cost": 0.1}, {"x-cost": "0.2"}, 0.1),
                ({}, {"x-cost": "0.2", "x-nano-cost": "0.3", "x-nanogpt-pricing": pricing}, 0.2),
                ({}, {"x-nano-cost": "0.3", "x-nanogpt-pricing": pricing}, 0.3),
                ({}, {"x-nanogpt-pricing": pricing}, 0.4),
                ({}, {"x-nanogpt-pricing": "{broken"}, None)):
            reply = chat_response("ok")
            reply["json"].update(body)
            self.mock.script("POST", CHAT, dict(reply, headers=headers))
            result = self.run_step("llm", {"model": "m", "prompt": "p"})
            self.assertAlmostEqual(result.cost_usd, usd or 0.0)
            self.assertEqual(result.cost_exact, usd is not None, headers)

    def test_an_unreadable_answer_keeps_its_price(self):
        self.mock.script("POST", CHAT, {"status": 200, "body": b"<html>", "headers": {"x-cost": "0.2"}})
        with self.assertRaises(RunError) as ctx:
            self.run_step("llm", {"model": "m", "prompt": "p"})
        result = ctx.exception.result
        self.assertEqual((result.nodes["n"].code, result.cost_usd, result.cost_exact), ("empty-result", 0.2, True))


    def test_a_price_in_the_headers_of_an_error_was_charged(self):
        self.mock.script("POST", CHAT, {"status": 500, "body": b"x", "headers": {"x-cost": "0.5"}})
        with self.assertRaises(RunError) as ctx:
            self.run_step("llm", {"model": "m", "prompt": "p"})
        result = ctx.exception.result
        self.assertEqual((result.nodes["n"].cost_usd, result.cost_usd, result.cost_exact), (0.5, 0.5, True))


class PollTest(StepTest):
    MUSIC = ("music", {"model": "m", "prompt": "p"})

    def setUp(self):
        super().setUp()
        self.mock.script("POST", SPEECH, {"status": 200, "json": {"runId": "job-1", "cost": 0.1}})

    def failed(self, **opts):
        with self.assertRaises(RunError) as ctx:
            self.run_step(*self.MUSIC, **opts)
        result = ctx.exception.result
        self.assertAlmostEqual(result.cost_usd, 0.1)
        self.assertIn("job-1", result.nodes["n"].error)
        self.assertEqual(result.nodes["n"].run_id, "job-1")
        self.assertEqual(len(self.mock.requests_to(SPEECH)), 1)
        return result.nodes["n"].code

    def test_failed_checks_in_a_row_end_the_wait_and_a_good_one_starts_the_count_again(self):
        bad, pending = {"status": 503}, {"status": 200, "json": {"status": "pending"}}
        self.mock.script("GET", "/api/tts/status", [bad, bad, pending, {"status": 429}, bad, bad])
        self.assertEqual(self.failed(max_poll_failures=3), "poll-timeout")
        self.assertEqual(len(self.mock.requests_to("/api/tts/status")), 6)

    def test_a_status_nobody_knows_is_waited_for_but_not_forever(self):
        def status(word):
            return {"status": 200, "json": {"status": word}}
        self.mock.script("GET", "/api/tts/status", [*map(status, ("odd", "odd", "queued", "odd", "", "odd"))])
        self.assertEqual(self.failed(max_poll_failures=3), "poll-timeout")
        self.assertEqual(len(self.mock.requests_to("/api/tts/status")), 6)

    def test_a_refused_check_is_final(self):
        self.mock.script("GET", "/api/tts/status", {"status": 404, "body": b"unknown job"})
        self.assertEqual(self.failed(), "http")
        self.assertEqual(len(self.mock.requests_to("/api/tts/status")), 1)

    def test_a_job_that_outlasts_its_limit_is_named(self):
        self.mock.script("GET", "/api/tts/status", {"status": 200, "json": {"status": "pending"}})
        self.assertEqual(self.failed(timeouts={"audio": 0.1}), "timeout")


class ContentRetryTest(StepTest):
    LINK = "/api/generate-video/content"

    def video(self, link, replies):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "job-1", "cost": 0.1}})
        self.mock.script("GET", "/api/video/status", video_status("COMPLETED", url=link))
        self.mock.script("GET", self.LINK, replies)
        with mock.patch("nanoodle.engine._READ_RETRY_DELAYS_S", (0, 0)):
            return self.run_step("tvideo", {"model": "m", "prompt": "p"})

    def test_a_passing_failure_does_not_lose_a_paid_video(self):
        file = {"status": 200, "headers": {"Content-Type": "video/mp4"}, "body": b"mp4"}
        result = self.video(self.LINK, [{"status": 503}, {"status": 425}, file])
        self.assertEqual(result["Out"].bytes(), b"mp4")

    def test_what_cannot_be_fetched_names_its_job(self):
        for link, reply, asked in ((self.LINK, {"status": 503}, 3), (self.LINK, {"status": 404}, 1),
                                   ("/api/check-balance", {"status": 200}, 0),
                                   (self.LINK + "/../../check-balance", {"status": 200}, 0)):
            self.mock.reset()
            with self.subTest(link=link, reply=reply), self.assertRaises(RunError) as ctx:
                self.video(link, reply)
            node = ctx.exception.result.nodes["n"]
            self.assertEqual(node.code, "download")
            self.assertIn("job-1", node.error)
            self.assertAlmostEqual(ctx.exception.result.cost_usd, 0.1)
            self.assertEqual(len(self.mock.requests) - len(self.mock.requests_to("/api/generate-video", "POST"))
                             - len(self.mock.requests_to("/api/video/status")), asked)

    def test_another_servers_answer_cannot_have_a_link_fetched_with_the_key(self):
        endpoint = MockNanoGPT().start()
        self.addCleanup(endpoint.stop)
        link = self.mock.base_url + self.LINK
        endpoint.script("POST", "/v1/images", image_response(urls=[link]))
        self.mock.script("GET", self.LINK, {"status": 200, "headers": {"Content-Type": "image/png"}, "body": b"x"})
        self.run_step("endpoint", {"url": endpoint.base_url + "/v1/images", "kind": "image", "mode": "image",
                                   "prompt": "p", "model": "m"})
        self.assertTrue(endpoint.requests)
        self.assertFalse([r for r in self.mock.requests if "authorization" in r.headers])


class LoraTest(StepTest):
    def image(self, model, **fields):
        self.mock.script("POST", IMAGES, image_response(urls=["https://x/1.png"]))
        self.run_step("image", dict({"model": model, "prompt": "p"}, **fields))
        return self.sent(IMAGES)

    def test_a_huggingface_page_becomes_its_download_link(self):
        body = self.image("flux-lora", loras=[{"url": LORA % "blob", "strength": "0.7"}])
        self.assertEqual((body["lora_url"], body["lora_strength"]), (LORA % "resolve", 0.7))

    def test_settings_no_request_can_carry_stop_the_run_before_an_earlier_step_is_paid(self):
        self.mock.script("POST", CHAT, chat_response("words"))
        for kind, fields in (("image", {"model": "flux-lora", "loraUrl": "https://civitai.com/models/9"}),
                             ("image", {"model": "custom-civitai", "customCivitaiAir": "nonsense"}),
                             ("music", {"model": "m", "extraJson": "[1]"})):
            graph = {"nodes": [{"id": "a", "type": "llm", "fields": {"model": "m", "prompt": "p"}},
                               {"id": "n", "type": kind, "fields": fields}],
                     "links": [{"id": "l", "from": {"node": "a", "port": "text"},
                                "to": {"node": "n", "port": "prompt"}}]}
            with self.subTest(fields=fields), self.assertRaises(NanoodleError) as ctx:
                self.wf_dict(graph).run()
            self.assertEqual(ctx.exception.code, "invalid-setting")
        self.assertEqual(self.mock.requests, [])

    def test_a_civitai_page_link_gives_the_air_id(self):
        body = self.image("custom-civitai", customCivitaiAir="https://civitai.com/models/12/x?modelVersionId=34",
                          negativePrompt="fog")
        self.assertEqual((body["customCivitaiAir"], body["negative_prompt"]), ("civitai:12@34", "fog"))


class InlineImageTest(StepTest):
    def test_a_picture_that_fits_is_sent_as_it_is(self):
        for url in (picture((3, 3)), "https://x/large.png"):
            self.assertIs(fit_image_inline(url), url)

    def test_a_large_picture_is_made_smaller_as_a_resize_step_does_it(self):
        for mode, fmt, result in (("RGB", "PNG", "PNG"), ("RGBA", "PNG", "PNG"), ("RGB", "BMP", "JPEG")):
            url = picture((1500, 1000), mode, fmt, noise=True)
            self.assertGreater(len(url), INLINE_IMAGE_BUDGET)
            small = opened(fit := fit_image_inline(url))
            self.assertLessEqual(len(fit), INLINE_IMAGE_BUDGET)
            self.assertEqual(small.format, result)
            self.assertAlmostEqual(small.width / small.height, 1.5, places=2)

    def test_a_large_picture_that_cannot_be_read_is_refused(self):
        with self.assertRaises(NanoodleError) as ctx:
            fit_image_inline("data:image/png;base64," + "A" * MEDIA_INLINE_MAX)
        self.assertEqual(ctx.exception.code, "body-too-large")

    def test_a_vision_step_sends_the_smaller_picture_once(self):
        self.mock.script("POST", CHAT, chat_response("ok"))
        with self.assertWarnsRegex(RuntimeWarning, "made smaller"):
            self.run_step("vision", {"model": "m", "prompt": "p"},
                          [("image", "upload", picture((1500, 1000), noise=True))])
        self.assertEqual(len(self.mock.requests), 1)

    def test_the_request_limit_counts_bytes_not_characters(self):
        text = "é" * (MEDIA_INLINE_MAX * 2 // 3)
        with self.assertRaises(RunError) as ctx:
            self.run_step("llm", {"model": "m", "prompt": text})
        self.assertEqual(ctx.exception.result.nodes["n"].code, "body-too-large")
        self.assertEqual(self.mock.requests, [])


class MaskTest(unittest.TestCase):
    def mask(self, mask, source):
        return opened(mask_to_source(mask, source, None))

    def test_the_mask_gets_the_size_the_source_is_shown_at(self):
        self.assertEqual(self.mask(picture((8, 8)), picture((40, 20))).size, (40, 20))
        turned = picture((40, 20), fmt="JPEG", orientation=6)
        self.assertEqual(self.mask(picture((8, 8)), turned).size, (20, 40))

    def test_what_the_mask_leaves_transparent_is_kept(self):
        out = io.BytesIO()
        Image.new("RGBA", (4, 4), (255, 255, 255, 0)).save(out, "PNG")
        done = self.mask(make_data_url(out.getvalue(), "image/png"), picture((4, 4)))
        self.assertEqual((done.mode, done.getextrema()), ("RGB", ((0, 0),) * 3))

    def test_a_half_transparent_mask_is_scaled_as_a_canvas_does_it(self):
        # Colours count by their opacity, then it is drawn on black. The JavaScript version sends the same.
        image, out = Image.new("RGBA", (2, 1), (0, 0, 0, 0)), io.BytesIO()
        image.putpixel((0, 0), (255, 255, 255, 255))
        image.save(out, "PNG")
        done = self.mask(make_data_url(out.getvalue(), "image/png"), picture((4, 1)))
        for x, expected in enumerate((255, 191, 64, 0)):
            self.assertAlmostEqual(done.getpixel((x, 0))[0], expected, delta=2)

    def test_a_hosted_source_is_read_for_its_size(self):
        read = mock.Mock(return_value=parse_data_url(picture((9, 5)))[1])
        self.assertEqual(opened(mask_to_source(picture((2, 2)), "https://x/a.png", read)).size, (9, 5))
        read.assert_called_once_with("https://x/a.png")

    def test_unreadable_pictures_are_named(self):
        junk = "data:image/png;base64," + base64.b64encode(b"junk").decode()
        for args, what in (((junk, picture((2, 2))), "the mask"), ((picture((2, 2)), junk), "the source image")):
            with self.assertRaisesRegex(NanoodleError, what) as ctx:
                self.mask(*args)
            self.assertEqual(ctx.exception.code, "media-failed")


if __name__ == "__main__":
    unittest.main()
