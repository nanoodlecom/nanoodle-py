"""Check MAGIXX jobs against their own upload, duration and pricing rules without contacting a provider."""

import json
import unittest
from copy import deepcopy
from pathlib import Path

from nanoodle import NanoodleError, Workflow, estimate_graph_cost, prompt_cap
from nanoodle.catalog import catalog_item
from nanoodle.media import make_data_url
from nanoodle.models import current_model
from nanoodle.prompt_caps import learn_prompt_cap, with_fitted_prompt
from nanoodle.transport import HttpResponse
from tests import fixture

MODEL = "magixx"
LEGACY = "wavespeed-ai/magixx"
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
    def submit(self, data, catalog=CATALOG, *, listed=None, settings=None, writer_model=None):
        self.sent = []
        self.calls = []

        def http(method, url, body=None, **kwargs):
            if method == "POST" and url.endswith("/api/v1/chat/completions"):
                self.calls.append("writer")
                self.assertIsNotNone(writer_model)
                reply = {"choices": [{"message": {"content": writer_model}}]}
                return HttpResponse(200, {"content-type": "application/json", "x-cost": "0.33"},
                                    json.dumps(reply).encode())
            if method == "POST":
                self.calls.append("video")
                self.sent.append(json.loads(body))
                self.assertTrue(url.endswith("/api/generate-video"))
                return HttpResponse(200, {"content-type": "application/json", "x-cost": "1.23"}, b'{"runId":"r"}')
            if url.endswith("/api/v1/video-models"):
                self.calls.append("catalog")
                return HttpResponse(200, {"content-type": "application/json"}, json.dumps({"data": listed}).encode())
            self.assertTrue(url.endswith("/api/video/status?requestId=r"))
            return HttpResponse(200, {"content-type": "application/json"},
                                b'{"status":"COMPLETED","output":{"url":"https://files.example/done.mp4"}}')
        self.workflow = Workflow.from_dict(data, api_key="test-key", base_url="https://api.example", http=http,
                                           catalog=catalog, poll_intervals={"video": 0.001})
        result = self.workflow.run(settings=settings)
        self.assertAlmostEqual(result.cost_usd, 1.23 if writer_model is None else 1.56)
        self.assertEqual(len(self.sent), 1)
        return self.sent[0]

    def test_either_name_uses_current_requests_without_rewriting_the_graph_or_catalog(self):
        for saved in (MODEL, LEGACY):
            for listed in (MODEL, LEGACY):
                with self.subTest(saved=saved, listed=listed):
                    catalog = {"video": [dict(ROW, id=listed)]}
                    data = graph("ivideo", {"image": None, "ref1": None}, {"seed": "42", "generate_audio": "on"},
                                 model=saved)
                    before = deepcopy((data, catalog))
                    body = self.submit(data, catalog)
                    self.assertEqual(self.calls, ["video"])
                    self.assertEqual((body["model"], body["mode"]), (MODEL, "reference-to-video"))
                    self.assertEqual(body["reference_images"], ["https://files.example/ref1"])
                    self.assertIs(body["generate_audio"], True)
                    self.assertEqual(body["seed"], 42)
                    price = quote(data, catalog=catalog)
                    self.assertEqual((price["model"], price["basis"]), (MODEL, "catalog"))
                    self.assertAlmostEqual(price["usd"], 0.38)
                    self.assertEqual(self.workflow.graph.node("job").fields["model"], saved)
                    self.assertEqual((data, catalog), before)
                    edit = graph("vedit", {"video": 6}, {"task": "extend"}, model=saved, duration="7")
                    body = self.submit(edit, None, listed=catalog["video"])
                    self.assertEqual(self.calls, ["catalog", "video"])
                    self.assertEqual((body["model"], body["mode"], body["duration"]), (MODEL, "video-extend", "7"))

    def test_a_missing_listing_stops_before_an_options_writer(self):
        for saved in (MODEL, LEGACY):
            data = graph(model=saved)
            data["nodes"].insert(0, {"id": "writer", "type": "llm", "fields": {"model": "c", "prompt": "Settings"}})
            data["links"].append({"from": {"node": "writer", "port": "text"},
                                  "to": {"node": "job", "port": "modelOpts"}})
            with self.assertRaisesRegex(NanoodleError, "“magixx”") as caught:
                self.submit(data, None, listed=[{"id": "other/magixx"}])
            self.assertEqual(caught.exception.code, "unsupported-model-input")
            self.assertEqual(self.calls, ["catalog"])
            with self.assertRaises(NanoodleError) as caught:
                self.submit(graph(model=saved, opts={"seed": "2.5"}))
            self.assertEqual(caught.exception.code, "invalid-setting")
            self.assertEqual(self.calls, [])

    def test_a_writer_can_choose_the_model_after_a_single_public_lookup(self):
        for kind, wires in (("tvideo", {}), ("ivideo", {"image": None}), ("vedit", {"video": 6})):
            data = graph(kind, wires, model="other")
            data["nodes"].insert(0, {"id": "writer", "type": "llm", "fields": {"model": "c", "prompt": "Model"}})
            data["links"].append({"from": {"node": "writer", "port": "text"},
                                  "to": {"node": "job", "port": "model"}})
            for chosen in (MODEL, LEGACY, "other/magixx"):
                with self.subTest(kind=kind, chosen=chosen):
                    expected = MODEL if chosen == LEGACY else chosen
                    body = self.submit(data, None, listed=[ROW], writer_model=chosen)
                    self.assertEqual(self.calls, ["catalog", "writer", "video"])
                    self.assertEqual(body["model"], expected)
                    self.assertEqual(self.submit(data, writer_model=chosen)["model"], expected)
                    self.assertEqual(self.calls, ["writer", "video"])
            self.submit(graph(kind, wires, model="other"), None)
            self.assertEqual(self.calls, ["video"])

    def test_current_terms_take_priority_without_masking_actual_duplicates(self):
        old = dict(ROW, id=LEGACY, pricing=dict(PRICE, per_second_by_resolution={**RATES, "720p": 0.9}),
                   supported_parameters=dict(ROW["supported_parameters"], max_prompt_characters=10))
        for saved in (MODEL, LEGACY):
            data = graph(model=saved, prompt="p" * 12)
            self.assertAlmostEqual(quote(data, True, {"video": [old]})["usd"], 4.5)
            for rows in ([ROW, old], [old, ROW]):
                catalog = {"video": rows}
                self.assertEqual(self.submit(data, catalog)["prompt"], "p" * 12)
                price = quote(data, True, catalog)
                self.assertEqual(price["basis"], "catalog")
                self.assertAlmostEqual(price["usd"], 0.35)
            duplicate = quote(data, catalog={"video": [ROW, dict(old, id=MODEL)]})
            self.assertEqual(duplicate["basis"], "guess")
            self.assertAlmostEqual(duplicate["usd"], 4.5)

    def test_model_wires_and_overrides_preserve_options_for_the_same_model(self):
        for saved, wired in ((MODEL, LEGACY), (LEGACY, MODEL)):
            data = graph(model=saved, opts={"referenceImages": ["https://files.example/one"]})
            data["nodes"].append({"id": "choice", "type": "text", "fields": {"text": wired}})
            data["links"].append({"from": {"node": "choice", "port": "text"}, "to": {"node": "job", "port": "model"}})
            body = self.submit(data)
            self.assertEqual(body["model"], MODEL)
            self.assertEqual(body["reference_images"], ["https://files.example/one"])
            self.assertAlmostEqual(quote(data)["usd"], 0.365)
            self.assertEqual(self.submit(graph(model="other"), settings={"job.model": wired})["model"], MODEL)

    def test_stale_model_options_cannot_switch_back_to_magixx(self):
        selected = "pixverse-v7"
        catalog = {"video": [ROW, {"id": selected, "pricing": {"per_video": 0.40}}]}
        saved = graph(model=LEGACY, opts={"model": LEGACY, "seed": 17})
        body = self.submit(saved, catalog, settings={"job.model": selected})
        self.assertEqual(body, {"model": selected, "prompt": "p", "seed": 17})
        self.assertEqual(saved["nodes"][0]["fields"]["modelOpts"]["model"], LEGACY)
        for stale in (LEGACY, MODEL, "  magixx\n"):
            data = graph(model=LEGACY)
            for port, value in (("model", selected), ("modelOpts", json.dumps({"model": stale, "seed": 17}))):
                data["nodes"].append({"id": port, "type": "text", "fields": {"text": value}})
                data["links"].append({"from": {"node": port, "port": "text"}, "to": {"node": "job", "port": port}})
            self.assertEqual(self.submit(data, catalog), body)
            item = quote(data, catalog=catalog)
            self.assertEqual((item["model"], item["usd"], item["basis"]), (selected, 0.40, "guess"))
            self.assertFalse(any("modelOpts names" in reason for reason in item["guesses"]))
            self.assertIsNone(quote(data, True, catalog)["usd"])

    def test_only_the_magixx_model_copy_is_ignored_on_other_video_jobs(self):
        selected = "v/steady"
        catalog = {"video": [{"id": selected, "pricing": {"per_video": 0.6}, "capabilities": {"image_to_video": True}}]}
        for kind, wires in (("tvideo", {}), ("ivideo", {"image": None}), ("vedit", {"video": 6}),
                            ("lipsync", {"image": None, "audio": 4})):
            data = graph(kind, wires, model=selected, opts={"model": LEGACY})
            self.assertEqual(self.submit(data, catalog)["model"], selected)
            self.assertEqual(self.calls, ["video"])
            item = quote(data, catalog=catalog)
            self.assertEqual((item["model"], item["usd"], item["basis"]), (selected, 0.6, "catalog"))
            self.assertIsNone(quote(data, True, catalog)["usd"])
        data = graph(model=selected, opts={"model": MODEL, "num_videos": 2})
        self.assertEqual(self.submit(data, catalog)["num_videos"], 2)
        self.assertEqual(quote(data, catalog=catalog)["basis"], "guess")
        for other in ("other/magixx", "MAGIXX", "magixx-v2", [LEGACY]):
            data = graph(model=selected, opts={"model": other})
            self.assertEqual(self.submit(data, catalog)["model"], other)
            self.assertEqual(quote(data, catalog=catalog)["basis"], "guess")

    def test_an_ignored_model_cannot_change_the_length_a_later_edit_uses(self):
        steady = {"id": "v/steady", "pricing": {"per_video": 0.6},
                  "supported_parameters": {"parameters": {"duration": PARAMS["duration"]}}}
        catalog = {"video": [ROW, steady]}

        def edit_price(source, opts, wired=False):
            data = graph(model=source, duration="7", opts=opts)
            if wired:
                data["nodes"].append({"id": "opts", "type": "text", "fields": {"text": json.dumps(opts)}})
                data["links"].append({"from": {"node": "opts", "port": "text"},
                                      "to": {"node": "job", "port": "modelOpts"}})
            data["nodes"].append({"id": "edit", "type": "vedit", "fields": {"model": MODEL, "prompt": "p"}})
            data["links"].append({"from": {"node": "job", "port": "video"}, "to": {"node": "edit", "port": "video"}})
            items = estimate_graph_cost(data, catalog, strict=True).items
            return next(item["usd"] for item in items if item["node_id"] == "edit")

        self.assertAlmostEqual(edit_price("v/steady", {"model": LEGACY}), 7 * 0.14)
        self.assertAlmostEqual(edit_price(LEGACY, {"model": "v/steady"}), 7 * 0.14)
        self.assertIsNone(edit_price("v/steady", {"model": "other/magixx"}))
        self.assertIsNone(edit_price("v/steady", {"model": MODEL, "seconds": 3}))
        self.assertIsNone(edit_price("v/steady", {"model": MODEL}, wired=True))

    def test_alias_is_exact_and_only_for_video(self):
        for name in ("other/magixx", "wavespeed-ai/magixx-v2", "MAGIXX"):
            self.assertEqual(current_model("tvideo", name), name)
            self.assertIsNone(catalog_item(CATALOG, "video", name))
        self.assertEqual(current_model("llm", LEGACY), LEGACY)
        self.assertIsNone(catalog_item({"chat": [ROW]}, "chat", LEGACY))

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
        self.assertEqual(prompt_cap(node, CATALOG, {"video:" + LEGACY: 32}), 32)
        learned = {}
        self.assertTrue(learn_prompt_cap(learned, graph(model=LEGACY)["nodes"][0], "at most 32 characters"))
        self.assertEqual(learned, {"video:" + MODEL: 32})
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
