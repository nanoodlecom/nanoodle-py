"""The command-line contract the three executors share: flags, exit codes, reports."""

import base64
import contextlib
import io
import json
import os
import queue
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

from tests._util import MockedTest
from tests.harness import chat_response
from tests.test_cli import PNG_B64, run_cli

import nanoodle
from nanoodle import NanoodleError, Workflow, __version__
from nanoodle.__main__ import main
from nanoodle.cli.load import read_env_file
from nanoodle.cli.report import print_json
from nanoodle.scheduler import GraphRun

PNG = "data:image/png;base64," + PNG_B64
RUN_KEYS = ["contract", "outputs", "costUsd", "costExact", "remainingBalance", "errors", "gated", "promptTrims",
            "payments", "warnings", "runError", "nodes"]
TEXT = {"nodes": [{"id": "t", "type": "text", "name": "Greeting", "fields": {"text": "hello"}}]}
WRITER = {"nodes": [{"id": "w", "type": "llm", "name": "Writer", "fields": {"model": "m", "prompt": "hi"}}]}


class ContractTest(MockedTest):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        env = unittest.mock.patch.dict(os.environ, {"NANOGPT_BASE_URL": self.mock.base_url})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("NANOGPT_API_KEY", None)

    def graph(self, data):
        path = self.dir / "graph.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def file(self, name, data):
        path = self.dir / name
        path.write_bytes(data if isinstance(data, bytes) else data.encode())
        return str(path)

    def report(self, *argv, code=0):
        got, out, err = run_cli([*argv, "--json"])
        self.assertEqual(got, code, err)
        self.assertNotIn("Traceback", err)
        return json.loads(out)


class UsageTest(ContractTest):
    def usage(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as end:
            main(list(argv))
        return end.exception.code, out.getvalue(), err.getvalue()

    def test_wrong_usage_exits_with_2_and_sends_nothing(self):
        path = self.graph(WRITER)
        for extra in (["--bogus"], ["another.json"], ["--input"], ["--input", "Name"], ["--input", "=x"],
                      ["--set", "w.model"], ["--timeout-ms", "soon"], ["--timeout-ms", "-1"],
                      ["--timeout-ms", "nan"], ["--timeout-ms", ""], ["--timeout-ms", "2147483648"],
                      ["--max-concurrency", "0"], ["--max-concurrency", "1.5"], ["--max-con", "2"]):
            with self.subTest(extra=extra):
                code, out, _ = self.usage("run", path, "--api-key", "k", *extra)
                self.assertEqual((code, out), (2, ""))
        for argv in ([], ["run"], ["walk", path]):
            with self.subTest(argv=argv):
                self.assertEqual(self.usage(*argv)[0], 2)
        self.assertEqual(self.mock.requests, [])

    def test_help_shows_every_flag_and_ends_with_where_the_docs_are(self):
        code, out, _ = self.usage("--help")
        self.assertEqual(code, 0)
        for word in ("run", "inspect", "--save-step", "--submit-timeout-ms", "--max-concurrency", "--catalog"):
            self.assertIn(word, out)
        last = out.rstrip().splitlines()[-1]
        self.assertRegex(last, r"^Docs: .* and https://\S+$")
        folder = last[len("Docs: "):last.index(" and https://")]
        self.assertTrue((Path(folder) / "SPEC-format.md").is_file(), folder)

    def test_version(self):
        self.assertEqual(self.usage("--version")[:2], (0, "nanoodle %s\n" % __version__))

    def test_a_flag_and_its_value_can_be_one_word(self):
        self.assertEqual(self.report("run", self.graph(TEXT), "--input=Greeting=a=b")["outputs"], {"Greeting": "a=b"})


class KeyTest(ContractTest):
    def test_env_file_syntax(self):
        path = self.file("env", '\ufeffA=1 # note\r\nexport B="two # words"\r\nC=\'x\'\nA=last\nD=a#b\nnot a line\nE=\n')
        self.assertEqual(read_env_file(path), {"A": "last", "B": "two # words", "C": "x", "D": "a#b", "E": ""})

    def test_the_flag_wins_and_blank_is_missing(self):
        env = self.file("env", "NANOGPT_API_KEY=from-file\n")
        for flag, sent in ((" from-flag ", "from-flag"), ("  ", "from-file")):
            self.mock.script("POST", "/api/v1/chat/completions", chat_response("ok"))
            self.report("run", self.graph(WRITER), "--key", flag, "--env-file", env)
            self.assertEqual(self.mock.requests[-1].headers["authorization"], "Bearer " + sent)

    def test_a_file_without_the_key_is_refused_even_with_one_in_the_environment(self):
        for body, says in (("OTHER=1\n", "no NANOGPT_API_KEY entry"), ("NANOGPT_API_KEY=\n", "is empty")):
            with unittest.mock.patch.dict(os.environ, {"NANOGPT_API_KEY": "ambient"}):
                report = self.report("run", self.graph(WRITER), "--env-file", self.file("env", body), code=1)
            self.assertEqual(report["runError"]["code"], "no-key")
            self.assertIn(says, report["runError"]["message"])
        self.assertEqual(self.mock.requests, [])

    def test_pay_never_uses_a_key(self):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("ok"))
        self.report("run", self.graph(WRITER), "--pay", "--api-key", "k")
        self.assertNotIn("authorization", self.mock.requests[0].headers)


