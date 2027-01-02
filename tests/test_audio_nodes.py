"""Audio family (music / tts / remix): payload params, extraJson merge and
song-count purge, and all three response branches (JSON url / runId poll /
binary body with header cost)."""

import json
import shutil
import unittest
from unittest import mock

from tests._util import FAST, MockedTest
from tests.harness import binary_response

from nanoodle import MediaRef, NanoodleError, RunError
from nanoodle.graph import Node
from nanoodle.linked_sound import split_song
from nanoodle.model_settings import audio_settings
from nanoodle.setting_kit import setting_kit


class SpeechOptionsTest(MockedTest):
    MODEL = "qwen-audio-4-tts"
    PARAMETERS = {"response_format": {"values": ["wav", "mp3"], "default": "wav"},
                  "speed": {"min": 0.5, "max": 2, "default": 1},
                  "instructions": {"type": "string", "max_length": 100, "alias": "instruction"}}

    def speech(self, fields, *, model=MODEL, params=None, wired=None, discover=False, pricing=None):
        nodes = [{"id": "s", "type": "tts", "fields": {"model": model, "prompt": "hi", **fields}}]
        links = []
        for key, text in (wired or {}).items():
            nodes.insert(0, {"id": key, "type": "text", "fields": {"text": text}})
            links.append({"from": {"node": key, "port": "text"}, "to": {"node": "s", "port": key}})
        catalog = {"audio": [{"id": model, "supported_parameters": self.PARAMETERS if params is None else params,
                              "pricing": pricing or {"per_thousand_chars": 0.02}}]}
        return self.wf_dict({"nodes": nodes, "links": links}, catalog=None if discover else catalog, **FAST)

    def submit(self, wf, **kwargs):
        path = "/api/v1/audio/speech"
        self.mock.script("POST", path, binary_response(b"ID3-audio"))
        before = len(self.mock.requests_to(path))
        result = wf.run(**kwargs)
        request, = self.mock.requests_to(path)[before:]
        return request.json, [n["code"] for n in result.notices]

    def test_response_format_and_speed_follow_the_catalog(self):
        with self.assertWarnsRegex(RuntimeWarning, 'speed "0.32"'):
            body, notices = self.submit(self.speech({"response_format": "mp3", "speed": 0.32}))
        self.assertEqual(body, {"model": self.MODEL, "input": "hi", "speed": 0.5, "response_format": "mp3"})
        self.assertEqual(notices, ["setting-dropped"])
        with self.assertWarnsRegex(RuntimeWarning, 'response_format "flac"'):
            body, notices = self.submit(self.speech({"response_format": "flac"}))
        self.assertNotIn("response_format", body)
        self.assertEqual(notices, ["setting-dropped"])
        body, notices = self.submit(self.speech({"response_format": "wav", "speed": "1"}))
        self.assertEqual((body, notices), ({"model": self.MODEL, "input": "hi"}, []))

    def test_format_priority_defaults_and_incomplete_rows(self):
        def chosen(params, speed=0.32, kind="tts"):
            step = Node("s", kind, {"model": "m", "speed": speed, "response_format": "mp3"})
            return audio_settings(step, {"supported_parameters": params})

        listed = {"response_format": {"values": ["mp3", "wav"]}}
        self.assertEqual(chosen(listed), ({"response_format": "mp3", "speed": 0.32}, []))
        self.assertEqual(chosen(listed, kind="music"), ({}, []))
        self.assertEqual(chosen({**listed, "speed": {"min": 0.2, "max": 3, "default": 1.25}}, speed=1.25),
                         ({"response_format": "mp3"}, []))
        listed["output_format"] = {"values": ["mp3", "wav"], "default": "wav"}
        self.assertEqual(chosen(listed, 1), ({"output_format": "mp3"}, []))
        listed["upload_audio_format"] = {"options": ["wav", "mp3"]}
        self.assertEqual(chosen(listed, 1), ({"upload_audio_format": "mp3"}, []))
        for bad in (None, False, 0, -1, "half", 2, 3, float("inf"), float("nan")):
            self.assertEqual(chosen({"speed": {"min": bad, "max": 2},
                                     "response_format": {"values": ["mp3", "  "]}}), ({"speed": 0.32}, []))

    def test_catalog_numbers_written_as_text_keep_the_same_limits(self):
        params = {"speed": {"min": "0.5", "max": "3", "default": "1.5"}, "instructions": {"max_length": "1"}}
        with self.assertRaisesRegex(NanoodleError, r"at most 1 character\."):
            self.speech({"instructions": "🚀a"}, params=params).run()
        body, _ = self.submit(self.speech({"speed": 1.5, "instructions": "🚀"}, params=params))
        self.assertNotIn("speed", body)
        body, _ = self.submit(self.speech({}, params=params, wired={"speed": "0.2"}))
        self.assertEqual(body["speed"], 0.5)

    def test_wired_sky_audio_duration_replaces_the_saved_value_and_keeps_a_conservative_quote(self):
        model = "mureka-ai/skyaudio"
        params = {"min_duration": 1, "max_duration": 300, "duration": {"min": 1, "max": 300, "default": 5}}
        for duration, quoted in ((2, 0.0125), (8, 0.02)):
            extra = {"input": "hello", "duration": duration}
            wf = self.speech({"extraJson": '{"duration": 44}'}, model=model, params=params,
                             pricing={"per_second": 0.0025, "minimum": 0.0025},
                             wired={"extraJson": json.dumps(extra)})
            item, = wf.estimate().items
            self.assertAlmostEqual(item["usd"], quoted)
            self.assertEqual(item["basis"], "guess")
            self.assertIsNone(wf.estimate(strict=True).items[0]["usd"])
            body, _ = self.submit(wf)
            self.assertEqual(body, {"model": model, **extra})

    def test_overrides_and_known_instructions_get_a_missing_list(self):
        path = "/api/v1/audio-models"
        self.mock.script("GET", path, {"status": 200, "json": {"data": [
            {"id": self.MODEL, "supported_parameters": self.PARAMETERS}]}})
        with self.assertWarnsRegex(RuntimeWarning, 'speed "3"'):
            body, _ = self.submit(self.speech({}, discover=True), settings={"s.speed": "3", "s.response_format": "mp3"})
        self.assertEqual((body["response_format"], body["speed"]), ("mp3", 2))
        with self.assertRaisesRegex(NanoodleError, "Voice instructions"):
            self.speech({}, wired={"instructions": "x" * 101}, discover=True).run()
        self.assertEqual(len(self.mock.requests_to(path)), 2)
        self.assertEqual(len(self.mock.requests_to("/api/v1/audio/speech")), 1)

    def test_wires_follow_the_same_format_list_and_speed_range(self):
        wf = self.speech({}, wired={"response_format": "mp3", "speed": "0.32"})
        node = wf.graph.node("s")
        controls = {s.port: s for s in setting_kit(node, wf.catalog).settings(node.fields)}
        self.assertEqual(controls["response_format"].options, [("wav", "wav"), ("mp3", "mp3")])
        self.assertEqual((controls["speed"].low, controls["speed"].high), (0.5, 2))
        body, notices = self.submit(wf)
        self.assertEqual((body.get("response_format"), body.get("speed"), notices), ("mp3", 0.5, []))
        with self.assertRaises(NanoodleError) as caught:
            self.speech({}, wired={"response_format": "flac"}).run()
        self.assertEqual(caught.exception.code, "invalid-setting")

    def test_instruction_limit_counts_code_points_before_any_submission(self):
        for params, wired in (({"instructions": "😀" * 101}, {}), ({}, {"instructions": "𠀀" * 101}),
                              ({"extraJson": json.dumps({"instructions": "x" * 100 + " "})}, {}),
                              ({}, {"extraJson": json.dumps({"instruction": "x" * 101})})):
            with self.subTest(wired=bool(wired)):
                with self.assertRaisesRegex(NanoodleError, "Voice instructions can be at most 100 characters") as caught:
                    self.speech(params, wired=wired).run()
                self.assertEqual(caught.exception.code, "invalid-setting")
        self.assertFalse(self.mock.requests)
        body, _ = self.submit(self.speech({"instructions": "x" * 101,
                                          "extraJson": json.dumps({"instructions": "😀" * 100})}))
        self.assertEqual(body["instructions"], "😀" * 100)
        body, _ = self.submit(self.speech({"instructions": "x" * 101}, wired={"instructions": "ok"}))
        self.assertEqual(body["instructions"], "ok")

    def test_discarded_input_cannot_replace_or_repeat_a_song_prompt(self):
        for model, key in (("minimax/music-3", "prompt"), ("yue2-3b/text-to-music", "style")):
            for value in ("longer", None):
                with self.subTest(model=model, value=value):
                    extra = {"input": value}
                    if key == "style":
                        extra["lyrics"] = "la"
                    wf = self.speech({"extraJson": json.dumps(extra)}, model=model, params={"max_chars": 3})
                    item, = wf.estimate().items
                    self.assertNotIn("requests", item)
                    self.assertAlmostEqual(item["usd"], 0.00004)
                    body, _ = self.submit(wf)
                    self.assertEqual(body, {"model": model, key: "hi", **({"lyrics": "la"} if key == "style" else {})})


