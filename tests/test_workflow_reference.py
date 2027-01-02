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
from nanoodle.graph import Graph, Link, NETWORK_PORTS, NODE_TYPES, Node, wire_issue
from tests._util import NOT_HERE_YET
from tests.harness import MockNanoGPT, chat_response, image_response

DOCS = Path(__file__).resolve().parents[1] / "docs"
README = (DOCS.parent / "README.md").read_text(encoding="utf-8")
DESIGN = (DOCS / "DESIGN.md").read_text(encoding="utf-8")
FORMAT = (DOCS / "SPEC-format.md").read_text(encoding="utf-8")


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

            commands = block(DESIGN, "bash")
            self.assertIn(commands, README)
            self.assertEqual(commands, 'nanoodle-py inspect greeting.json\n'
                             'nanoodle-py run greeting.json --input "n2.text=reader!"')
            module = commands.replace("nanoodle-py", "python -m nanoodle")   # the same command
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
            self.assertIn(module, skill)
            self.assertIn("Hello, Rosa!", run("-m", "nanoodle", "run", "greeting.json",
                                             "--input", "n2.text=Rosa!"))
            help_text = run("-m", "nanoodle", "--help")
            for command in module.splitlines():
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

    def test_the_loader_accepts_every_input_port_in_the_step_tables(self):
        """test_docs compares our own tables with nodes.json; this reads the ones for people."""
        seen = []
        for line in FORMAT.split("### Local steps")[1].splitlines():
            if not line.startswith("| `"):
                continue
            key, _title, inputs, _outputs, _fields, _needs = line[2:-2].split(" | ")
            kind = key.strip("`")
            if kind in NOT_HERE_YET:
                continue
            seen.append(kind)
            graph = Graph({"source": Node("source", "text", {}), "file": Node("file", "dupload", {}),
                           "picture": Node("picture", "upload", {}), "body": Node("body", "mupload", {}),
                           "clip": Node("clip", "vupload", {}),
                           "voice": Node("voice", "aupload", {}),
                           "model": Node("model", "mupload", {}),
                           "step": Node("step", kind, {})}, [], [])
            for name in [] if inputs == "—" else inputs.split(", "):
                # The first and a later wire of a numbered family such as ref1…
                for port in [name[:-1], name[:-2] + "3"] if name.endswith("…") else [name]:
                    source = ("file", port) if port == "document" else ("source", "text")
                    if kind in ("particles", "animate2d", "transitionimage", "spellforge", "livingworlds") and port in (
                            "image", "background", "image2"):
                        self.assertIn("Connect a picture", wire_issue(graph, Link("l0", *source, "step", port)))
                        source = ("picture", "image")
                    if kind in ("animated", "facerig", "lipsync3d"):
                        source = (("model", "model") if port == "mesh" else
                                  ("voice", "audio") if port == "audio" else ("picture", "image"))
                    if kind in ("skeleton", "localskeleton", "moveset"):
                        self.assertIn("Connect a GLB", wire_issue(graph, Link("l0", *source, "step", port)))
                        source = ("body", "model")
                    if kind == "game" and port in NETWORK_PORTS:
                        self.assertIn("takes only the network output", wire_issue(graph, Link("l0", *source, "step", port)))
                        graph.nodes[port] = Node(port, NETWORK_PORTS[port], {})
                        source = (port, "network")
                    if kind == "transitionvideo":
                        self.assertIn("Connect a video", wire_issue(graph, Link("l0", *source, "step", port)))
                        source = ("clip", "video")
                    self.assertIsNone(wire_issue(graph, Link("l1", *source, "step", port)), (kind, port))
        self.assertCountEqual(seen, NODE_TYPES)