class ValueFileTest(ContractTest):
    def test_the_kind_of_the_input_decides_how_a_file_is_read(self):
        # A picture's name does not make its content one, and the other way round.
        path = self.file("notes.png", "just text")
        self.assertEqual(self.report("run", self.graph(TEXT), "--input", "Greeting=@" + path)["outputs"],
                         {"Greeting": "just text"})
        upload = self.graph({"nodes": [{"id": "u", "type": "upload", "name": "Photo", "fields": {}}]})
        photo = self.file("photo.txt", base64.b64decode(PNG_B64))
        self.assertEqual(self.report("run", upload, "--input", "Photo=@" + photo)["outputs"]["Photo"]["mime"],
                         "image/png")

    def test_a_double_at_sign_is_one(self):
        self.assertEqual(self.report("run", self.graph(TEXT), "--input", "Greeting=@@you")["outputs"],
                         {"Greeting": "@you"})

    def test_unreadable_files(self):
        for value, code in (("@" + str(self.dir / "none"), "file-not-found"), ("@" + str(self.dir), "file-unreadable"),
                            ("@" + self.file("raw", b"\xff\xfe"), "invalid-input")):
            report = self.report("run", self.graph(TEXT), "--input", "Greeting=" + value, code=1)
            self.assertEqual(report["runError"]["code"], code)


class ReportTest(ContractTest):
    def test_the_same_keys_whatever_happened(self):
        self.assertEqual(list(self.report("run", self.graph(TEXT))), RUN_KEYS)
        refused = self.report("run", self.graph(WRITER), code=1)
        self.assertEqual(list(refused), RUN_KEYS)
        self.assertEqual(refused["runError"]["code"], "no-key")
        self.assertIn("--env-file", refused["runError"]["message"])
        unloaded = self.report("run", str(self.dir / "none.json"), code=1)
        self.assertEqual(list(unloaded), RUN_KEYS)
        self.assertEqual((unloaded["outputs"], unloaded["runError"]["code"]), ({}, "file-not-found"))

    def test_a_failed_step(self):
        self.mock.script("POST", "/api/v1/chat/completions", {"status": 402, "json": {"error": "empty"}})
        report = self.report("run", self.graph(WRITER), "--api-key", "k", code=1)
        error, = report["errors"]
        self.assertEqual((error["nodeId"], error["node_id"], error["name"], error["code"]),
                         ("w", "w", "Writer", "funds"))
        self.assertEqual(report["runError"]["code"], "funds")

    def test_refused_audio_runs_preserve_each_known_output_key(self):
        # SPEC-report allows Python's known output keys with nulls on a refusal.
        for kind, name, fields in (
                ("tts", "Voice", {"model": "qwen-audio-4-tts", "prompt": "hello", "extraJson": '{"input": ""}'}),
                ("transcribe", "Words", {"model": "qwen-audio-4-asr", "output": "times",
                                         "url": "https://files.example/voice.wav"})):
            with self.subTest(kind=kind):
                graph = {"nodes": [*WRITER["nodes"], {"id": "s", "type": kind, "name": name, "fields": fields}]}
                report = self.report("run", self.graph(graph), "--api-key", "k", code=1)
                self.assertEqual(report["runError"]["code"], "invalid-setting")
                self.assertEqual(report["errors"][0]["nodeId"], "s")
                self.assertEqual(report["outputs"], {"Writer": None, name: None})
                self.assertEqual((report["nodes"], report["costUsd"], report["payments"]), ({}, 0, []))
                self.assertEqual(self.mock.requests, [])

    def test_warnings_have_a_code(self):
        graph = {"nodes": [*TEXT["nodes"], {"id": "x", "type": "hologram", "fields": {}}]}
        warning, = self.report("inspect", self.graph(graph))["warnings"]
        self.assertEqual((warning["code"], warning["nodeId"]), ("unknown-node-type", "x"))

    def test_text_only_runs_create_no_folder(self):
        out = self.dir / "out"
        self.report("run", self.graph(TEXT), "--out", str(out))
        self.assertFalse(out.exists())

    def test_a_folder_that_cannot_be_written_is_refused_before_paying(self):
        blocked = self.file("blocked", "a file")
        for out in (blocked, os.path.join(blocked, "deeper")):
            report = self.report("run", self.graph(WRITER), "--api-key", "k", "--out", out, code=1)
            self.assertEqual(report["runError"]["code"], "output-save-failed")
        self.assertEqual(self.mock.requests, [])


