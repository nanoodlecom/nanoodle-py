"""Qwen Audio 4 ASR accepts uploaded PCM WAV parts with automatic language detection."""

import io
import os
import shutil
import subprocess
import unittest
import wave
from unittest.mock import patch

from nanoodle import NanoodleError, RunError, Workflow, estimate_graph_cost, wav
from nanoodle.media import make_data_url
from nanoodle.transport import HttpResponse


MODEL = "qwen-audio-4-asr"
LINK = "https://files.example/voice.wav"
PRICE = {"per_minute": 0.0018, "per_second": 0.00003, "billing_increment_seconds": 1,
         "reservation": "ceil(verified_input_audio_seconds)", "reconciled_on_completion": True, "currency": "USD"}


def catalog(pricing=PRICE, **limits):
    params = {"max_duration_seconds": 300, "min_duration_seconds": 1, "response_formats": ["json"],
              "max_request_body_mb": 4, "max_file_size_mb": 4, "supports_remote_url": False,
              "supported_formats": ["WAV"], "supported_languages": ["auto"], **limits}
    return {"audio": [{"id": MODEL, "pricing": pricing, "supported_parameters": params,
                       "capabilities": {"speech_to_text": True}}]}


def recording(seconds, rate=1000, width=1):
    # At one byte per millisecond even a five-minute file is below the usual size check.
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setparams((1, width, rate, 0, "NONE", ""))
        f.writeframes((b"\x80" if width == 1 else bytes(width)) * round(seconds * rate))
    return out.getvalue()


def graph(audio=None, wires=None, **fields):
    nodes = [{"id": "n", "type": "transcribe", "name": "Words", "fields": {"model": MODEL, **fields}}]
    links = []

    def connect(port, value, kind, out):
        nodes.append({"id": port, "type": kind, "fields": {out: value}})
        links.append({"from": {"node": port, "port": out}, "to": {"node": "n", "port": port}})
    if audio is not None:
        connect("audio", make_data_url(audio, "audio/wav") if isinstance(audio, bytes) else audio, "aupload", "audio")
    for name, value in (wires or {}).items():
        connect(name, value, "text", "text")
    return {"nodes": nodes, "links": links}


