"""Fabric's version, resolution and soundtrack can all be supplied by wires."""

import json
import unittest

from nanoodle import NanoodleError, Workflow
from nanoodle.graph import Node
from nanoodle.media import make_data_url
from nanoodle.sound_limit import check_held_length
from nanoodle.transport import HttpResponse
from tests.test_avatar_prices import avatar, menu
from tests.test_video_jobs import wav

MODEL = "veed-fabric-1.0"
V1 = {"default_resolution": "480p", "per_second_by_resolution": {"480p": .10, "720p": .20},
      "minimum_billable_duration": 3, "maximum_duration": 120}
V2 = {"default_resolution": "720p", "per_second_by_resolution": {"720p": .12, "1080p": .18, "2k": .30},
      "minimum_billable_duration": 3, "maximum_duration": 300}
ROW = {"id": MODEL, "capabilities": {"image_to_video": True, "audio_input": True},
       "supported_parameters": {"parameters": {"version": menu("1.0", "2.0"),
                                                "resolution": menu("480p", "720p", "1080p", "2k")}},
       "pricing": {"unit": "USD/input_audio_second", "versions": {"1.0": V1, "2.0": V2},
                   "default_version": "1.0", "per_second_by_resolution": V1["per_second_by_resolution"]}}


class FabricTest(unittest.TestCase):
    def run_job(self, *, options=None, resolution=None, wires=None, writers=None, row=ROW, seconds=4, source="text"):
        nodes = [{"id": "job", "type": "lipsync", "fields": {
            "model": MODEL, "modelOpts": options or {}, "resolution": resolution}}]
        links = []
        voice = make_data_url(wav(seconds, 1000), "audio/wav")
        texts = {"audio": voice, "image": "https://files.example/f.png", **(wires or {}), **(writers or {})}
        for port, value in texts.items():
            kind, fields, out = "text", {"text": value}, "text"
            if port in (writers or {}):
                kind, fields = "llm", {"model": "chat", "prompt": port}
            elif port == "audio" and source == "aupload":
                kind, fields, out = "aupload", {"audio": value}, "audio"
            elif port == "audio" and source == "choice":
                kind, fields = "choice", {"options": value}
            nodes.append({"id": port, "type": kind, "fields": fields})
            links.append({"from": {"node": port, "port": out}, "to": {"node": "job", "port": port}})
        self.requests, self.jobs = [], []

        def http(method, url, body=None, **kwargs):
            self.requests.append(url)
            if url.endswith("/sound.wav"):
                return HttpResponse(200, {"content-type": "audio/wav"}, wav(seconds))
            if url.endswith("/chat/completions"):
                port = json.loads(body)["messages"][-1]["content"]
                reply = {"choices": [{"message": {"content": writers[port]}}]}
            elif url.endswith("/generate-video"):
                self.jobs.append(json.loads(body))
                reply = {"runId": "r"}
            else:
                self.assertTrue(url.endswith("/video/status?requestId=r"))
                reply = {"status": "COMPLETED", "output": {"url": "https://files.example/done.mp4"}}
            return HttpResponse(200, {"content-type": "application/json"}, json.dumps(reply).encode())

        Workflow.from_dict({"nodes": nodes, "links": links}, api_key="test-key", base_url="https://api.example",
                           http=http, catalog={"video": [row]}, poll_intervals={"video": .001}).run()
        self.assertEqual(len(self.jobs), 1)
        return self.jobs[0]

    def test_missing_version_uses_the_default_but_malformed_choices_cannot_start(self):
        self.assertEqual(self.run_job()["resolution"], "480p")
        for version in ("3.0", "", None, 2, False, ["1.0"]):
            with self.subTest(version=version), self.assertRaises(NanoodleError) as caught:
                self.run_job(options={"version": version})
            self.assertEqual(caught.exception.code, "invalid-setting")
            self.assertEqual(self.requests, [])
            self.assertIsNone(avatar(ROW, 10, modelOpts={"version": version})["usd"])
        old = dict(ROW, pricing={"per_second_by_resolution": V1["per_second_by_resolution"]})
        self.assertEqual(self.run_job(options={"version": "3.0"}, row=old)["resolution"], "480p")

    def test_known_version_wins_over_static_json_and_pending_whole_options(self):
        for pending in (False, True):
            wires, writers = {}, {}
            (writers if pending else wires)["modelOpts"] = '{"version":"1.0"}'
            wires["modelOpts.version"] = "2.0"
            with self.assertRaises(NanoodleError) as caught:
                self.run_job(wires=wires, writers=writers, resolution="480p")
            self.assertEqual(caught.exception.code, "invalid-setting")
            self.assertEqual(self.requests, [])
            job = self.run_job(wires=wires, writers=writers, resolution="1080p")
            self.assertEqual((job["version"], job["resolution"]), ("2.0", "1080p"))

    def test_pending_choice_can_repair_the_settings_and_is_checked_again_before_submission(self):
        job = self.run_job(options={"version": "2.0"}, resolution="480p", writers={"resolution": "2k"})
        self.assertEqual(job["resolution"], "2k")
        job = self.run_job(resolution="1080p", writers={"modelOpts.version": "2.0"})
        self.assertEqual(job["version"], "2.0")
        with self.assertRaises(NanoodleError):
            self.run_job(resolution="480p", writers={"modelOpts.version": "2.0"})
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.jobs, [])

    def test_known_tracks_fail_before_a_writer_but_pending_versions_can_make_them_fit(self):
        for source in ("text", "choice", "aupload"):
            with self.subTest(source=source), self.assertRaises(NanoodleError) as caught:
                self.run_job(seconds=121, source=source, writers={"resolution": "720p"})
            self.assertEqual(caught.exception.code, "unsupported-model-input")
            self.assertEqual(self.requests, [])
        for writers in ({"modelOpts.version": "2.0"}, {"modelOpts": '{"version":"2.0"}'}):
            job = self.run_job(seconds=121, options={"version": "1.0"}, writers=writers)
            self.assertEqual(job["version"], "2.0")
        with self.assertRaisesRegex(NanoodleError, "takes up to 120 s"):
            self.run_job(seconds=121, wires={"modelOpts.version": "1.0"}, writers={"modelOpts": '{"version":"2.0"}'})
        self.assertEqual(self.requests, [])
        with self.assertRaises(NanoodleError):
            self.run_job(seconds=121, options={"version": "2.0"}, writers={"modelOpts.version": "1.0"})
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.jobs, [])

    def test_audio_limit_keeps_encoder_tolerance_and_checks_linked_recordings_before_submit(self):
        for version, limit in (("1.0", 120), ("2.0", 300)):
            node = Node("job", "lipsync", {"model": MODEL, "modelOpts": {"version": version}})
            held = {"audio": make_data_url(wav(limit + .2, 1000), "audio/wav")}
            check_held_length(node, held, {"video": [ROW]})
            with self.assertRaisesRegex(NanoodleError, f"takes up to {limit} s"):
                held = {"audio": make_data_url(wav(limit + .21, 1000), "audio/wav")}
                check_held_length(node, held, {"video": [ROW]})
        url = "https://files.example/sound.wav"
        with self.assertRaisesRegex(NanoodleError, "takes up to 120 s"):
            self.run_job(seconds=121, wires={"audio": url})
        self.assertEqual(self.requests, [url])
        self.assertEqual(self.jobs, [])

    def test_a_writer_cannot_make_a_track_longer_than_every_version_fit(self):
        for writers in ({"modelOpts.version": "2.0"}, {"modelOpts": '{"version":"2.0"}'}):
            with self.assertRaisesRegex(NanoodleError, "takes up to 300 s"):
                self.run_job(seconds=301, writers=writers)
            self.assertEqual(self.requests, [])
            self.assertEqual(self.run_job(seconds=300.2, writers=writers)["version"], "2.0")
        # A writer choosing the model itself can still pick a different service.
        with self.assertRaisesRegex(NanoodleError, "takes up to 120 s"):
            self.run_job(seconds=301, writers={"model": MODEL})
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.jobs, [])

    def test_an_incomplete_duration_table_leaves_the_version_decision_open(self):
        track = {"audio": make_data_url(wav(301, 1000), "audio/wav")}
        node = Node("job", "lipsync", {"model": MODEL})
        for missing in ({}, None, {"maximum_duration": False}, {"maximum_duration": "300"},
                        {"maximum_duration": 0}, {"maximum_duration": float("inf")}):
            terms = dict(ROW["pricing"], versions={"1.0": V1, "2.0": missing})
            catalog = {"video": [dict(ROW, pricing=terms)]}
            for port in ("modelOpts.version", "modelOpts"):
                check_held_length(node, track, catalog, {port})
            # A known default still uses its own limit.
            with self.assertRaisesRegex(NanoodleError, "takes up to 120 s"):
                check_held_length(node, track, catalog)
        check_held_length(node, track, {}, {"modelOpts.version"})

    def test_rate_minimum_and_measured_ceiling_belong_to_the_selected_version(self):
        for version, terms in (("1.0", V1), ("2.0", V2)):
            for resolution, rate in terms["per_second_by_resolution"].items():
                fields = {"modelOpts": {"version": version}, "resolution": resolution}
                for seconds, billed in ((1.5, 3), (3.01, 4), (terms["maximum_duration"], terms["maximum_duration"])):
                    item = avatar(ROW, seconds, **fields)
                    self.assertEqual(item["basis"], "catalog", item)
                    self.assertAlmostEqual(item["usd"], billed * rate, 9)
                for seconds in (None, terms["maximum_duration"] + .01):
                    self.assertIsNone(avatar(ROW, seconds, **fields)["usd"])
        self.assertIsNone(avatar(ROW, 4, modelOpts={"version": "2.0"}, resolution="480p")["usd"])
        self.assertIsNone(avatar(ROW, 4, modelOpts={"resolution": "1080p"})["usd"])
        conflict = dict(ROW, pricing=dict(ROW["pricing"], per_second_by_resolution={"480p": .50}))
        self.assertIsNone(avatar(conflict, 4)["usd"])