class InspectTest(ContractTest):
    def test_json(self):
        graph = {"nodes": [{"id": "t", "type": "text", "name": "Idea", "fields": {"text": "a fox"}},
                           {"id": "w", "type": "llm", "name": "Writer", "fields": {"model": "m"}}],
                 "links": [{"from": {"node": "t", "port": "text"}, "to": {"node": "w", "port": "prompt"}}]}
        report = self.report("inspect", self.graph(graph))
        self.assertEqual(report["inputs"][0], {"key": "Idea", "nodeId": "t", "field": "text", "kind": "textarea",
                                               "label": "Text", "optional": False, "def": "a fox", "title": "Idea"})
        self.assertEqual(report["outputs"], [{"key": "Writer", "nodeId": "w", "type": "llm",
                                              "ports": [{"name": "text", "type": "text"}]}])
        self.assertIn({"id": "w", "type": "llm", "name": "Writer"}, report["nodes"])
        self.assertIn("w.model", [s["key"] for s in report["settings"]])

    def test_failure_has_the_same_keys_and_says_why(self):
        report = self.report("inspect", str(self.dir / "none.json"), code=1)
        self.assertEqual(report["runError"]["code"], "file-not-found")
        for key in ("inputs", "outputs", "settings", "nodes", "warnings"):
            self.assertEqual(report[key], [])


class LibraryCodesTest(ContractTest):
    def refused(self, graph, *args, **kwargs):
        with self.assertRaises(NanoodleError) as refused:
            Workflow.from_dict(graph, api_key="k").run(*args, **kwargs)
        return refused.exception

    def test_errors_blame_a_step(self):
        wired = {"nodes": [*TEXT["nodes"], *WRITER["nodes"]],
                 "links": [{"from": {"node": "t", "port": "text"}, "to": {"node": "w", "port": "prompt"}}]}
        self.assertEqual(vars(self.refused(wired, {"w.prompt": "x"}))["code"], "wired")
        both = self.refused(WRITER, settings={"w.temperature": "hot", "w.maxTokens": "many"})
        self.assertEqual((both.code, both.node_id), ("invalid-setting", "w"))
        self.assertIn("w.temperature", str(both))
        self.assertIn("w.maxTokens", str(both))

    def test_a_step_name_alone_is_not_a_setting(self):
        self.assertEqual(self.refused(WRITER, settings={"Writer": "x"}).code, "unknown-setting")

    def test_a_cycle_is_a_load_warning(self):
        nodes = [{"id": i, "type": "join", "fields": {}} for i in "ab"]
        links = [{"from": {"node": a, "port": "text"}, "to": {"node": b, "port": "a"}} for a, b in ("ab", "ba")]
        warning, = Workflow.from_dict({"nodes": nodes, "links": links}).warnings
        self.assertEqual(warning.code, "cycle")

    def test_a_damaged_link_has_a_code(self):
        with self.assertRaises(NanoodleError) as refused:
            Workflow.load("https://nanoodle.com/#g=%%%")
        self.assertEqual(refused.exception.code, "invalid-graph")

    @unittest.skipUnless(hasattr(signal, "setitimer"), "needs interval timers")
    def test_a_signal_at_the_end_of_a_wait_does_not_block_the_run(self):
        # SimpleQueue.get(timeout) then waits for ever, and Ctrl-C did not stop the run.
        with unittest.mock.patch.object(GraphRun, "run", autospec=True) as started_run:
            Workflow.from_dict(TEXT).run()
        run = started_run.call_args.args[0]
        self.assertIsInstance(run.finished, queue.Queue)
        before = signal.signal(signal.SIGALRM, lambda *_: time.sleep(0.02))
        try:
            signal.setitimer(signal.ITIMER_REAL, 0.045)
            started = time.monotonic()
            self.assertIsNone(run._wait(0.05))
            self.assertLess(time.monotonic() - started, 1)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, before)