class TtsTest(MockedTest):
    def test_binary_response_with_header_cost(self):
        mp3 = b"ID3\x03\x00fakemp3"
        self.mock.script("POST", "/api/v1/audio/speech",
                         binary_response(mp3, mime="audio/mpeg", cost=0.0011, balance=4.2))
        wf = self.wf("tts-binary.json", **FAST)
        result = wf.run()
        req = self.mock.requests_to("/api/v1/audio/speech")[0]
        self.assertEqual(req.json, {"model": "kokoro-v1", "input": "hello world",
                                    "voice": "af_bella"})   # speed 1 omitted
        audio = result["Speech"]
        self.assertIsInstance(audio, MediaRef)
        self.assertEqual(audio.mime, "audio/mpeg")
        self.assertEqual(audio.bytes(), mp3)
        self.assertAlmostEqual(result.cost_usd, 0.0011)
        self.assertTrue(result.cost_exact)
        self.assertEqual(result.remaining_balance, 4.2)

    def test_non_default_speed_and_instructions_sent(self):
        self.mock.script("POST", "/api/v1/audio/speech",
                         {"status": 200, "json": {"url": "https://cdn/a.mp3"}})
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "tts",
             "fields": {"model": "m", "prompt": "hi", "voice": "nova",
                        "speed": "1.25", "instructions": "whisper"}}]}, **FAST)
        wf.run()
        req = self.mock.requests_to("/api/v1/audio/speech")[0]
        self.assertEqual(req.json, {"model": "m", "input": "hi", "voice": "nova",
                                    "speed": 1.25, "instructions": "whisper"})

    def test_generic_content_type_pinned_from_requested_format(self):
        self.mock.script("POST", "/api/v1/audio/speech",
                         binary_response(b"RIFFxxxxWAVEdata", mime="application/octet-stream"))
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "tts",
             "fields": {"model": "m", "prompt": "hi",
                        "extraJson": "{\"response_format\": \"wav\"}"}}]}, **FAST)
        result = wf.run()
        req = self.mock.requests_to("/api/v1/audio/speech")[0]
        self.assertEqual(req.json["response_format"], "wav")
        self.assertEqual(result["Speech"].mime, "audio/wav")

    def test_json_url_variants(self):
        for j, url in (({"url": "https://cdn/1.mp3"}, "https://cdn/1.mp3"),
                       ({"audioUrl": "https://cdn/2.mp3"}, "https://cdn/2.mp3"),
                       ({"data": {"url": "https://cdn/3.mp3"}}, "https://cdn/3.mp3"),
                       ({"data": {"audioUrl": "https://cdn/4.mp3"}}, "https://cdn/4.mp3")):
            self.mock.reset()
            self.mock.script("POST", "/api/v1/audio/speech", {"status": 200, "json": j})
            wf = self.wf("tts-binary.json", **FAST)
            self.assertEqual(wf.run()["Speech"].url, url)

    def test_json_without_url_or_run_id_errors(self):
        self.mock.script("POST", "/api/v1/audio/speech", {"status": 200, "json": {"ok": True}})
        wf = self.wf("tts-binary.json", **FAST)
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("no audio url in response", str(ctx.exception))

    def test_invalid_extra_json_is_local_error(self):
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "tts",
             "fields": {"model": "m", "prompt": "x", "extraJson": "{nope"}}]}, **FAST)
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("invalid JSON in extraJson", str(ctx.exception))
        self.assertEqual(ctx.exception.code, "invalid-setting")
        self.assertEqual(self.mock.requests, [])


