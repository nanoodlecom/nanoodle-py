"""Catalog billing for a portrait driven by a sound, with no provider calls."""

import unittest

from nanoodle import NanoodleError, Workflow, estimate_graph_cost
from nanoodle.media import make_data_url
from tests._util import tripwire_http
from tests.test_video_input_prices import catalog
from tests.test_video_jobs import wav


def menu(*values):
    return {"type": "select", "default": values[0], "options": [{"value": v} for v in values]}


def avatar(row, seconds, *, strict=False, audio=None, source="aupload", options_json=None, **fields):
    sound = {"duration": seconds, "audio": audio}
    if source in ("text", "choice"):
        sound = {"text" if source == "text" else "options": audio}
    nodes = [{"id": "job", "type": "lipsync", "fields": {"model": row["id"], **fields}},
             {"id": "audio", "type": source, "fields": sound},
             {"id": "image", "type": "upload", "fields": {}}]
    links = [{"from": {"node": port, "port": port}, "to": {"node": "job", "port": port}}
             for port in ("audio", "image")]
    if source in ("text", "choice"):
        links[0]["from"]["port"] = "text"
    if options_json is not None:
        nodes.append({"id": "options", "type": "text", "fields": {"text": options_json}})
        links.append({"from": {"node": "options", "port": "text"}, "to": {"node": "job", "port": "modelOpts"}})
    return estimate_graph_cost({"nodes": nodes, "links": links}, {"video": [row]}, strict=strict).items[0]