class NothingIsLostTest(ContractTest):
    """A result was paid for, so the report holds it whatever happens at the end."""

    def interrupted(self, run):
        with unittest.mock.patch.object(Workflow, "run", run):
            return self.report("run", self.graph(WRITER), "--key", "k", code=130)

    def test_a_run_that_cannot_say_what_it_did_prints_no_report(self):
        def run(wf, *args, on_progress, **options):
            on_progress({"type": "node-start", "node_id": "w", "name": "Writer"})
            on_progress({"type": "node-run-id", "node_id": "w", "name": "Writer", "run_id": "JOB-77"})
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGINT)
        with unittest.mock.patch.object(Workflow, "run", run):
            code, out, err = run_cli(["run", self.graph(WRITER), "--key", "k", "--json"])
        self.assertEqual((code, out), (130, ""))
        self.assertIn("JOB-77", err)

    def test_an_interrupt_before_the_first_step_is(self):
        def run(wf, *args, **options):
            raise KeyboardInterrupt
        report = self.interrupted(run)
        self.assertEqual((report["costExact"], report["nodes"]), (True, {}))

    def test_a_report_is_strict_json(self):
        path = self.dir / "graph.json"
        path.write_text('{"nodes":[{"id":"w","type":"llm","fields":{"model":"m","temperature":1e999}}]}')
        _code, out, _err = run_cli(["inspect", str(path), "--json"])
        self.assertNotIn("Infinity", out)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            print_json({"a": [float("inf"), float("nan"), 1.5]})
        self.assertEqual(json.loads(out.getvalue()), {"a": [None, None, 1.5]})

    def test_a_long_name_still_makes_a_file(self):
        graph = {"nodes": [{"id": "u%d" % i, "type": "upload", "name": "n" * 300 + str(i), "fields": {"image": PNG}}
                           for i in range(2)]}
        report = self.report("run", self.graph(graph), "--out", str(self.dir / "out"))
        self.assertEqual(sorted(p.name for p in (self.dir / "out").iterdir()), ["n" * 100 + ".png", "n" * 100 + "_2.png"])
        self.assertEqual(len({o["file"] for o in report["outputs"].values()}), 2)

    def program(self, encoding, *argv):
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
        if encoding:
            env["PYTHONIOENCODING"] = encoding
        env["PYTHONPATH"] = str(Path(nanoodle.__file__).parents[1])
        return subprocess.run([sys.executable, "-m", "nanoodle", *argv], env=env, capture_output=True, timeout=60)

    def test_text_that_the_output_cannot_encode_is_printed(self):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("\u5b57 \ud83d!", cost_usd=0.01))
        path = self.graph(WRITER)
        for encoding, shown in (("cp1252", rb"\u5b57 \ud83d!"), ("utf-8", b"\xe5\xad\x97 \\ud83d!"),
                                (None, b"\xe5\xad\x97 \\ud83d!")):
            with self.subTest(encoding=encoding):
                done = self.program(encoding, "run", path, "--key", "k", "--base-url", self.mock.base_url)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(shown, done.stdout)
                self.assertIn(b"$0.0100", done.stderr)
        video = self.graph({"nodes": [{"id": "v", "type": "tvideo", "fields": {"model": "m", "prompt": "p"}}]})
        self.assertEqual(self.program("cp1252", "inspect", video).returncode, 0)

    def test_half_a_character_is_saved(self):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("a\ud83d", cost_usd=0.01))
        report = self.report("run", self.graph(WRITER), "--key", "k", "--save-step", "w", "--out", str(self.dir / "out"))
        self.assertEqual(Path(report["stepFiles"]["w"]["text"]).read_text("utf-8"), "a\ufffd")


if __name__ == "__main__":
    unittest.main()