class SplitSongTest(unittest.TestCase):
    def test_the_parts_of_a_song_are_those_with_a_link(self):
        def split(first, files):
            with mock.patch("nanoodle.linked_sound.linked_seconds", return_value=9):
                return split_song(None, "https://cdn/s.mp3", lambda extra: (first, files))
        self.assertEqual(split("https://cdn/v.mp3", [None]), {"vocals": "https://cdn/v.mp3"})
        self.assertEqual(split(None, [{"stem": "bass", "url": "https://cdn/b.mp3"}]), {"bass": "https://cdn/b.mp3"})
        with self.assertRaises(NanoodleError) as ctx:
            split(None, [["x"], {"stem": "vocals"}, {"stem": "drums", "url": 5}])
        self.assertEqual(ctx.exception.code, "empty-result")


class MusicPollTest(MockedTest):
    def test_run_id_poll_branch_and_query_string(self):
        self.mock.script("POST", "/api/v1/audio/speech",
                         {"status": 200, "json": {"runId": "job-9", "cost": 0.05,
                                                  "paymentSource": "balance",
                                                  "isApiRequest": True}})
        self.mock.script("GET", "/api/tts/status", [
            {"status": 200, "json": {"status": "pending", "queuePosition": 2}},
            {"status": 200, "json": {"status": "completed", "audioUrl": "https://cdn/song.mp3"}},
        ])
        polls = []
        wf = self.wf("music-poll.json", **FAST)
        result = wf.run(on_progress=lambda e: polls.append(e) if e["type"] == "poll" else None)
        submit = self.mock.requests_to("/api/v1/audio/speech")[0]
        self.assertEqual(submit.json, {"model": "suno-v5", "input": "lofi beats",
                                       "instrumental": True, "duration": 30})
        poll = self.mock.requests_to("/api/tts/status")[0]
        params = dict(p.split("=", 1) for p in poll.query.split("&"))
        self.assertEqual(params, {"runId": "job-9", "model": "suno-v5", "cost": "0.05",
                                  "paymentSource": "balance", "isApiRequest": "true"})
        self.assertEqual(poll.headers.get("authorization"), "Bearer test-key")
        self.assertEqual(result["Music"].url, "https://cdn/song.mp3")
        self.assertAlmostEqual(result.cost_usd, 0.05)   # charged at submit
        self.assertGreaterEqual(len(polls), 1)

    def test_half_an_emoji_does_not_lose_a_job_that_is_paid(self):
        self.mock.script("POST", "/api/v1/audio/speech", {"status": 200, "json": {"runId": "job-9", "cost": 0.05}})
        self.mock.script("GET", "/api/tts/status", {"status": 200, "json": {"status": "completed", "audioUrl": "https://cdn/s.mp3"}})
        wf = self.wf_dict({"nodes": [{"id": "n", "type": "music", "fields": {"model": "m\ud83d", "prompt": "lofi"}}]}, **FAST)
        self.assertEqual(wf.run()["Music"].url, "https://cdn/s.mp3")
        self.assertEqual(self.mock.requests_to("/api/tts/status")[0].query, "runId=job-9&model=m%EF%BF%BD&cost=0.05")

    def test_poll_completed_url_variant(self):
        self.mock.script("POST", "/api/v1/audio/speech", {"status": 200, "json": {"id": "j2"}})
        self.mock.script("GET", "/api/tts/status",
                         {"status": 200, "json": {"status": "succeeded", "url": "https://cdn/u.mp3"}})
        wf = self.wf("music-poll.json", **FAST)
        self.assertEqual(wf.run()["Music"].url, "https://cdn/u.mp3")

    def test_poll_failure_statuses_raise(self):
        for status, err in (("error", "kaput"), ("failed", None),
                            ("content_policy_violation", "nope")):
            self.mock.reset()
            self.mock.script("POST", "/api/v1/audio/speech", {"status": 200, "json": {"id": "j"}})
            body = {"status": status}
            if err:
                body["error"] = err
            self.mock.script("GET", "/api/tts/status", {"status": 200, "json": body})
            wf = self.wf("music-poll.json", **FAST)
            with self.assertRaises(RunError) as ctx:
                wf.run()
            self.assertIn("audio failed: " + (err or status), str(ctx.exception))

    def test_poll_timeout(self):
        self.mock.script("POST", "/api/v1/audio/speech", {"status": 200, "json": {"runId": "j"}})
        self.mock.script("GET", "/api/tts/status", {"status": 200, "json": {"status": "pending"}})
        wf = self.wf("music-poll.json", poll_intervals={"audio": 0.01},
                     timeouts={"audio": 0.05})
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("audio timed out", str(ctx.exception))

    def test_poll_garbage_skipped_until_completed(self):
        self.mock.script("POST", "/api/v1/audio/speech", {"status": 200, "json": {"runId": "j"}})
        self.mock.script("GET", "/api/tts/status", [
            {"status": 200, "body": b"not json"},
            {"status": 200, "json": {"status": "completed", "audioUrl": "https://cdn/g.mp3"}},
        ])
        wf = self.wf("music-poll.json", **FAST)
        self.assertEqual(wf.run()["Music"].url, "https://cdn/g.mp3")

    def test_transient_poll_transport_failure_is_skipped(self):
        # regression: a network blip on a status GET must NOT abort the paid
        # in-flight job — SPEC-engine: poll failures silently continue
        from nanoodle import NanoodleError
        from nanoodle.transport import default_http
        state = {"fails": 0}

        def flaky(method, url, headers=None, body=None, timeout=None):
            if method == "GET" and "/api/tts/status" in url and state["fails"] == 0:
                state["fails"] += 1
                raise NanoodleError("connection reset")
            return default_http(method, url, headers=headers, body=body, timeout=timeout)

        self.mock.script("POST", "/api/v1/audio/speech", {"status": 200, "json": {"runId": "j"}})
        self.mock.script("GET", "/api/tts/status",
                         {"status": 200, "json": {"status": "completed",
                                                  "audioUrl": "https://cdn/s.mp3"}})
        wf = self.wf("music-poll.json", http=flaky, **FAST)
        self.assertEqual(wf.run()["Music"].url, "https://cdn/s.mp3")
        self.assertEqual(state["fails"], 1)

    def test_poll_completed_without_url_errors(self):
        self.mock.script("POST", "/api/v1/audio/speech", {"status": 200, "json": {"runId": "j"}})
        self.mock.script("GET", "/api/tts/status", {"status": 200, "json": {"status": "completed"}})
        wf = self.wf("music-poll.json", **FAST)
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertIn("completed but no audio url", str(ctx.exception))

    def test_extra_json_merges_and_song_count_purged(self):
        self.mock.script("POST", "/api/v1/audio/speech",
                         {"status": 200, "json": {"url": "https://cdn/x.mp3"}})
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "music",
             "fields": {"model": "m", "prompt": "p",
                        "extraJson": "{\"style\": \"jazz\", \"number_of_songs\": 4,"
                                     " \"numsongs\": 2}"}}]}, **FAST)
        wf.run()
        req = self.mock.requests_to("/api/v1/audio/speech")[0]
        self.assertEqual(req.json.get("style"), "jazz")
        self.assertNotIn("number_of_songs", req.json)   # one-track contract
        self.assertNotIn("numsongs", req.json)

    def test_music_params_omitted_when_empty(self):
        self.mock.script("POST", "/api/v1/audio/speech",
                         {"status": 200, "json": {"url": "https://cdn/x.mp3"}})
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "music",
             "fields": {"model": "m", "prompt": "p", "lyrics": "",
                        "negative_prompt": "", "instrumental": "false",
                        "seed": ""}}]}, **FAST)
        wf.run()
        req = self.mock.requests_to("/api/v1/audio/speech")[0]
        self.assertEqual(req.json, {"model": "m", "input": "p"})

    def test_music_lyrics_negative_prompt_seed_sent(self):
        self.mock.script("POST", "/api/v1/audio/speech",
                         {"status": 200, "json": {"url": "https://cdn/x.mp3"}})
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "music",
             "fields": {"model": "m", "prompt": "p", "lyrics": "la la",
                        "negative_prompt": "no drums", "seed": "11"}}]}, **FAST)
        wf.run()
        req = self.mock.requests_to("/api/v1/audio/speech")[0]
        self.assertEqual(req.json, {"model": "m", "input": "p", "lyrics": "la la",
                                    "negative_prompt": "no drums", "seed": 11})


