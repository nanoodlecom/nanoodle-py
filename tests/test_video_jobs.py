"""Video and 3D jobs: one paid submit, what the catalog keeps out, and the one allowed second submit."""

import io
import os
import struct
import unittest

from PIL import Image

from tests._util import FAST, MockedTest

from nanoodle import NanoodleError, RunError
from nanoodle.engine import Engine
from nanoodle.media import MEDIA_INLINE_MAX, make_data_url, parse_data_url
from nanoodle.video_nodes import _model3d_status_url

SUBMIT, STATUS = "/api/generate-video", "/api/video/status"


def wire(src, port, dst, to):
    return {"from": {"node": src, "port": port}, "to": {"node": dst, "port": to}}


def wav(seconds, rate=8000):
    pcm = bytes(2 * int(seconds * rate))
    head = struct.pack("<4sI4s4sIHHIIHH", b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, 1, rate, 2 * rate, 2, 16)
    return head + b"data" + struct.pack("<I", len(pcm)) + pcm


def big_photo():
    out = io.BytesIO()
    Image.frombytes("RGB", (1300, 1200), os.urandom(1300 * 1200 * 3)).save(out, "PNG")
    return make_data_url(out.getvalue(), "image/png")


class JobTest(MockedTest):
    def step(self, node, uploads=(), catalog=None, **opts):
        """A workflow with ``node`` (id "v") and one upload per (type, value, port)."""
        nodes, links = [node], []
        for i, (kind, value, port) in enumerate(uploads):
            field = {"upload": "image", "aupload": "audio", "vupload": "video", "mupload": "model"}[kind]
            nodes.append({"id": "u%d" % i, "type": kind, "fields": {field: value}})
            links.append(wire("u%d" % i, field, "v", port))
        return self.wf_dict({"nodes": nodes, "links": links}, catalog=catalog, **{**FAST, **opts})

    def finishes(self, output=None):
        self.mock.script("GET", STATUS, {"status": 200, "json": {"data": {
            "status": "COMPLETED", "output": output or {"video": {"url": "https://cdn.example/v.mp4"}}}}})

    def submits(self):
        return [r.json for r in self.mock.requests_to(SUBMIT)]


class LipsyncAudioLimitTest(JobTest):
    TOO_LONG = {"status": 400, "json": {"error": "INVALID_AUDIO_DURATION: up to 5 seconds"}}

    def lipsync(self, audio):
        return self.step({"id": "v", "type": "lipsync", "fields": {"model": "m"}},
                         [("upload", "https://host/face.png", "image"), ("aupload", audio, "audio")])

    def test_a_rejected_track_is_cut_and_sent_once_more(self):
        self.mock.script("POST", SUBMIT, [self.TOO_LONG, {"status": 200, "json": {"runId": "r", "cost": 0.5}}])
        self.finishes()
        with self.assertWarns(RuntimeWarning):
            result = self.lipsync(make_data_url(wav(8), "audio/wav")).run()
        first, second = self.submits()
        self.assertEqual(first["imageDataUrl"], second["imageDataUrl"])
        cut = parse_data_url(second["audioDataUrl"])[1]
        self.assertAlmostEqual((len(cut) - 44) / 2 / 24000, 4.9, delta=0.01)
        # The first request may have been billed: it was refused without a price.
        self.assertEqual((result.cost_usd, result.cost_exact), (0.5, False))
        (notice,) = result.notices
        self.assertEqual((notice["code"], notice["node_id"]), ("audio-trimmed", "v"))
        self.assertRegex(notice["message"], r"first 4\.9 s .* at most 5 s")

    def test_nothing_is_sent_again_after_a_job_id(self):
        self.mock.script("POST", SUBMIT, {"status": 200, "json": {"runId": "r", "cost": 0.5}})
        self.mock.script("GET", STATUS, {"status": 200, "json": {"data": {
            "status": "FAILED", "error": "INVALID_AUDIO_DURATION: up to 5 seconds"}}})
        with self.assertRaises(RunError) as ctx:
            self.lipsync(make_data_url(wav(8), "audio/wav")).run()
        self.assertEqual(len(self.submits()), 1)
        self.assertEqual(ctx.exception.result.nodes["v"].run_id, "r")

    def test_a_server_error_or_a_second_rejection_is_final(self):
        for replies, sent in (([{"status": 500, "json": {"error": "request too large"}}], 1),
                              ([self.TOO_LONG, self.TOO_LONG], 2)):
            with self.subTest(sent=sent):
                before = len(self.submits())
                self.mock.script("POST", SUBMIT, replies)
                with self.assertRaises(RunError):
                    self.lipsync(make_data_url(wav(8), "audio/wav")).run()
                self.assertEqual(len(self.submits()) - before, sent)


