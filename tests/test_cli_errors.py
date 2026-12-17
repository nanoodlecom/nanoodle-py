"""CLI failures a person meets first: missing files, Ctrl-C, load warnings.

Each one used to end in a Python traceback (or, for Ctrl-C under --json, in
nothing at all on stdout), and run never showed the warnings inspect showed.
"""

import json
import os
import tempfile
import unittest
import unittest.mock

from tests.test_cli import run_cli

from nanoodle import Workflow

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


class CliInterruptTest(unittest.TestCase):
    """Ctrl-C mid-run: a clean message, the cost of what finished, exit 130."""

    def run_interrupted(self, *extra):
        graph = {"nodes": [{"id": "w", "type": "llm", "name": "Writer",
                            "fields": {"model": "gpt-x", "prompt": "hi"}},
                           {"id": "p", "type": "llm", "name": "Polish", "fields": {"model": "gpt-x"}}],
                 "links": [{"id": "l1", "from": {"node": "w", "port": "text"},
                            "to": {"node": "p", "port": "prompt"}}]}

        def interrupted_run(wf, inputs=None, settings=None, timeout=None, on_progress=None):
            # What a terminal's Ctrl-C does while the second step is in flight:
            # the scheduler on the main thread raises KeyboardInterrupt, with no result.
            on_progress({"type": "node-start", "node_id": "w", "name": "Writer"})
            on_progress({"type": "node-done", "node_id": "w", "name": "Writer", "ms": 5,
                         "cost_usd": 0.0123})
            on_progress({"type": "node-start", "node_id": "p", "name": "Polish"})
            raise KeyboardInterrupt

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "g.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(graph, f)
            with unittest.mock.patch.object(Workflow, "run", interrupted_run):
                try:
                    return run_cli(["run", path, "--api-key", "k", *extra])
                except KeyboardInterrupt:
                    self.fail("Ctrl-C escaped the CLI as a traceback")

    def test_json_reports_the_finished_steps_and_their_cost(self):
        code, out, err = self.run_interrupted("--json")
        self.assertEqual(code, 130)
        payload = json.loads(out)
        self.assertEqual(payload["nodes"]["w"]["status"], "done")
        self.assertEqual(payload["nodes"]["w"]["costUsd"], 0.0123)
        self.assertEqual(payload["nodes"]["p"]["status"], "error")
        self.assertIn("interrupted", payload["nodes"]["p"]["error"])
        self.assertEqual(payload["costUsd"], 0.0123)
        self.assertIs(payload["costExact"], False)
        self.assertEqual(payload["outputs"], {"Polish": None})
        self.assertIn("interrupted (Ctrl-C)", payload["errors"][0]["message"])
        self.assertIn("cost of finished steps: at least $0.0123", err)
        self.assertNotIn("Traceback", err)

    def test_text_mode_says_interrupted_without_a_traceback(self):
        code, out, err = self.run_interrupted()
        self.assertEqual(code, 130)
        self.assertEqual(out, "")
        self.assertIn("error: interrupted (Ctrl-C)", err)
        self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()
