"""Check MAGIXX jobs against their own upload, duration and pricing rules without contacting a provider."""

import json
import unittest
from pathlib import Path

from nanoodle import NanoodleError, Workflow, estimate_graph_cost, prompt_cap
from nanoodle.media import make_data_url
from nanoodle.prompt_caps import with_fitted_prompt
from nanoodle.transport import HttpResponse
from tests import fixture

MODEL = "wavespeed-ai/magixx"
RATES = {"360p": 0.03, "480p": 0.04, "540p": 0.05, "720p": 0.07, "1080p": 0.08, "2k": 0.11, "4k": 0.15}
PRICE = {"unit": "USD/billed_second", "default_duration": 5, "minimum_duration": 4, "maximum_duration": 30,
         "default_resolution": "720p", "per_second_by_resolution": RATES,
         "video_edit_per_second_by_resolution": {key: 2 * rate for key, rate in RATES.items()},
         "reference_image_usd": 0.015, "reference_audio_usd": 0, "video_extend_read_surcharge_seconds": 3}


def menu(default, *choices):
    return {"type": "string", "default": default, "options": [{"value": value} for value in choices]}


PARAMS = {
    "mode": menu("auto", "auto", "text-to-video", "image-to-video", "reference-to-video", "video-edit", "video-extend"),
    "task": menu(None, "generate", "edit", "extend"), "resolution": menu("720p", *RATES),
    "duration": {"type": "integer", "default": 5, "min": 4, "max": 30},
    "aspect_ratio": menu("", "16:9", "4:3"), "generate_audio": {"type": "boolean", "default": True},
    "seed": {"type": "integer", "min": -1, "max": 2147483647, "default": -1},
    "imageUrl": {"description": "First frame for image-to-video (or prepended as @image_1 in reference-to-video)."},
    "lastImageUrl": {"aliases": ["last_image"]}, "videoUrl": {"type": "string"},
    "reference_images": {"type": "array", "max_items": 10},
    "reference_videos": {"type": "array", "max_items": 3, "description": "HTTPS video URLs or uploaded videos."},
    "reference_audios": {"type": "array", "max_items": 3, "description": "HTTPS audio URLs."}}
ROW = {"id": MODEL, "architecture": {"input_modalities": ["text", "image", "video", "audio"]},
       "capabilities": {"text_to_video": True, "image_to_video": True, "video_to_video": True},
       "pricing": PRICE, "supported_parameters": {
           "parameters": PARAMS, "max_prompt_characters": 15000,
           "prompt_length": {"status": "known", "unit": "utf16_code_units", "trim_whitespace": True}}}
CATALOG = {"video": [ROW]}


def graph(kind="tvideo", wires=None, opts=None, **fields):
    nodes = [{"id": "job", "type": kind, "fields": {"model": MODEL, "prompt": "p", "modelOpts": opts or {}, **fields}}]
    links = []
    for port, seconds in (wires or {}).items():
        out = "video" if "video" in port else "audio" if "audio" in port else "image"
        source = {"image": "upload", "audio": "aupload", "video": "vupload"}[out]
        value = seconds if isinstance(seconds, str) else "https://files.example/" + port
        own = {out: value}
        if isinstance(seconds, (float, int)):
            own["duration"] = seconds
        nodes.append({"id": port, "type": source, "fields": own})
        links.append({"from": {"node": port, "port": out}, "to": {"node": "job", "port": port}})
    return {"nodes": nodes, "links": links}


def quote(data, strict=False, catalog=CATALOG):
    return next(item for item in estimate_graph_cost(data, catalog, strict=strict).items if item["node_id"] == "job")