class AvatarPricesTest(unittest.TestCase):
    def priced(self, item, usd, basis="catalog"):
        self.assertEqual(item["basis"], basis, item)
        self.assertAlmostEqual(item["usd"], usd, 9)

    def test_ltx_audio_uses_the_1080p_rate_even_with_a_different_length_and_resolution(self):
        for tier, rate in (("fast", .14), ("pro", .17)):
            rates = {"720p": .10, "1080p": rate}
            row = {"id": "lightricks/ltx-2.5/" + tier,
                   "supported_parameters": {"parameters": {"resolution": menu("1080p", "720p"),
                                                            "duration": menu("6", "8", "10")}},
                   "pricing": {"currency": "USD", "per_second_by_resolution": rates, "default_duration": 6}}
            self.priced(avatar(row, 3, duration="10", resolution="720p"), 3 * rate)
            self.priced(avatar(row, 10.5), 11 * rate, "guess")
            self.assertIsNone(avatar(row, 10.5, strict=True)["usd"])
            self.assertIsNone(avatar(row, None)["usd"])
            del rates["1080p"]
            self.assertIsNone(avatar(row, 3)["usd"])

    def test_magihuman_uses_the_submitted_output_length_for_long_and_short_voices(self):
        row = {"id": "davinci-magihuman",
               "supported_parameters": {"parameters": {"resolution": menu("720p", "1080p"),
                                                        "duration": menu("5", "10")}},
               "pricing": {"per_second_by_resolution": {"720p": .04, "1080p": .06},
                           "billing": "Selected output duration multiplied by the resolution rate."}}
        for voice in (None, 2, 8, 12):
            self.priced(avatar(row, voice, duration="3"), .20)
            self.priced(avatar(row, voice, duration="10", resolution="1080p"), .60)

    def test_vibemv_measures_before_rounding_and_rejects_drift_in_reviewed_rates(self):
        resolution = menu("720p", "1080p")
        params = {"resolution": resolution, "audio_url": {"required": True}}
        pricing = {"minimum": .60, "currency": "USD"}
        row = {"id": "pixverse/music-video/vibemv", "pricing": pricing,
               "supported_parameters": {"parameters": params}}
        for voice in (None, 9.99, 360.01):
            self.assertIsNone(avatar(row, voice)["usd"])
        self.priced(avatar(row, 10), .60)
        self.priced(avatar(row, 360, resolution="1080p"), 32.40)
        for source in ("aupload", "text", "choice"):
            self.priced(avatar(row, 3, source=source, audio=make_data_url(wav(10.25), "audio/wav")), .66)
        enriched = dict(pricing, per_second_by_resolution={"720p": .06, "1080p": .09},
                        default_duration=10, default_resolution="720p")
        self.priced(avatar(dict(row, pricing=enriched), 10.5), .66)
        for changed in ({"minimum": .75}, {"currency": "EUR"}, {"image_input_fee": .10}):
            self.assertIsNone(avatar(dict(row, pricing={**pricing, **changed}), 12)["usd"])
        resolution["options"][0]["label"] = "720p ($0.07/second)"
        self.assertIsNone(avatar(row, 12)["usd"])

    def test_heygen_checks_input_length_but_bills_the_generated_video(self):
        for suffix, rate in (("", .10), ("/turbo", .05)):
            pricing = {"unit": "generated_video_second", "maximum_input_audio_seconds": 8,
                       "minimum_billable_duration": 1, "per_second_by_resolution": {"1080p": rate}}
            row = {"id": "heygen/avatar-6" + suffix, "pricing": pricing,
                   "supported_parameters": {"parameters": {"resolution": menu("1080p", "2k")}}}
            self.priced(avatar(row, 8), 8 * rate, "guess")
            self.priced(avatar(row, .9), rate, "guess")
            self.assertIsNone(avatar(row, 8, strict=True)["usd"])
            self.assertIsNone(avatar(row, None)["usd"])
            self.assertIsNone(avatar(row, 8.01)["usd"])
            self.assertIsNone(avatar(row, 1, audio=make_data_url(wav(8.01), "audio/wav"))["usd"])
            pricing["maximum_input_audio_seconds"] = 10
            self.priced(avatar(row, 10), 10 * rate, "guess")

    def test_pruna_portrait_uses_raw_audio_limits_and_drops_text_only_quality(self):
        row = catalog("pruna-ai/p-video-2-pro/text-to-video")
        self.priced(avatar(row, 1), .035)
        self.priced(avatar(row, 180, modelOpts={"mode": "quality"}), 6.30)
        self.priced(avatar(row, 1.1), .07, "guess")
        for seconds in (None, .99, 180.01):
            self.assertIsNone(avatar(row, seconds)["usd"])
        self.assertIsNone(avatar(row, 5, modelOpts={"generation_mode": "lipsync"})["usd"])

    def test_a_clip_only_mode_cannot_be_priced_as_a_portrait(self):
        modes = ("edit", "extend", "motion-control", "video-edit", "video-extend")
        row = {"id": "portrait", "pricing": {"per_second": .1},
               "supported_parameters": {"parameters": {"mode": menu("auto", "talking-avatar", *modes)}}}
        self.priced(avatar(row, 5), .5)
        for mode in modes:
            self.assertIsNone(avatar(row, 5, modelOpts={"mode": mode})["usd"])
        changed = avatar(row, 5, modelOpts={"mode": "edit"}, options_json='{"mode":"talking-avatar"}')
        self.priced(changed, .5, "guess")
        incompatible = avatar(row, 5, modelOpts={"mode": "talking-avatar"}, options_json='{"mode":"extend"}')
        self.assertIsNone(incompatible["usd"])

    def test_known_waveforms_obey_published_upper_limits_before_unrelated_work(self):
        for model, limit, description in (
                ("heygen/avatar-6", 8, None), ("heygen/avatar-6/turbo", 8, None),
                ("pixverse/music-video/vibemv", 360, "MP3 or WAV, 10 seconds to 6 minutes."),
                ("pruna-ai/p-video-2-pro/text-to-video", 180, "Talking Avatar uses 1–180 seconds of speech.")):
            row = {"id": model, "capabilities": {"audio_input": True, "image_to_video": True},
                   "pricing": {} if description else {"maximum_input_audio_seconds": limit},
                   "supported_parameters": {"parameters": {"audio": {"description": description}}}}
            track = make_data_url(wav(limit + 1, 1000), "audio/wav")
            for kind, key in (("text", "text"), ("choice", "options")):
                nodes = [{"id": "writer", "type": "llm", "fields": {"model": "chat", "prompt": "Describe rain"}},
                         {"id": "audio", "type": kind, "fields": {key: track}},
                         {"id": "image", "type": "text", "fields": {"text": "https://files.example/p.png"}},
                         {"id": "job", "type": "lipsync", "fields": {"model": model}}]
                links = [{"from": {"node": port, "port": "text"}, "to": {"node": "job", "port": port}}
                         for port in ("audio", "image")]
                with self.subTest(model=model, kind=kind), self.assertRaisesRegex(NanoodleError, f"takes up to {limit} s"):
                    Workflow.from_dict({"nodes": nodes, "links": links}, catalog={"video": [row]},
                                       api_key="test-key", http=tripwire_http).run()