class CatalogTest(JobTest):
    def test_unlisted_dims_stay_home(self):
        self.mock.script("POST", SUBMIT, {"status": 200, "json": {"runId": "r"}})
        dims = {"resolution": "4k", "aspect": "16:9", "duration": "5"}
        for node_type, uploads, sent in (
                ("tvideo", [], {"aspect_ratio": "16:9", "duration": "5"}),
                ("vedit", [("vupload", "HTTPS://host/in.mp4", "video")], {}),
                ("model3d", [("upload", "https://host/a.png", "image")], {})):
            with self.subTest(type=node_type):
                self.finishes({"kind": "3d", "video": {"url": "https://cdn/x"}} if node_type == "model3d" else None)
                fields = {"model": "m", "prompt": "p", **dims}
                self.step({"id": "v", "type": node_type, "fields": fields}, uploads).run()
                body = self.submits()[-1]
                self.assertEqual({k: body[k] for k in ("resolution", "aspect_ratio", "duration") if k in body}, sent)
                self.assertEqual("videoUrl" in body, node_type == "vedit")

    def test_media_the_model_cannot_take_is_refused_before_anything_is_sent(self):
        face, clip = ("upload", "https://host/face.png", "image"), ("vupload", "https://host/in.mp4", "video")
        for node_type, uploads, kind, row in (
                ("vedit", [clip, face], "video", {"architecture": {"input_modalities": ["text", "video"]}}),
                # The same reason as in the other executors when the clip is missing too.
                ("vedit", [face], "video", {"architecture": {"input_modalities": ["text", "video"]}}),
                ("model3d", [face], "model3d", {"modalities": ["text"]})):
            with self.subTest(type=node_type):
                wf = self.step({"id": "v", "type": node_type, "fields": {"model": "m", "prompt": "p"}}, uploads,
                               {kind: [{"id": "m", **row}]})
                with self.assertRaises(NanoodleError) as ctx:
                    wf.run()
                self.assertEqual((ctx.exception.code, ctx.exception.node_id), ("unsupported-model-input", "v"))
        self.assertEqual(self.mock.requests, [])

    def test_extras_left_out_are_reported(self):
        self.mock.script("POST", SUBMIT, {"status": 200, "json": {"runId": "r"}})
        photo, mesh = "https://host/a.png", "https://host/a.glb"
        for node_type, uploads, catalog, gone in (
                ("tvideo", [("upload", photo, "ref%d" % i) for i in range(1, 7)], None, None),
                ("vedit", [("vupload", "https://host/in.mp4", "video"), ("upload", photo, "keyframe")],
                 {"video": [{"id": "m"}]}, "keyframes"),
                ("model3d", [("upload", photo, "image"), ("upload", photo, "image2")], None, "images"),
                ("model3d", [("upload", photo, "image"), ("mupload", mesh, "model")],
                 {"model3d": [{"id": "m", "modalities": ["image"]}]}, "model_url")):
            with self.subTest(type=node_type, gone=gone):
                self.finishes({"kind": "3d", "video": {"url": "https://cdn/x"}} if node_type == "model3d" else None)
                result = self.step({"id": "v", "type": node_type, "fields": {"model": "m", "prompt": "p"}},
                                   uploads, catalog).run()
                self.assertEqual([(n["code"], n["node_id"]) for n in result.notices], [("input-dropped", "v")])
                self.assertNotIn(gone, self.submits()[-1])

    def test_a_large_photo_is_made_smaller(self):
        self.mock.script("POST", SUBMIT, {"status": 200, "json": {"runId": "r"}})
        photo = big_photo()
        self.assertGreater(len(photo), MEDIA_INLINE_MAX)
        for node_type in ("ivideo", "model3d"):
            with self.subTest(type=node_type):
                self.finishes({"kind": "3d", "video": {"url": "https://cdn/x"}} if node_type == "model3d" else None)
                wf = self.step({"id": "v", "type": node_type, "fields": {"model": "m", "prompt": "p"}},
                               [("upload", "", "image")])
                wf.run({"u0.image": photo})
                self.assertLess(len(self.submits()[-1]["imageDataUrl"]), MEDIA_INLINE_MAX)

    def test_background_problems_have_codes(self):
        for fields, url, code in (({"modelOpts": {"output_format": "webm"}}, "https://host/a.png", "invalid-setting"),
                                  ({}, "data:image/png;base64,AAAA", "invalid-input")):
            with self.subTest(code=code), self.assertRaises(RunError) as ctx:
                self.step({"id": "v", "type": "vedit", "fields": {"model": "m", **fields}},
                          [("vupload", "https://host/in.mp4", "video"), ("upload", url, "background")]).run()
            self.assertEqual(ctx.exception.code, code)
        self.assertEqual(self.mock.requests, [])


class Model3dJobTest(JobTest):
    def test_3d_has_its_own_time_limit(self):
        self.mock.script("POST", SUBMIT, {"status": 200, "json": {"runId": "r"}})
        self.mock.script("GET", STATUS, {"status": 200, "json": {"status": "PROCESSING"}})
        node = {"id": "v", "type": "model3d", "fields": {"model": "m", "prompt": "a chair"}}
        with self.assertRaises(RunError) as ctx:
            self.step(node, poll_intervals={"model3d": 0.01}, timeouts={"video": 60, "model3d": 0.05}).run()
        self.assertIn("3D timed out", str(ctx.exception))
        self.assertIn("job r", str(ctx.exception))
        self.assertEqual(Engine("k", None, None, timeouts={"video": 0.01}).timeout_model3d, 25 * 60)

    def test_idol_returns_its_splat(self):
        output = {"kind": "3d", "model_url": "https://cdn/preview.glb", "model_mesh": {"url": "https://cdn/splat.ply"}}
        self.assertEqual(_model3d_status_url({"output": output}, "speridlabs/idol"), "https://cdn/splat.ply")
        self.assertEqual(_model3d_status_url({"output": output}, "other"), "https://cdn/preview.glb")


if __name__ == "__main__":
    unittest.main()
