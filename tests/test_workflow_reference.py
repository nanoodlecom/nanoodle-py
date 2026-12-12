"""Run the local examples from the README and the workflow references."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import nanoodle
from nanoodle import Workflow
from nanoodle.graph import Graph, Link, MAX_FRAMES, NODE_TYPES, Node, wire_issue
from tests.harness import MockNanoGPT, chat_response, image_response

DOCS = Path(__file__).resolve().parents[1] / "docs"
README = (DOCS.parent / "README.md").read_text(encoding="utf-8")
DESIGN = (DOCS / "DESIGN.md").read_text(encoding="utf-8")
FORMAT = (DOCS / "SPEC-format.md").read_text(encoding="utf-8")
IO = (DOCS / "SPEC-io.md").read_text(encoding="utf-8")


def block(doc, language):
    return doc.split("```" + language + "\n")[1].split("\n```")[0]


class WorkflowReference(unittest.TestCase):
    def test_run_the_greeting_and_the_exact_settings_example(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "greeting.json"
            file.write_text(block(FORMAT, "json"), encoding="utf-8")
            wf = Workflow.load(str(file))
            self.assertEqual(wf.warnings, [])
            self.assertEqual(wf.run()["Greeting"], "Hello, world!")
            self.assertEqual(wf.run({"n2.text": "reader!"})["n3"], "Hello, reader!")
            for sep in ("", "\n"):
                result = wf.run(settings={"n3.sep": sep})
                self.assertEqual(result["Greeting"], "Hello" + sep + "world!")
            self.assertEqual(wf.run()["Greeting"], "Hello, world!")
            env = dict(os.environ, NANOGPT_API_KEY="", PYTHONIOENCODING="utf-8",
                       PYTHONPATH=str(Path(nanoodle.__file__).resolve().parents[1]))

            def run(*args):
                return subprocess.check_output(
                    [sys.executable, *args], cwd=folder, env=env, stderr=subprocess.PIPE,
                    timeout=15, encoding="utf-8",
                ).strip()

            def script(code):
                (Path(folder) / "greet.py").write_text(code, encoding="utf-8")
                return run("greet.py")

            self.assertEqual(script(block(IO, "python")), block(IO, "text"))
            quickstart = README.split("## Quickstart (library)")[1]
            self.assertEqual(script(block(quickstart, "python")), "Hello, reader!")

            commands = block(DESIGN, "bash")
            self.assertIn(commands, README)
            self.assertEqual(commands, 'python -m nanoodle inspect greeting.json\n'
                             'python -m nanoodle run greeting.json --input "n2.text=reader!"')
            inspect = run("-m", "nanoodle", "inspect", "greeting.json")
            for key in ("n1.text", "n2.text", "n3.sep", "Greeting"):
                self.assertIn(key, inspect)
            output = run("-m", "nanoodle", "run", "greeting.json", "--input", "n2.text=reader!")
            self.assertIn("Hello, reader!", output)
            self.assertIn("--save-step ID", run("-m", "nanoodle", "run", "--help"))
            keep = block(README.split("### Keep a step")[1], "bash")
            self.assertEqual(keep, commands.splitlines()[1] + " --save-step n2 --out ./review --json")
            report = json.loads(run("-m", "nanoodle", "run", "greeting.json", "--input", "n2.text=reader!",
                                    "--save-step", "n2", "--out", "./review", "--json"))
            self.assertEqual(report["outputs"]["Greeting"], "Hello, reader!")
            self.assertEqual((Path(folder) / report["stepFiles"]["n2"]["text"]).read_text(), "reader!")
            skill = (DOCS / "agent-skills.md").read_text(encoding="utf-8")
            self.assertIn(commands, skill)
            self.assertIn("Hello, Rosa!", run("-m", "nanoodle", "run", "greeting.json",
                                             "--input", "n2.text=Rosa!"))
            help_text = run("-m", "nanoodle", "--help")
            for command in commands.splitlines():
                self.assertIn(command, help_text)
            # Exercise the CLI and callbacks with a graph that needs no invoice.
            self.assertIn("Hello, reader!", run(
                "-m", "nanoodle", "run", "greeting.json", "--input", "n2.text=reader!", "--pay"))
            for name in ("pay_with_print", "pay_with_wallet"):
                example = DOCS.parent / "examples" / "x402" / (name + ".py")
                self.assertIn("Welcome, world!", run(str(example), "greeting.json", "Welcome"))

    def test_invoice_example_ignores_an_existing_account_key(self):
        mock = MockNanoGPT().start()
        self.addCleanup(mock.stop)
        mock.script("POST", "/api/v1/chat/completions", chat_response("A poster"))
        mock.script("POST", "/v1/images/generations",
                    image_response(urls=["https://example.test/poster.png"]))
        code = block(README.split("## No account at all")[1], "python")
        with tempfile.TemporaryDirectory() as folder:
            shutil.copyfile(DOCS.parent / "tests" / "fixtures" / "starter-graph.json",
                            Path(folder) / "noodle-graph.json")
            env = dict(os.environ, NANOGPT_API_KEY="dummy", PYTHONIOENCODING="utf-8",
                       PYTHONPATH=str(Path(nanoodle.__file__).resolve().parents[1]))
            # The snippet only inspects. Route the subsequent run to our local server.
            script = code + f"\nwf.base_url = {mock.base_url!r}\nwf.run()\n"
            printed = subprocess.check_output(
                [sys.executable, "-c", script], cwd=folder, env=env,
                timeout=15, encoding="utf-8",
            )
            self.assertIn("Image", printed)
        self.assertEqual([r.path for r in mock.requests],
                         ["/api/v1/chat/completions", "/v1/images/generations"])
        for request in mock.requests:
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn("x-api-key", request.headers)
            self.assertEqual(request.headers["x-x402"], "true")

    def test_port_table_covers_the_registry_and_distinguishes_network_calls(self):
        seen = []
        group = None
        for line in FORMAT.splitlines():
            if line.startswith("### "):
                group = line[4:]
            if not line.startswith("| `"):
                continue
            key, title, inputs, outputs, fields = line[2:-2].split(" | ")
            kind = key.strip("`")
            seen.append(kind)
            rule = NODE_TYPES[kind]
            self.assertTrue(fields, kind)
            expected = "Model calls" if rule.get("network") else "Local steps"
            self.assertEqual(group, "Custom service" if kind == "endpoint" else expected, kind)
            self.assertEqual(title, rule["title"], kind)
            for name in rule.get("static", ()):
                self.assertIn(name, inputs.split(", "), kind)
            graph = Graph({
                "source": Node("source", "text", {}),
                "step": Node("step", kind, {}),
                "sink": Node("sink", "join", {}),
            }, [], [])
            # Verify the documented inputs, including a later numbered wire.
            for name in [] if inputs == "—" else inputs.split(", "):
                names = [name[:-1], name[:-2] + "3"] if name.endswith("…") else [name]
                for port in names:
                    link = Link("l1", "source", "text", "step", port)
                    self.assertIsNone(wire_issue(graph, link), (kind, port))
            ports = [name for name, _ in rule["outputs"]]
            if kind == "model3d":
                ports.append("model2…")
                link = Link("l2", "step", "model2", "sink", "a")
                self.assertIsNone(wire_issue(graph, link))
            ports.extend(rule.get("extra_source_ports", ()))
            if kind == "vframes":
                ports[0] = "frame1…frame%d" % MAX_FRAMES
            self.assertCountEqual([] if outputs == "—" else outputs.split(", "), ports, kind)
        self.assertCountEqual(seen, NODE_TYPES.keys())
