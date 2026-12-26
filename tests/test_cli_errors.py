"""CLI failures a person meets first: missing files, Ctrl-C, load warnings.

Each one used to end in a Python traceback (or, for Ctrl-C under --json, in
nothing at all on stdout), and run never showed the warnings inspect showed.
"""

import json
import os
import signal
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from nanoodle import NanoodleError
from tests._util import MockedTest
from tests.harness import chat_response
from tests.test_cli import run_cli

GREETING = {
    "nodes": [
        {"id": "n1", "type": "text", "fields": {"text": "Hello"}},
        {"id": "n2", "type": "text", "fields": {"text": "world!"}},
        {"id": "n3", "type": "join", "name": "Greeting", "fields": {"sep": ", "}},
    ],
    "links": [
        {"id": "l1", "from": {"node": "n1", "port": "text"}, "to": {"node": "n3", "port": "a"}},
        {"id": "l2", "from": {"node": "n2", "port": "text"}, "to": {"node": "n3", "port": "b"}},
    ],
}


class CliFileErrorsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.graph = self.path("greeting.json")
        with open(self.graph, "w", encoding="utf-8") as f:
            json.dump(GREETING, f)

    def path(self, name):
        return os.path.join(self.dir.name, name)

    def assert_clean_error(self, argv, message):
        code, out, err = run_cli(argv)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("error: " + message, err)
        self.assertNotIn("Traceback", err)

    def test_a_missing_or_unreadable_workflow_is_one_line(self):
        missing = self.path("missing.json")
        for command in ("run", "inspect"):
            with self.subTest(command=command):
                self.assert_clean_error([command, missing],
                                        "cannot read %r: No such file or directory" % missing)
                self.assert_clean_error([command, self.dir.name],
                                        "cannot read %r: Is a directory" % self.dir.name)

    def test_a_missing_input_file_is_one_line(self):
        for name in ("prompt.txt", "photo.png"):
            with self.subTest(name=name):
                missing = self.path(name)
                self.assert_clean_error(["run", self.graph, "--input", "n2.text=@" + missing],
                                        "cannot read --input file %r: No such file or directory"
                                        % missing)

    def test_a_binary_file_read_as_text_is_one_line_and_json_still_prints(self):
        blob = self.path("photo.raw")
        with open(blob, "wb") as f:
            f.write(b"\xff\xfe\x00binary")
        self.assert_clean_error(["run", self.graph, "--input", "n2.text=@" + blob],
                                "--input file %r is not UTF-8 text" % blob)
        code, out, err = run_cli(["run", self.graph, "--input", "n2.text=@" + blob, "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["nodes"], {})
        self.assertIn("is not UTF-8 text", payload["errors"][0]["message"])

    def test_run_prints_load_warnings_like_inspect(self):
        graph = {"nodes": [{"id": "u", "type": "upload", "fields": {"image": "cat.png"}},
                           {"id": "t", "type": "text", "fields": {"text": "hi"}}], "links": []}
        with open(self.graph, "w", encoding="utf-8") as f:
            json.dump(graph, f)
        _, _, inspected = run_cli(["inspect", self.graph])
        code, _, err = run_cli(["run", self.graph, "--input", "t.text=hi"])
        self.assertEqual(code, 1)   # the image is still required
        warning = next(line for line in inspected.splitlines() if line.startswith("warning: "))
        self.assertIn('fields.image held "cat.png"', warning)
        self.assertIn(warning, err)


class CliInterruptTest(MockedTest):
    """Ctrl-C mid-run: a clean message, the outputs and cost of what finished, exit 130."""

    def run_interrupted(self, *extra):
        """Ctrl-C while the second of two steps waits for its answer."""
        self.mock.script("POST", "/api/v1/chat/completions",
                         [chat_response("draft", cost_usd=0.0123), dict(chat_response("late"), delay=1.5)])
        graph = {"nodes": [{"id": "w", "type": "llm", "name": "Writer", "fields": {"model": "gpt-x", "prompt": "hi"}},
                           {"id": "p", "type": "llm", "name": "Polish", "fields": {"model": "gpt-x"}}],
                 "links": [{"id": "l1", "from": {"node": "w", "port": "text"}, "to": {"node": "p", "port": "prompt"}}]}

        def ctrl_c():
            give_up = time.monotonic() + 20
            while len(self.mock.requests) < 2 and time.monotonic() < give_up:
                time.sleep(0.01)
            os.kill(os.getpid(), signal.SIGINT)

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "g.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(graph, f)
            threading.Thread(target=ctrl_c, daemon=True).start()
            started = time.monotonic()
            result = run_cli(["run", path, "--api-key", "k", "--base-url", self.mock.base_url,
                              "--save-step", "w", "--out", os.path.join(d, "out"), *extra])
            self.assertLess(time.monotonic() - started, 1.4, "it did not wait for the step in flight")
            return result

    def test_json_reports_the_finished_steps_and_their_cost(self):
        code, out, err = self.run_interrupted("--json")
        self.assertEqual(code, 130, err)
        payload = json.loads(out)
        self.assertEqual(payload["nodes"]["w"]["status"], "done")
        self.assertEqual(payload["nodes"]["w"]["costUsd"], 0.0123)
        self.assertEqual(payload["nodes"]["p"]["status"], "error")
        self.assertEqual(payload["costUsd"], 0.0123)
        self.assertIs(payload["costExact"], False)
        self.assertEqual(payload["outputs"], {"Polish": None})
        self.assertIn("text", payload["stepFiles"]["w"], "finished work is still saved")
        self.assertEqual(payload["errors"][0]["code"], "cancelled")
        self.assertEqual(payload["runError"]["code"], "cancelled")
        self.assertIn("interrupted (Ctrl-C)", payload["runError"]["message"])
        self.assertNotIn("Traceback", err)

    def test_a_check_that_fails_because_of_it_is_not_blamed(self):
        # Ctrl-C reaches the programs that a check started too.
        def look():
            signal.raise_signal(signal.SIGINT)
            raise NanoodleError("no Chromium", code="missing-tool")

        with tempfile.TemporaryDirectory() as d, patch("nanoodle.chromium.require_browser", side_effect=look):
            path = os.path.join(d, "sign.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"nodes": [{"id": "l", "type": "lettering", "fields": {"text": "Hi"}}], "links": []}, f)
            code, out, err = run_cli(["run", path, "--json"])
        self.assertEqual(code, 130)
        self.assertEqual(json.loads(out)["runError"]["code"], "cancelled")
        self.assertNotIn("Chromium", err)

    def test_text_mode_says_interrupted_without_a_traceback(self):
        code, out, err = self.run_interrupted()
        self.assertEqual(code, 130, err)
        self.assertIn("Polish: (no result)", out)
        self.assertIn("cost: ~$0.0123", err)
        self.assertIn("error: interrupted (Ctrl-C)", err)
        self.assertNotIn("Traceback", err)

    def test_the_handlers_of_the_caller_come_back(self):
        before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
        self.run_interrupted("--json")
        self.assertEqual((signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)), before)


if __name__ == "__main__":
    unittest.main()
