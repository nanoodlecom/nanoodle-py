"""Transcribe node: multipart body (file field MUST be named "file"), auth
headers, response-key priority, size guard, https source download, and what the
shared cases cannot show of links and jobs (twin of nanoodle-js
tests/transcription-jobs.test.mjs)."""

import base64
import json
import re
import shutil
import unittest

from tests._util import FAST, MockedTest

from nanoodle import NanoodleError, RunError
from nanoodle.audio_nodes import asked_pause
from nanoodle.engine import Engine
from nanoodle.graph import Node
from nanoodle.transcript import transcript_text
from nanoodle.transport import HttpResponse


class TranscribeTest(MockedTest):
    def test_unreadable_segments_fall_back_to_the_plain_text(self):
        deep = json.loads("[" * 600 + "]" * 600)
        answer = {"text": "plain", "segments": [{"start": 0, "text": deep}]}
        self.assertEqual(transcript_text(answer, "times"), ("plain", "times"))
        with self.assertRaisesRegex(NanoodleError, "no transcription"):
            transcript_text({"text": deep}, "text")

    def test_multipart_payload_and_parse(self):
        self.mock.script("POST", "/api/v1/audio/transcriptions",
                         {"status": 200, "json": {"text": "hi there",
                                                  "metadata": {"cost": 0.002}}})
        wf = self.wf("transcribe.json", **FAST)
        result = wf.run()
        req = self.mock.requests_to("/api/v1/audio/transcriptions")[0]
        ctype = req.headers.get("content-type", "")
        self.assertTrue(ctype.startswith("multipart/form-data; boundary="))
        boundary = ctype.split("boundary=")[1]
        parts = req.body.split(b"--" + boundary.encode())
        joined = req.body.decode("latin-1")
        # the audio form field MUST be named "file"
        self.assertIn('name="file"; filename="audio.wav"', joined)
        self.assertRegex(joined, r'name="model"\r\n\r\nwhisper-1')
        self.assertRegex(joined, r'name="language"\r\n\r\nauto')
        self.assertGreaterEqual(len(parts), 4)
        # decoded wav bytes ride in the file part
        self.assertIn(base64.b64decode("UklGRgAAAABXQVZF"), req.body)
        self.assertEqual(req.headers.get("authorization"), "Bearer test-key")
        self.assertEqual(req.headers.get("x-api-key"), "test-key")
        self.assertEqual(result["Transcribe"], "hi there")
        self.assertAlmostEqual(result.cost_usd, 0.002)   # metadata.cost path

    def test_the_type_of_a_file_adds_no_header_and_no_field_to_the_form(self):
        for stated, name, sent in (
                ('audio/x"', "audio.x%22", 'audio/x"'),
                ("audio/\ud83d", "audio.\ufffd", "application/octet-stream"),
                ("audio/../../a", "audio...", "audio/../../a"), ("audio/wav", "audio.wav", "audio/wav")):
            self.mock.script("POST", "/api/v1/audio/transcriptions", {"status": 200, "json": {"text": "hi"}})
            self.wf_dict({
                "nodes": [{"id": "u", "type": "aupload", "fields": {"audio": "data:%s;base64,AAAA" % stated}},
                          {"id": "n", "type": "transcribe", "fields": {"model": "whisper-1"}}],
                "links": [{"id": "w", "from": {"node": "u", "port": "audio"}, "to": {"node": "n", "port": "audio"}}]}).run()
            body = self.mock.requests_to("/api/v1/audio/transcriptions")[-1].body.decode("utf-8")
            with self.subTest(stated):
                self.assertIn('name="file"; filename="%s"\r\nContent-Type: %s\r\n\r\n' % (name, sent), body)

    def test_transcription_key_priority(self):
        self.mock.script("POST", "/api/v1/audio/transcriptions",
                         {"status": 200, "json": {"transcription": "primary", "text": "secondary"}})
        wf = self.wf("transcribe.json", **FAST)
        self.assertEqual(wf.run()["Transcribe"], "primary")

    def test_nested_data_fallbacks(self):
        for j, expected in (({"data": {"transcription": "deep"}}, "deep"),
                            ({"data": {"text": "deeper"}}, "deeper")):
            self.mock.reset()
            self.mock.script("POST", "/api/v1/audio/transcriptions", {"status": 200, "json": j})
            wf = self.wf("transcribe.json", **FAST)
            self.assertEqual(wf.run()["Transcribe"], expected)

    def test_no_transcription_in_response_errors(self):
        self.mock.script("POST", "/api/v1/audio/transcriptions", {"status": 200, "json": {}})
        wf = self.wf("transcribe.json", **FAST)
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("no transcription in response", str(ctx.exception))

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_a_large_clip_that_nobody_can_cut_into_parts_is_not_sent(self):
        from nanoodle.media import TRANSCRIBE_MAX_BYTES, make_data_url
        big = make_data_url(b"\x00" * (TRANSCRIBE_MAX_BYTES + 1), "audio/wav")
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "aupload", "fields": {"audio": big}},
            {"id": "n2", "type": "transcribe", "fields": {"model": "whisper-1"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "audio"},
                      "to": {"node": "n2", "port": "audio"}}]}, **FAST)
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("Couldn’t read this sound", str(ctx.exception))
        self.assertEqual(self.mock.requests_to("/api/v1/audio/transcriptions"), [])

    def test_https_source_downloaded_then_uploaded(self):
        clip = b"ID3\x03\x00remoteclip"
        self.mock.script("GET", "/media/clip.mp3",
                         {"status": 200, "body": clip,
                          "headers": {"Content-Type": "audio/mpeg"}})
        self.mock.script("POST", "/api/v1/audio/transcriptions",
                         {"status": 200, "json": {"text": "remote words"}})
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "aupload",
             "fields": {"audio": self.mock.base_url + "/media/clip.mp3"}},
            {"id": "n2", "type": "transcribe", "fields": {"model": "whisper-1"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "audio"},
                      "to": {"node": "n2", "port": "audio"}}]}, **FAST)
        result = wf.run()
        self.assertEqual(result["Transcribe"], "remote words")
        # the media GET must NOT carry auth headers (provider CDNs, not NanoGPT)
        get = self.mock.requests_to("/media/clip.mp3")[0]
        self.assertNotIn("authorization", get.headers)
        self.assertIn(clip, self.mock.requests_to("/api/v1/audio/transcriptions")[0].body)

    def test_missing_model_error(self):
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "aupload", "fields": {"audio": "data:audio/wav;base64,UklG"}},
            {"id": "n2", "type": "transcribe", "fields": {}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "audio"},
                      "to": {"node": "n2", "port": "audio"}}]}, **FAST)
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("pick a model first", str(ctx.exception))