class QwenTest(unittest.TestCase):
    def start(self, data, rows=None, settings=None):
        self.sent, self.files, self.gets = [], [], []

        def http(method, url, headers=None, body=None, **options):
            if method == "GET":
                self.gets.append(url)
                self.assertEqual(url, LINK)
                self.assertFalse({"authorization", "x-api-key"} & {k.lower() for k in headers})
                return HttpResponse(200, {"content-type": "audio/wav"}, recording(1))
            self.sent.append(body)
            self.assertEqual(url, "https://api.example/api/v1/audio/transcriptions")
            self.assertLessEqual(len(body), 4 * 1024 * 1024)
            self.assertNotIn(b"file_url", body)
            self.assertIn(b'name="language"\r\n\r\nauto\r\n', body)
            self.assertIn(b'name="file"; filename="audio.wav"', body)
            sound = body.split(b"Content-Type: audio/wav\r\n\r\n")[1].rsplit(b"\r\n--", 1)[0]
            self.files.append(sound)
            self.assertEqual(sound[20:22], b"\x01\0")
            self.assertTrue(1 <= wav.seconds_of(sound) <= 300)
            return HttpResponse(200, {"content-type": "application/json", "x-cost": "0.002"}, b'{"text":"hi"}')
        return Workflow.from_dict(data, api_key="test-key", base_url="https://api.example",
                                  http=http, catalog=rows).run(settings=settings)

    def refused(self, code, data, rows=None, settings=None):
        with self.assertRaises(NanoodleError) as caught:
            self.start(data, rows, settings)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.sent, [])
        return caught.exception

    def test_language_and_output_after_overrides_and_wires(self):
        sound = recording(1)
        for rows in (None, catalog()):
            for fields in ({"language": "en"}, {"wires": {"language": "fr"}},
                           {"model": "whisper-1", "language": "en", "wires": {"model": MODEL}},
                           {"output": "times"}, {"output": "srt"}, {"output": "speakers"}):
                self.refused("invalid-setting", graph(sound, **fields), rows)
            self.refused("invalid-setting", graph(sound), rows, {"n.language": "en"})
            for fields in ({"language": " AUTO "}, {"language": "en", "wires": {"language": "Auto"}}):
                result = self.start(graph(sound, **fields), rows)
                self.assertEqual(result["Words"], "hi")
                self.assertEqual(self.files, [sound])

    def test_known_output_wire_is_checked_before_an_unrelated_paid_step(self):
        for rows in (None, catalog()):
            data = graph(recording(1), wires={"output": "times"})
            data["nodes"].insert(0, {"id": "prior", "type": "llm", "fields": {"model": "c1", "prompt": "hi"}})
            error = self.refused("invalid-setting", data, rows)
            self.assertEqual(error.node_id, "n")
            self.assertNotIsInstance(error, RunError)
            result = self.start(graph(recording(1), output="times", wires={"output": "text"}), rows)
            self.assertEqual(result["Words"], "hi")

    def test_public_links_are_downloaded_once_then_uploaded_without_a_link(self):
        for data in (graph(url=LINK), graph(LINK)):
            self.start(data)
            self.assertEqual(self.gets, [LINK])
            self.assertEqual(self.files, [recording(1)])

    def test_link_forecasts_use_the_known_length_or_mark_a_guess(self):
        data = graph(LINK)
        unknown = estimate_graph_cost(data, catalog()).items[0]
        self.assertEqual(unknown["basis"], "guess")
        self.assertNotIn("requests_at_most", unknown)
        data["nodes"][1]["fields"]["duration"] = 301
        known = estimate_graph_cost(data, catalog()).items[0]
        self.assertEqual(known["requests"], 4)
        self.assertAlmostEqual(known["usd"], 4 * 76 * 0.00003)

    def test_the_duration_comes_from_the_file_even_below_400_kb(self):
        for rows in (None, catalog()):
            self.refused("unsupported-model-input", graph(recording(0.999)), rows)
            whole = recording(300)
            self.start(graph(whole), rows)
            self.assertEqual(self.files, [whole])
            result = self.start(graph(recording(301)), rows)
            self.assertEqual(len(self.files), 4)
            self.assertAlmostEqual(sum(map(wav.seconds_of, self.files)), 301)
            self.assertEqual(result["Words"], "hi hi hi hi")
            self.assertAlmostEqual(result.cost_usd, 4 * 0.002)

    def test_tighter_limits_are_applied_before_any_paid_request(self):
        limits = catalog(min_duration_seconds=3, max_duration_seconds=4)
        for seconds in (2, 5):
            self.refused("unsupported-model-input", graph(recording(seconds)), limits)
        self.start(graph(recording(8)), limits)
        self.assertEqual(list(map(wav.seconds_of, self.files)), [4, 4])
        for key in ("max_request_body_mb", "max_file_size_mb"):
            self.start(graph(recording(3, 16000, 2)), catalog(**{key: 0.05}))
            self.assertEqual(list(map(wav.seconds_of, self.files)), [1, 1, 1])
            self.assertTrue(all(len(body) <= 0.05 * 1024 * 1024 for body in self.sent))

    @patch.dict(os.environ, PATH="")
    def test_float_wav_converts_locally_and_unreadable_sound_is_refused_without_ffmpeg(self):
        samples = recording(1.5, 8000, 4)
        floating = samples[:20] + b"\x03\0" + samples[22:]
        self.start(graph(floating), catalog())
        self.assertEqual(wav.about(self.files[0]), (1.5, 16000, 1))
        mulaw = recording(1.5, 8000)
        mulaw = mulaw[:20] + b"\x07\0" + mulaw[22:]
        error = self.refused("missing-tool", graph(mulaw), catalog())
        self.assertNotIsInstance(error, RunError)  # caught in preflight

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_disguised_flac_is_converted_and_unreadable_sound_is_refused_before_upload(self):
        samples = recording(1.5, 8000, 4)
        flac = subprocess.check_output(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-f", "flac", "pipe:1"],
                                       input=samples)
        self.start(graph(flac), catalog())
        self.assertEqual(len(self.files), 1)
        self.assertEqual(wav.about(self.files[0]), (1.5, 16000, 1))
        self.refused("media-failed", graph(b"not a WAV"), catalog())

    def test_round_the_reservation_for_each_part_and_leave_actual_billing_alone(self):
        def quote(seconds, price=PRICE, strict=False):
            data = graph(recording(seconds))
            data["nodes"][1]["fields"]["duration"] = 9
            return estimate_graph_cost(data, catalog(price), strict=strict).items[0]

        self.assertAlmostEqual(quote(1.001, strict=True)["usd"], 2 * 0.00003)
        self.assertAlmostEqual(quote(1.001, {"per_second": 0.00003})["usd"], 1.001 * 0.00003)
        self.assertIsNone(quote(0.999)["usd"])
        item = quote(301)
        self.assertEqual(item["requests"], 4)
        self.assertAlmostEqual(item["usd"], 4 * 76 * 0.00003)
        self.assertEqual(item["basis"], "guess")
        self.assertIsNone(quote(301, strict=True)["usd"])