class MusicStylePromptTest(MockedTest):
    def test_wired_style_and_lyrics_reach_native_prompt_endpoints(self):
        models = (
            "minimax/music-3",
            "mureka-ai/mureka-v9.5/generate-song",
            "mureka-ai/mureka-o2/generate-song",
            "provider/mureka-ai/mureka-v9/generate-song",
            "mureka-ai/mureka-v9.5/generate-bgm",
            "mureka-ai/mureka-v9.5/prompt-to-song",
            "other-lab/generate-bgm",
            "other-lab/prompt-to-song",
        )
        self.mock.script("POST", "/api/v1/audio/speech",
                         {"status": 200, "json": {"url": "https://cdn/song.mp3"}})
        for model in models:
            with self.subTest(model=model):
                wf = self.wf_dict({"nodes": [
                    {"id": "style", "type": "text",
                     "fields": {"text": "75 BPM trip-hop, dusty breaks"}},
                    {"id": "lyrics", "type": "text",
                     "fields": {"text": "[Verse]\nThe lights go low"}},
                    {"id": "song", "type": "music", "fields": {"model": model}},
                ], "links": [
                    {"id": "s", "from": {"node": "style", "port": "text"},
                     "to": {"node": "song", "port": "prompt"}},
                    {"id": "l", "from": {"node": "lyrics", "port": "text"},
                     "to": {"node": "song", "port": "lyrics"}},
                ]}, **FAST)
                wf.run()
                self.assertEqual(self.mock.requests_to("/api/v1/audio/speech")[-1].json, {
                    "model": model, "prompt": "75 BPM trip-hop, dusty breaks",
                    "lyrics": "[Verse]\nThe lights go low",
                })

    def test_explicit_prompt_overrides_and_blank_fallback(self):
        self.mock.script("POST", "/api/v1/audio/speech",
                         {"status": 200, "json": {"url": "https://cdn/song.mp3"}})
        for model in ("minimax/music-3", "mureka-ai/mureka-v9.5/generate-song"):
            for prompt in ("  noir piano  ", "   ", None):
                with self.subTest(model=model, prompt=prompt):
                    wf = self.wf_dict({"nodes": [{"id": "song", "type": "music", "fields": {
                        "model": model, "prompt": "wired arrangement",
                        "lyrics": "[Verse]\nThe lights go low",
                        "extraJson": json.dumps({"prompt": prompt, "input": "stale extra input"}),
                    }}]}, **FAST)
                    wf.run()
                    self.assertEqual(self.mock.requests_to("/api/v1/audio/speech")[-1].json, {
                        "model": model,
                        "prompt": prompt if prompt and prompt.strip() else "wired arrangement",
                        "lyrics": "[Verse]\nThe lights go low",
                    })

    def test_unrelated_music_models_keep_input(self):
        self.mock.script("POST", "/api/v1/audio/speech",
                         {"status": 200, "json": {"url": "https://cdn/song.mp3"}})
        for model in ("other-lab/generate-song", "minimax/music-3-cover", "Minimax-Music-2.6"):
            with self.subTest(model=model):
                wf = self.wf_dict({"nodes": [{"id": "song", "type": "music", "fields": {
                    "model": model, "prompt": "quiet piano", "lyrics": "[Verse]\nThe lights go low",
                }}]}, **FAST)
                wf.run()
                self.assertEqual(self.mock.requests_to("/api/v1/audio/speech")[-1].json, {
                    "model": model, "input": "quiet piano", "lyrics": "[Verse]\nThe lights go low",
                })


