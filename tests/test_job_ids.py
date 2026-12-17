"""The job id of a paid async step survives a timeout.

A video, 3D or music submit is the charge. Once it returns a job id the job
runs, and bills, on NanoGPT's side whatever happens here. The runner used to
drop that id: a step that timed out said only that "the job may still be
running", with no way to find which job. nanoodle-js keeps it on the node
record and in the CLI's --json output (runId); these tests pin the same here.

A video job that ends in CONTENT_POLICY_VIOLATION is also a final answer. It
was polled until the step's own limit, and video has no default limit.
"""

import json
import os
import tempfile

from tests import fixture
from tests._util import FAST, MockedTest
from tests.harness import video_status
from tests.test_cli import run_cli

from nanoodle import RunError


class JobIdTest(MockedTest):
    def test_a_finished_video_reports_its_job_id(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r-77", "cost": 0.25}})
        self.mock.script("GET", "/api/video/status", video_status("COMPLETED", url="https://cdn/v.mp4"))
        events = []
        result = self.wf("video-poll.json", **FAST).run(on_progress=events.append)
        self.assertEqual(result.nodes["n1"].run_id, "r-77")
        announced = [e for e in events if e["type"] == "node-run-id"]
        self.assertEqual([(e["node_id"], e["run_id"]) for e in announced], [("n1", "r-77")])

    def test_a_video_that_timed_out_keeps_its_job_id(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r-slow", "cost": 0.25}})
        self.mock.script("GET", "/api/video/status", {"status": 200, "json": {"status": "PENDING"}})
        wf = self.wf("video-poll.json", poll_intervals={"video": 0.01}, timeouts={"video": 0.05})
        with self.assertRaises(RunError) as ctx:
            wf.run()
        record = ctx.exception.result.nodes["n1"]
        self.assertEqual(record.status, "error")
        self.assertEqual(record.run_id, "r-slow")
        self.assertAlmostEqual(ctx.exception.result.cost_usd, 0.25)

    def test_the_run_deadline_keeps_the_job_id_of_an_abandoned_step(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r-late"}})
        self.mock.script("GET", "/api/video/status", {"status": 200, "json": {"status": "PENDING"}})
        wf = self.wf("video-poll.json", poll_intervals={"video": 0.01})
        with self.assertRaises(RunError) as ctx:
            wf.run(timeout=0.3)
        record = ctx.exception.result.nodes["n1"]
        self.assertIn("run timed out", record.error)
        self.assertEqual(record.run_id, "r-late")

    def test_a_music_job_keeps_its_id(self):
        self.mock.script("POST", "/api/v1/audio/speech", {"status": 200, "json": {"runId": "job-9"}})
        self.mock.script("GET", "/api/tts/status", {"status": 200, "json": {"status": "pending"}})
        wf = self.wf("music-poll.json", poll_intervals={"audio": 0.01}, timeouts={"audio": 0.05})
        with self.assertRaises(RunError) as ctx:
            wf.run()
        self.assertEqual(ctx.exception.result.nodes["n1"].run_id, "job-9")

    def test_steps_without_a_job_have_none(self):
        result = self.wf_dict({"nodes": [{"id": "t", "type": "text", "fields": {"text": "hi"}}]}).run()
        self.assertIsNone(result.nodes["t"].run_id)

    def test_content_policy_violation_ends_the_video_poll(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r-cpv"}})
        self.mock.script("GET", "/api/video/status", video_status("CONTENT_POLICY_VIOLATION"))
        # no video limit: before the fix this polled until the run deadline
        wf = self.wf("video-poll.json", poll_intervals={"video": 0.01})
        with self.assertRaises(RunError) as ctx:
            wf.run(timeout=5)
        self.assertIn("video failed: CONTENT_POLICY_VIOLATION", str(ctx.exception))
        self.assertEqual(len(self.mock.requests_to("/api/video/status")), 1)

    def test_cli_reports_the_job_id(self):
        self.mock.script("POST", "/api/generate-video", {"status": 200, "json": {"runId": "r-cli"}})
        self.mock.script("GET", "/api/video/status", {"status": 200, "json": {"status": "PENDING"}})
        argv = ["run", fixture("video-poll.json"), "--api-key", "k", "--base-url", self.mock.base_url,
                "--timeout", "0.3"]
        code, out, err = run_cli(argv + ["--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["nodes"]["n1"]["runId"], "r-cli")
        self.assertIn("note: step n1 started NanoGPT job r-cli before it stopped", err)
        with tempfile.TemporaryDirectory() as d:
            cwd = os.getcwd()
            os.chdir(d)
            try:
                code, out, err = run_cli(argv)
            finally:
                os.chdir(cwd)
        self.assertEqual(code, 1)
        self.assertIn("note: step n1 started NanoGPT job r-cli before it stopped", err)