LINK = "https://files.example/talk.webm"
SUBMIT, STATUS = "/api/v1/audio/transcriptions", "/api/transcribe/status"
REFUSAL = {"error": "cannot open the link"}
CATALOG = {"audio": [{"id": "m", "supported_parameters": {
    "response_formats": ["json", "verbose_json"], "timestamp_granularities": ["word", "segment"]}}]}


def reply(body, status=200, **headers):
    return HttpResponse(status, {"content-type": "application/json", **headers}, json.dumps(body).encode())


class LinkTest(unittest.TestCase):
    """An https link goes out as a link. A refused one is uploaded once, if nothing can be paid for twice."""

    def run_step(self, answers, timeout=1, **fields):
        """The text, or the error. ``answers`` by path: the last one is given again."""
        self.calls, self.costs = [], []

        def http(method, url, headers=None, body=None, timeout=None):
            path = url.replace("https://api.example", "")
            self.calls.append((path, {k.lower(): v for k, v in headers.items()}, body))
            return answers[path].pop(0) if len(answers[path]) > 1 else answers[path][0]
        engine = Engine("test-key", "https://api.example", http, poll_intervals={"transcribe": 0.001},
                        timeouts={"transcribe": timeout})
        engine.catalog = CATALOG
        node = Node("n", "transcribe", {"model": "m", "url": LINK, **fields})
        try:
            return engine.run_node(node, {}, lambda usd, balance: self.costs.append(usd))["text"]
        except NanoodleError as error:
            return error

    def bodies(self, path=SUBMIT):
        return [body for asked, _headers, body in self.calls if asked == path]

    def test_an_empty_output_is_the_text(self):
        for output in (None, " ", []):
            self.assertEqual(self.run_step({SUBMIT: [reply({"text": "hello"})]}, output=output), "hello", output)

    def test_a_refused_link_is_uploaded_once_without_the_key_at_the_files_host(self):
        sound = HttpResponse(200, {"content-type": "audio/webm;codecs=opus"}, b"\1\2\3")
        said = {"text": "hello", "words": [{"start": 0, "end": 1, "text": "hello", "speaker": "a"}]}
        self.run_step({SUBMIT: [reply(REFUSAL, 400), reply(said)], LINK: [sound]}, output="speakers", language="en")
        as_link, as_file = self.bodies()
        params = json.loads(as_link)
        self.assertEqual(params.pop("file_url"), LINK)
        self.assertIn(b'name="file"; filename="audio.webm"\r\nContent-Type: audio/webm\r\n\r\n\1\2\3\r\n', as_file)
        sent = re.findall(r'name="([^"]+)"\r\n\r\n(.*?)\r\n', as_file.decode("latin-1"))
        listed = [(name + "[]" if isinstance(value, list) else name, str(item).lower() if item is True else item)
                  for name, value in params.items() for item in (value if isinstance(value, list) else [value])]
        self.assertEqual(sent, listed)
        self.assertLessEqual({("diarize", "true"), ("timestamp_granularities[]", "word"),
                              ("timestamp_granularities[]", "segment")}, set(sent))
        [headers] = [headers for path, headers, _body in self.calls if path == LINK]
        self.assertFalse(headers.keys() & {"authorization", "x-api-key"})

    def test_what_is_no_sound_behind_a_refused_link_is_not_uploaded(self):
        for what, answer in (("missing", HttpResponse(404, {}, b"gone")),
                             ("a web page", HttpResponse(200, {"content-type": "text/html; charset=utf-8"}, b"<html>")),
                             ("a message", reply({"error": "sign in"}))):
            with self.subTest(what=what):
                error = self.run_step({SUBMIT: [reply(REFUSAL, 400)], LINK: [answer]})
                self.assertEqual((error.code, error.status, len(self.bodies())), ("http", 400, 1))
                self.assertIn("cannot open the link", str(error))

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_a_large_file_without_a_sound_behind_a_refused_link_is_not_uploaded(self):
        large = HttpResponse(200, {"content-type": "audio/mpeg"}, bytes(4 << 20))
        error = self.run_step({SUBMIT: [reply(REFUSAL, 400)], LINK: [large]})
        self.assertEqual((error.code, len(self.bodies())), ("media-failed", 1))
        self.assertIn("read this sound", str(error))

    def test_an_answer_that_may_have_been_paid_for_is_final(self):
        for what, answer in (("a 500", reply({"error": "broken"}, 500)), ("a 413", reply({"error": "too large"}, 413)),
                             ("a job", reply({"error": "late", "run_id": "r1"}, 400)),
                             ("a price", reply({"error": "nothing heard", "cost": 0.01}, 400))):
            with self.subTest(what=what):
                self.assertIsInstance(self.run_step({SUBMIT: [answer]}), NanoodleError)
                self.assertEqual(len(self.calls), 1)

    def test_a_price_is_counted_once_whether_it_comes_at_the_start_or_the_end(self):
        done = {"status": "completed", "transcription": "hello"}
        for first, last, sent in (
                (reply({"status": "pending", "run_id": "r1"}, 202), {**done, "metadata": {"cost": 0.0043}}, {}),
                (reply({"runId": "r1", "cost": 0.0043}), {**done, "cost": 0.0043}, {"cost": 0.0043}),
                (reply({"runId": "r1"}, **{"x-cost": "0.0043"}), {**done, "cost": 0.0043}, {})):
            with self.subTest(sent=sent):
                text = self.run_step({SUBMIT: [first], STATUS: [reply({"status": "processing"}), reply(last)]})
                self.assertEqual(text, "hello")
                self.assertEqual([usd for usd in self.costs if usd is not None], [0.0043])
                self.assertEqual([json.loads(body) for body in self.bodies(STATUS)], [{"runId": "r1", **sent}] * 2)
                self.assertEqual(len(self.bodies()), 1)

    def test_a_job_that_fails_or_takes_too_long_is_named(self):
        start = reply({"run_id": "r1"})
        error = self.run_step({SUBMIT: [start], STATUS: [reply({"status": "processing"})]}, timeout=0.05)
        self.assertEqual(error.code, "timeout")
        self.assertIn("NanoGPT job r1", str(error))
        error = self.run_step({SUBMIT: [start], STATUS: [reply({"data": {"status": "FAILED", "error": "no speech"}})]})
        self.assertEqual(error.code, "job-failed")
        self.assertIn("no speech", str(error))

    def test_the_pause_between_checks_is_what_the_answer_asks_for_up_to_a_minute(self):
        for headers, seconds in (({}, 3), ({"retry-after": "1"}, 3), ({"retry-after": "12"}, 12), ({"x-poll-after": "12.5"}, 12.5),
                                 ({"retry-after": "20", "x-poll-after": "12"}, 20), ({"retry-after": "3600"}, 60),
                                 ({"retry-after": "Fri, 25 Dec 2026 10:00:00 GMT"}, 3)):
            self.assertEqual(asked_pause(HttpResponse(200, headers, b""), 3), seconds, headers)


if __name__ == "__main__":
    unittest.main()