class RemixTest(MockedTest):
    def test_minimax_cover_matches_the_editor_source_field(self):
        hosted = "https://fixture.invalid/song.mp3"
        saved = "https://fixture.invalid/other.mp3"
        inline = "data:audio/mpeg;base64,U1JD"
        model = "minimax/music-cover"
        for name, src, extra, expected in [
                (model, hosted, {}, {"audio_url": hosted}),
                (model, hosted, {"audio_url": saved, "audio": "unused"}, {"audio_url": saved}),
                (model, inline, {"audio_url": saved}, {"audio_url": saved}),
                (model, hosted, {"audio_url": " "}, {"audio_url": hosted}),
                (model, inline, {}, None),      # it takes only a link, also when no catalog says so
                ("ace-step-cover", hosted, {}, {"audio": hosted}),
        ]:
            with self.subTest(name=name, extra=extra, src=src):
                self.mock.script("POST", "/api/v1/audio/speech",
                                 {"status": 200, "json": {"url": "https://fixture.invalid/result.mp3"}})
                wf = self.wf_dict({"nodes": [
                    {"id": "song", "type": "aupload", "fields": {"audio": src}},
                    {"id": "cover", "type": "remix", "fields": {
                        "model": name, "prompt": "try jazz", "extraJson": json.dumps(extra),
                    }},
                ], "links": [{"from": {"node": "song", "port": "audio"},
                              "to": {"node": "cover", "port": "audio"}}]}, **FAST)
                if expected is None:
                    paid = len(self.mock.requests)
                    with self.assertRaisesRegex(NanoodleError, "needs a hosted track") as ctx:
                        wf.run()
                    self.assertEqual((ctx.exception.code, len(self.mock.requests)), ("unsupported-model-input", paid))
                    continue
                wf.run()
                req = self.mock.requests_to("/api/v1/audio/speech")[-1]
                self.assertEqual(req.json, {"model": name, "input": "try jazz", **expected})

    def test_https_source_rides_as_is(self):
        self.mock.script("POST", "/api/v1/audio/speech",
                         {"status": 200, "json": {"url": "https://cdn/r.mp3"}})
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "aupload", "fields": {"audio": "https://host/src.mp3"}},
            {"id": "n2", "type": "remix",
             "fields": {"model": "m", "prompt": "make it disco", "duration": "20"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "audio"},
                      "to": {"node": "n2", "port": "audio"}}]}, **FAST)
        wf.run()
        req = self.mock.requests_to("/api/v1/audio/speech")[0]
        self.assertEqual(req.json, {"model": "m", "input": "make it disco",
                                    "duration": 20, "audio": "https://host/src.mp3"})

    def test_data_url_source_inlined(self):
        self.mock.script("POST", "/api/v1/audio/speech",
                         {"status": 200, "json": {"url": "https://cdn/r.mp3"}})
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "aupload", "fields": {"audio": "data:audio/mpeg;base64,U1JD"}},
            {"id": "n2", "type": "remix", "fields": {"model": "m", "prompt": "cover it"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "audio"},
                      "to": {"node": "n2", "port": "audio"}}]}, **FAST)
        wf.run()
        req = self.mock.requests_to("/api/v1/audio/speech")[0]
        self.assertEqual(req.json["audio"], "data:audio/mpeg;base64,U1JD")

    def test_missing_audio_source_errors(self):
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "remix", "fields": {"model": "m", "prompt": "p"}}]}, **FAST)
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("no audio", str(ctx.exception))
        self.assertEqual(self.mock.requests, [])

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_oversized_local_source_is_clear_error(self):
        big = "data:audio/mpeg;base64," + "A" * 4_700_000
        # A Remix model may require a public URL instead of the file. Only its entry tells us which.
        listing = "/api/v1/audio-models"
        self.mock.script("GET", listing, {"json": {"data": [{"id": "m", "supported_parameters": {"audio": {}}}]}})
        wf = self.wf_dict({"nodes": [
            {"id": "n1", "type": "aupload", "fields": {"audio": big}},
            {"id": "n2", "type": "remix", "fields": {"model": "m", "prompt": "p"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "audio"},
                      "to": {"node": "n2", "port": "audio"}}]}, **FAST)
        with self.assertRaises(NanoodleError) as ctx:       # before the run, so not a RunError
            wf.run()
        self.assertEqual((ctx.exception.code, ctx.exception.node_id), ("body-too-large", "n2"))
        self.assertIn("too large", str(ctx.exception))
        self.assertNotIsInstance(ctx.exception, RunError)
        self.assertEqual([(r.method, r.path) for r in self.mock.requests], [("GET", listing)])
        self.assertNotIn("test-key", str(self.mock.requests[0].headers))


if __name__ == "__main__":
    unittest.main()
