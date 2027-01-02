"""The priced voices must match the selected Avatar job, including wired options."""

import json
import unittest

from nanoodle import NanoodleError, Workflow
from nanoodle.media import make_data_url
from nanoodle.transport import HttpResponse
from tests.test_avatar_prices import menu
from tests.test_magixx import graph, quote
from tests.test_video_jobs import wav, wire

MULTI = "longcat-avatar-1.5/multi"
LONGCAT = "longcat-avatar-1.6"
INFINITE = "infinitetalk"
PAIRS = {MULTI: {}, LONGCAT: {"generation_mode": "multi"}, INFINITE: {"people": "two"}}
SAVED = {"left_audio": "https://media.example/left.wav", "right_audio": "https://media.example/right.wav"}


def catalog(model, **extra):
    params = {"left_audio": {}, "right_audio": {}, "resolution": menu("480p", "720p"),
              "order": menu("meanwhile", "left_right", "right_left")}
    price = {"currency": "USD", "minimum_billable_duration": 3, "maximum_billable_duration": 64,
             "per_second_by_resolution": {"480p": .04, "720p": .08}}
    if model == LONGCAT:
        params["generation_mode"] = menu("single", "multi")
        for key in SAVED:
            params[key] = {"showWhen": PAIRS[LONGCAT]}
        price["unit"] = "USD/input_audio_second"
    if model == INFINITE:
        params["people"] = menu("single", "two")
        price = {"currency": "USD", "minimum": .09}
    return {"video": [{"id": model, "supported_parameters": {"parameters": params}, "pricing": price,
                       "capabilities": {"image_to_video": True, "audio_input": True}, **extra}]}


def job(model, ports, options, wires=None):
    sounds = {port: seconds for port, seconds in (("audio", 6), ("audio2", 8)) if port in ports}
    data = graph("lipsync", {"image": None, **sounds}, options, model=model, resolution="720p")
    data["nodes"].insert(0, {"id": "writer", "type": "llm", "fields": {"model": "chat", "prompt": "Write"}})
    for port, text in (wires or {}).items():
        if text is not None:
            data["nodes"].append({"id": port, "type": "text", "fields": {"text": text}})
        data["links"].append(wire("writer" if text is None else port, "text", "job", port))
    return data