class MagixxTest(unittest.TestCase):
    def submit(self, data):
        self.sent = []

        def http(method, url, body=None, **kwargs):
            if method == "POST":
                self.assertTrue(url.endswith("/api/generate-video"))
                self.sent.append(json.loads(body))
                return HttpResponse(200, {"content-type": "application/json", "x-cost": "1.23"}, b'{"runId":"r"}')
            self.assertTrue(url.endswith("/api/video/status?requestId=r"))
            return HttpResponse(200, {"content-type": "application/json"},
                                b'{"status":"COMPLETED","output":{"url":"https://files.example/done.mp4"}}')
        result = Workflow.from_dict(data, api_key="test-key", base_url="https://api.example", http=http,
                                    catalog=CATALOG, poll_intervals={"video": 0.001}).run()
        self.assertEqual(result.cost_usd, 1.23)
        self.assertEqual(len(self.sent), 1)
        return self.sent[0]

    def test_first_last_and_sound_are_free_unless_the_first_picture_is_a_reference(self):
        data = graph("ivideo", {"image": None, "endframe": None}, {"generateAudio": "oFF", "seed": "42"})
        body = self.submit(data)
        self.assertIs(body["generate_audio"], False)
        self.assertNotIn("generateAudio", body)
        self.assertEqual(body["seed"], 42)
        self.assertIn("last_image", body)
        self.assertAlmostEqual(quote(data)["usd"], 0.35)
        data = graph("ivideo", {"image": None, "ref1": None, "refaudio1": None})
        self.assertEqual(self.submit(data)["mode"], "reference-to-video")
        self.assertAlmostEqual(quote(data, strict=True)["usd"], 0.38)

    def test_prompt_cap_uses_utf16_after_trimming_and_preserves_the_original_graph(self):
        node = graph(prompt="  " + "🎥" * 7500 + "  ")["nodes"][0]
        fields = node["fields"]
        self.assertIsNone(prompt_cap(node))
        self.assertEqual(prompt_cap(node, CATALOG), 15000)
        self.assertEqual(prompt_cap(node, CATALOG, {"video:" + MODEL: 32}), 32)
        fitted, note = with_fitted_prompt(node, fields, CATALOG)
        self.assertIs(fitted, fields)
        self.assertIsNone(note)
        fields["prompt"] += "tail"
        fitted, note = with_fitted_prompt(node, fields, CATALOG)
        self.assertEqual(note, {"from": 15008, "to": 15000, "cap": 15000})
        self.assertEqual(fitted["prompt"], "🎥" * 7500)
        self.assertTrue(fields["prompt"].endswith("tail"))
        unknown = dict(ROW, supported_parameters={"max_prompt_characters": 12, "prompt_length": {"unit": "bytes"}})
        self.assertIsNone(prompt_cap(node, {"video": [unknown]}))

    def test_every_resolution_uses_the_ceiling_of_the_sum_after_flooring_each_clip(self):
        for tier, rate in RATES.items():
            data = graph(wires={"refvideo3": 2.4, "refvideo1": 0.5, "refvideo2": 3.1, "ref1": None},
                         duration="7", resolution=tier)
            self.assertAlmostEqual(quote(data, strict=True)["usd"], rate * (7 + 8) + 0.015)
        self.assertEqual(self.submit(data)["reference_videos"], ["https://files.example/refvideo%d" % i
                                                                  for i in (1, 2, 3)])

    def test_a_missing_duration_is_unpriced_unless_the_cap_is_already_certain(self):
        self.assertIsNone(quote(graph(wires={"refvideo1": None}))["usd"])
        self.assertIsNone(quote(graph("vedit", {"video": None}))["usd"])
        for seconds in (28, 35):
            data = graph(wires={"refvideo1": seconds, "refvideo2": None})
            self.assertAlmostEqual(quote(data, strict=True)["usd"], 35 * 0.07)

    def test_a_held_video_overrides_a_stale_duration_and_is_uploaded_as_a_reference(self):
        clip = make_data_url(Path(fixture("media/clipA.mp4")).read_bytes(), "video/mp4")
        data = graph(wires={"refvideo": clip})
        data["nodes"][1]["fields"]["duration"] = 22
        self.assertEqual(self.submit(data)["reference_videos"], [clip])
        self.assertAlmostEqual(quote(data)["usd"], (5 + 2) * 0.07)

    def test_edit_uses_clamped_source_time_and_extension_uses_only_added_and_read_time(self):
        for seconds, billed in ((1.5, 4), (6.1, 7), (45, 30)):
            data = graph("vedit", {"video": seconds, "ref1": None}, {"duration": 21, "aspect_ratio": "4:3"},
                         duration=14, aspect="4:3")
            body = self.submit(data)
            self.assertEqual(body["mode"], "video-edit")
            self.assertNotIn("duration", body)
            self.assertNotIn("aspect_ratio", body)
            self.assertAlmostEqual(quote(data)["usd"], billed * 0.14 + 0.015)
        data = graph("vedit", {"video": None, "ref1": None, "refaudio": None}, {"task": "extend"},
                     duration="7", aspect="4:3")
        body = self.submit(data)
        self.assertEqual((body["mode"], body["task"], body["duration"]), ("video-extend", "extend", "7"))
        self.assertNotIn("aspect_ratio", body)
        self.assertAlmostEqual(quote(data)["usd"], 10 * 0.07 + 0.015)

    def test_saved_aliases_are_counted_once_and_a_wire_replaces_the_entire_list(self):
        opts = {"referenceImages": '["https://files.example/a","https://files.example/b"]'}
        data = graph(opts=opts)
        self.assertAlmostEqual(quote(data)["usd"], 0.38)
        self.assertEqual(len(self.submit(data)["reference_images"]), 2)
        data = graph(wires={"ref": None}, opts=opts)
        body = self.submit(data)
        self.assertEqual(body["reference_images"], ["https://files.example/ref"])
        self.assertNotIn("referenceImages", body)
        self.assertAlmostEqual(quote(data)["usd"], 0.365)

    def test_saved_options_cannot_replace_the_model_or_fitted_prompt(self):
        data = graph(opts={"model": "stale", "prompt": "stale"}, prompt="p" * 15001)
        with self.assertWarnsRegex(RuntimeWarning, "prompt trimmed"):
            body = self.submit(data)
        self.assertEqual(body["model"], MODEL)
        self.assertEqual(body["prompt"], "p" * 15000)
        self.assertEqual(quote(data)["basis"], "catalog")

    def test_saved_and_wired_references_need_usable_public_links(self):
        for url in ("https:", "https://localhost/clip", "https://name@files.example/media"):
            for field, key in (("refaudio", "audios"), ("ref", "images"), ("refvideo", "videos")):
                for data in (graph(opts={key: [url]}), graph(wires={field: url})):
                    with self.subTest(url=url, field=field), self.assertRaises(NanoodleError) as ctx:
                        self.submit(data)
                    self.assertEqual(ctx.exception.code, "invalid-input")
                    self.assertEqual(self.sent, [])

    def test_added_seconds_are_not_the_length_of_a_later_edits_source(self):
        data = graph("vedit", {"video": 12}, {"task": "extend"}, duration="7")
        data["nodes"].append({"id": "later", "type": "vedit", "fields": {"model": MODEL, "prompt": "p"}})
        data["links"].append({"from": {"node": "job", "port": "video"}, "to": {"node": "later", "port": "video"}})
        estimate = estimate_graph_cost(data, CATALOG, strict=True)
        self.assertIsNone(next(item["usd"] for item in estimate.items if item["node_id"] == "later"))

    def test_invalid_settings_and_media_never_submit(self):
        bad = [{"task": "extend"}, {"mode": ["auto"]}, {"seed": True}, {"seed": -2}, {"seed": "2.5"},
               {"seed": 2147483648}, {"generateAudio": "sometimes"}, {"images": "broken"}]
        for opts in bad:
            with self.subTest(opts=opts), self.assertRaises(NanoodleError) as ctx:
                self.submit(graph(opts=opts))
            self.assertEqual(ctx.exception.code, "invalid-setting")
            self.assertEqual(self.sent, [])
        for data in (graph("vedit", {"video": 3, "refaudio1": None}),
                     graph("ivideo", {"image": None, **{"ref%d" % i: None for i in range(1, 11)}}),
                     graph(wires={"refaudio2": "http://files.example/a.wav"}),
                     graph(opts={"mode": "reference-to-video"}), graph(opts={"videoUrl": "https://files.example/v"})):
            with self.assertRaises(NanoodleError):
                self.submit(data)
            self.assertEqual(self.sent, [])

    def test_a_writer_cannot_enable_avatar_or_supply_a_prompt_in_the_options(self):
        for kind, media, prompt, code in (
                ("lipsync", {"image": None, "audio": 6}, "Nod", "invalid-setting"),
                ("ivideo", {"image": None}, "", "missing-input"),
                ("vedit", {"video": 6}, "", "missing-input")):
            for pending in (False, True):
                data = graph(kind, media, prompt=prompt)
                data["nodes"].insert(0, {"id": "writer", "type": "llm", "fields": {"model": "c", "prompt": "Settings"}})
                if pending:
                    data["links"].append({"from": {"node": "writer", "port": "text"},
                                          "to": {"node": "job", "port": "modelOpts"}})
                with self.subTest(step=kind, pending=pending):
                    if kind == "lipsync":
                        self.assertIsNone(quote(data)["usd"])
                    with self.assertRaises(NanoodleError) as caught:
                        self.submit(data)
                    self.assertEqual(caught.exception.code, code)
                    self.assertEqual(self.sent, [])