class AvatarVoicesTest(unittest.TestCase):
    def execute(self, data, rows):
        self.calls, jobs = [], []

        def http(method, url, body=None, **kwargs):
            self.calls.append(url)
            if url.endswith("/chat/completions"):
                reply = {"choices": [{"message": {"content": json.dumps(SAVED)}}]}
            elif url.endswith("/generate-video"):
                jobs.append(json.loads(body))
                reply = {"runId": "r"}
            else:
                self.assertTrue(url.endswith("/video/status?requestId=r"))
                reply = {"status": "COMPLETED", "output": {"url": "https://media.example/done.mp4"}}
            return HttpResponse(200, {"content-type": "application/json"}, json.dumps(reply).encode())

        Workflow.from_dict(data, api_key="test-key", base_url="https://api.example", http=http, catalog=rows,
                           poll_intervals={"video": .001}).run()
        self.assertEqual(len(jobs), 1)
        return jobs[0]

    def refused(self, data, rows, code):
        with self.assertRaises(NanoodleError) as caught:
            self.execute(data, rows)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.calls, [])
        for strict in (False, True):
            self.assertIsNone(quote(data, strict, rows)["usd"])

    def test_missing_voice_and_saved_alternatives(self):
        for model, two in PAIRS.items():
            rows = catalog(model)
            for ports, saved in (([], {}), (["audio2"], SAVED), (["audio"], {}),
                                 (["audio"], {"right_audio": SAVED["right_audio"]})):
                with self.subTest(model=model, ports=ports, saved=saved):
                    self.refused(job(model, ports, {**two, **saved}), rows, "missing-input")
            for right in (False, True):
                ports = ["audio", "audio2"] if right else ["audio"]
                data = job(model, ports, {**two, **SAVED})
                body = self.execute(data, rows)
                expected = {"left_audio": "https://files.example/audio", "right_audio": "https://files.example/audio2"}
                self.assertEqual({k: body[k] for k in SAVED}, expected if right else SAVED)
                price = quote(data, catalog=rows)
                self.assertEqual(price["usd"], .09 if model == INFINITE else .64 if right else .48)
                self.assertEqual(price["basis"], "guess")
                self.assertIsNone(quote(data, True, rows)["usd"])
            data = job(model, ["audio", "audio2"], {**two, "order": "left_right"})
            self.assertEqual(quote(data, catalog=rows)["usd"], .09 if model == INFINITE else 1.12)

    def test_empty_optional_upload_and_blank_text_do_not_supply_a_voice(self):
        for port in ("audio", "audio2"):
            data = job(MULTI, ["audio", "audio2"], {})
            source = next(n for n in data["nodes"] if n["id"] == port)
            source["fields"] = {"optional": True}
            self.refused(data, catalog(MULTI), "missing-input")
            source.update(type="text", fields={"text": "  "})
            next(link for link in data["links"] if link["to"]["port"] == port)["from"]["port"] = "text"
            self.refused(data, catalog(MULTI), "missing-input")
        data = job(MULTI, ["audio", "audio2"], {})
        source = next(n for n in data["nodes"] if n["id"] == "audio2")
        source["fields"] = {"duration": 8}
        self.assertEqual(quote(data, catalog=catalog(MULTI))["usd"], .64)
        source["fields"]["audio"] = ""
        self.assertIsNone(quote(data, catalog=catalog(MULTI))["usd"])

    def test_individual_speaker_setting_wins_over_json_and_json_replaces_saved_settings(self):
        for model in (LONGCAT, INFINITE):
            rows, two = catalog(model), PAIRS[model]
            key = next(iter(two))
            single, both = {key: "single"}, ["audio", "audio2"]
            for old, chosen, ports, error in (
                    (single, two, both, None), (two, single, ["audio"], None),
                    (single, two, ["audio"], "missing-input"), (two, single, both, "unsupported-model-input"),
                    (two, single, [], "missing-input")):
                for wires in ({"modelOpts": json.dumps(chosen)},
                              {"modelOpts": json.dumps(old), "modelOpts." + key: chosen[key]}):
                    with self.subTest(model=model, wires=wires, ports=ports):
                        data = job(model, ports, old, wires)
                        if error:
                            self.refused(data, rows, error)
                        else:
                            self.assertEqual(self.execute(data, rows)[key], chosen[key])
                            price = quote(data, catalog=rows)
                            self.assertEqual(price["usd"], .09 if model == INFINITE else .64 if chosen == two else .48)

    def test_pending_choices_do_not_make_a_stale_quote_or_override_a_fixed_selector_wire(self):
        for model in (LONGCAT, INFINITE):
            rows, two = catalog(model), PAIRS[model]
            key = next(iter(two))
            single, both = {key: "single"}, ["audio", "audio2"]
            for port in ("modelOpts", "modelOpts." + key):
                self.assertIsNone(quote(job(model, both, two, {port: None}), catalog=rows)["usd"])
            wires = {"modelOpts": None, "modelOpts." + key: "single"}
            self.refused(job(model, both, two, wires), rows, "unsupported-model-input")
            wires["modelOpts." + key] = two[key]
            ready = job(model, both, single, wires)
            self.assertEqual(quote(ready, catalog=rows)["usd"], .09 if model == INFINITE else .64)
            # The writer may supply both URLs, but it replaces any saved ones.
            pending = job(model, ["audio"], {**single, **SAVED}, wires)
            self.assertIsNone(quote(pending, catalog=rows)["usd"])
            self.assertEqual(self.execute(pending, rows)["right_audio"], SAVED["right_audio"])

    def test_longcat_trims_to_billable_length_but_respects_explicit_input_limits(self):
        rows = catalog(LONGCAT, description="Clips are limited to 64 seconds; longer audio is trimmed.")
        voice = make_data_url(wav(65, 1000), "audio/wav")
        for ports, options in ((["audio"], {}), (["audio", "audio2"], PAIRS[LONGCAT])):
            data = job(LONGCAT, ports, options)
            for node in data["nodes"]:
                if node["id"] in ports:
                    node["fields"] = {"audio": voice}
            self.execute(data, rows)
            self.assertEqual(quote(data, catalog=rows)["usd"], 5.12)
        rows["video"][0]["supported_parameters"]["maximum_input_audio_seconds"] = 64
        with self.assertRaises(NanoodleError) as caught:
            self.execute(data, rows)
        self.assertEqual(caught.exception.code, "unsupported-model-input")
        self.assertEqual(self.calls, [])
