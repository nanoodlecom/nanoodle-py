"""The docs against the program: schema, codes, step tables, modules, examples, links, commands and packaging.

nanoodle-js checks the text of the shared specs. This file checks that Python does what they
say, and everything about the docs that are Python's own.
"""

import ast
import contextlib
import functools
import importlib.metadata
import io
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import nanoodle
from nanoodle import Workflow, media_from_file
from nanoodle import engine, graph, iodef, requirements
from nanoodle.cli.args import build_parser
from nanoodle.steps import text_field
from tests.harness import MockNanoGPT, chat_response, image_response

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "nanoodle"
STARTER = ROOT / "tests" / "fixtures" / "starter-graph.json"
POSTER = ROOT / "examples" / "agent-skill" / "poster-generator" / "workflows" / "poster.noodle-graph.json"
SHARED = ["docs/SPEC-engine.md", "docs/SPEC-format.md", "docs/SPEC-io.md", "docs/SPEC-motion-diff.md", "docs/SPEC-report.md"]
OWN = ["README.md", "AGENTS.md", "docs/DESIGN.md", "docs/ESTIMATE.md", "docs/agent-skills.md",
       "docs/vector-and-video-workflows.md"]
PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfz0AEYBxVSF+FABJADveWkH6oAAAAAElFTkSuQmCC")


@functools.cache
def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def blocks(text, *languages):
    """The contents of the fenced blocks in these languages."""
    return [body for language, body in re.findall(r"^```(\w+)\n(.*?)\n```", text, re.S | re.M) if language in languages]


GREETING = json.loads(blocks(read("docs/SPEC-format.md"), "json")[0])


def wire(source, port, target, to):
    return {"from": {"node": source, "port": port}, "to": {"node": target, "port": to}}


ASK = {"nodes": [{"id": "t", "type": "text", "fields": {"text": "hi"}},
                 {"id": "a", "type": "llm", "name": "Answer", "fields": {"model": "m1"}}],
       "links": [wire("t", "text", "a", "prompt")]}
GATE = {"nodes": [ASK["nodes"][0],
                  {"id": "d", "type": "decide", "name": "Check",
                   "fields": {"model": "judge", "mode": "yesno", "question": "Kind?", "gate": True}},
                  ASK["nodes"][1]],
        "links": [wire("t", "text", "d", "text"), wire("d", "text", "a", "prompt")]}


# ---- a JSON Schema checker for the keywords that report.schema.json uses ------------

SCHEMA = json.loads(read("docs/report.schema.json"))
KNOWN = {"$schema", "$id", "$ref", "$defs", "title", "description", "type", "const", "enum", "anyOf", "required",
         "properties", "additionalProperties", "items", "pattern", "minimum", "minLength"}
RUN, INSPECT = {"$ref": "#/$defs/run"}, {"$ref": "#/$defs/inspect"}


def is_type(value, name):
    if name in ("number", "integer"):
        return isinstance(value, (int, float) if name == "number" else int) and not isinstance(value, bool)
    return isinstance(value, {"null": type(None), "array": list, "object": dict, "string": str, "boolean": bool}[name])


def violations(value, rule, at="report"):
    unknown = set(rule) - KNOWN
    if unknown:
        raise AssertionError("the checker does not know %s" % unknown)
    if "$ref" in rule:
        return violations(value, SCHEMA["$defs"][rule["$ref"].split("/")[-1]], at)
    types = rule.get("type", [])
    types = [types] if isinstance(types, str) else types
    if types and not any(is_type(value, t) for t in types):
        return ["%s: expected %s, got %.80r" % (at, types, value)]
    out = []
    if "const" in rule and value != rule["const"] or "enum" in rule and value not in rule["enum"]:
        out.append("%s: not allowed: %r" % (at, value))
    if "anyOf" in rule:
        options = [violations(value, one, at) for one in rule["anyOf"]]
        if all(options):
            out.append("%s: fits no option: %s" % (at, options))
    if isinstance(value, str) and (not re.search(rule.get("pattern", ""), value) or len(value) < rule.get("minLength", 0)):
        out.append("%s: wrong text %r" % (at, value))
    if is_type(value, "number") and value < rule.get("minimum", value):
        out.append("%s: too small: %r" % (at, value))
    if isinstance(value, list) and "items" in rule:
        for i, item in enumerate(value):
            out += violations(item, rule["items"], "%s[%d]" % (at, i))
    if isinstance(value, dict):
        out += ["%s: no %r" % (at, key) for key in rule.get("required", ()) if key not in value]
        for key, item in value.items():
            next_rule = rule.get("properties", {}).get(key, rule.get("additionalProperties"))
            if isinstance(next_rule, dict):
                out += violations(item, next_rule, "%s.%s" % (at, key))
    return out


class DocsTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cwd = Path(folder.name)

    def file(self, name, content):
        path = self.cwd / name
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")

    def provider(self):
        server = MockNanoGPT().start()
        self.addCleanup(server.stop)
        return server

    def program(self, *args, **env):
        """A Python program in the temporary folder, without a key, an address or the caller's settings."""
        kept = {k: v for k, v in os.environ.items() if not k.startswith(("NANOGPT_", "NANOODLE_", "PYTHON"))}
        return subprocess.run([sys.executable, *args], cwd=self.cwd, capture_output=True, encoding="utf-8",
                              env={**kept, "PYTHONPATH": str(SOURCE.parent), "PYTHONIOENCODING": "utf-8",
                                   "NANOGPT_BASE_URL": "http://127.0.0.1:9", **env})

    def cli(self, *args, code=0, **env):
        done = self.program("-m", "nanoodle", *args, **env)
        self.assertEqual(done.returncode, code, "%s\n%s" % (args, done.stderr))
        return done.stdout

    def script(self, code, **env):
        self.file("example.py", code)
        done = self.program("example.py", **env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()


# ---- the report ---------------------------------------------------------------------

class ReportTest(DocsTest):
    def fits(self, value, kind):
        self.assertEqual(violations(value, kind), [])

    def test_the_checker_tells_a_good_report_from_a_broken_one(self):
        good = blocks(read("docs/SPEC-report.md"), "json")[0]
        self.fits(json.loads(good), RUN)
        for change, expected in (
                (lambda r: r.pop("costUsd"), "no 'costUsd'"),
                (lambda r: r.update(costExact="yes"), "costExact"),
                (lambda r: r.update(errors=[{"nodeId": "a", "name": "A", "message": "x"}]), "no 'code'"),
                (lambda r: r.update(runError={"code": "ENOENT", "message": "x"}), "runError"),
                (lambda r: r["nodes"]["n1"].update(status="ok"), "nodes.n1.status")):
            report = json.loads(good)
            change(report)
            self.assertIn(expected, "\n".join(violations(report, RUN)))
        self.fits({**json.loads(good), "somethingNew": 1}, RUN)

    def test_the_reports_of_real_runs_fit_the_schema(self):
        server = self.provider()
        server.script("POST", "/api/v1/decisions",
                      {"json": {"answers": {"answer": {"type": "noul", "noul": 0.1}}, "usage": {"cost": 0.002}}})
        server.script("POST", "/api/v1/chat/completions",
                      [chat_response("fine"), {"status": 503, "json": {"error": "busy"}}])
        server.script("POST", "/v1/images/generations", image_response(b64_list=[PNG], cost=0.02))
        no_model = json.loads(json.dumps(ASK))
        del no_model["nodes"][1]["fields"]["model"]
        picture = {"nodes": [{"id": "i", "type": "image", "name": "Poster", "fields": {"model": "m", "prompt": "x"}}],
                   "links": []}
        for name, content in (("greeting", GREETING), ("ask", ASK), ("gate", GATE), ("no-model", no_model),
                              ("broken", "{"), ("picture", picture)):
            self.file(name + ".json", content)

        def check(kind, code, *args):
            report = json.loads(self.cli(*args, "--json", code=code, NANOGPT_API_KEY="test-key",
                                         NANOGPT_BASE_URL=server.base_url))
            self.fits(report, kind)
            return report

        kept = check(RUN, 0, "run", "greeting.json", "--save-step", "n2", "--out", "out")
        self.assertTrue(kept["stepFiles"]["n2"]["text"])
        self.assertEqual(check(RUN, 0, "run", "ask.json")["outputs"], {"Answer": "fine"})
        failed = check(RUN, 1, "run", "ask.json")
        self.assertEqual((failed["runError"]["code"], failed["costExact"]), ("http", False))
        self.assertEqual(check(RUN, 0, "run", "gate.json")["gated"][0]["skipped"], ["a"])
        saved = check(RUN, 0, "run", "picture.json", "--out", "out")["outputs"]["Poster"]
        self.assertTrue((self.cwd / saved["file"]).is_file())
        self.assertTrue(check(RUN, 0, "run", "picture.json")["outputs"]["Poster"]["url"].startswith("data:"))
        sent = len(server.requests)
        self.assertEqual(check(RUN, 1, "run", "no-model.json")["runError"]["code"], "no-model")
        self.assertEqual(check(RUN, 1, "run", "missing.json")["runError"]["code"], "file-not-found")
        self.assertEqual(len(check(INSPECT, 0, "inspect", "gate.json")["nodes"]), 3)
        self.assertEqual(check(INSPECT, 1, "inspect", "broken.json")["runError"]["code"], "invalid-json")
        self.assertEqual(len(server.requests), sent, "a refused run and inspect send nothing")

    def test_every_code_in_the_source_is_in_the_spec(self):
        """Codes stand in ``code=``, in assignments to ``code``, under a "code" key, in a
        LoadWarning, and first in a returned (code, message)."""
        word = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
        # "code" reads that key, and decide-gate never leaves the library.
        found, other = {}, {"code", "decide-gate"}
        for path in SOURCE.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                places = []
                if isinstance(node, ast.keyword) and node.arg == "code":
                    places = [node.value]
                elif isinstance(node, ast.Assign) and "code" in [getattr(t, "attr", getattr(t, "id", None))
                                                                 for t in node.targets]:
                    places = [node.value]
                elif isinstance(node, ast.Dict):
                    places = [v for k, v in zip(node.keys, node.values) if getattr(k, "value", None) == "code"]
                elif isinstance(node, ast.Call) and getattr(node.func, "id", None) == "LoadWarning":
                    places = node.args[1:]
                elif isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple) and path.name == "graph.py":
                    places = node.value.elts[:1]
                for place in places:
                    for item in ast.walk(place):
                        if isinstance(item, ast.Constant) and isinstance(item.value, str) and word.fullmatch(item.value):
                            found.setdefault(item.value, path.name)
        self.assertGreater(len(found), 40, "the search still finds codes")
        self.assertIn("missing-wire-node", found)
        spec = read("docs/SPEC-report.md")
        self.assertEqual({c: f for c, f in found.items() if c not in other and "`%s`" % c not in spec}, {})


# ---- step types ---------------------------------------------------------------------

class StepTypesTest(DocsTest):
    def test_the_step_tables_are_those_of_nodes_json(self):
        shared = json.loads(read("conformance/nodes.json"))
        later = {"circuit", "case", "program"}      # not in this executor yet
        self.assertEqual(set(shared["nodes"]), set(graph.NODE_TYPES) | later)
        self.assertFalse(later & set(graph.NODE_TYPES), "a step that is here now has to leave this list")
        self.assertEqual(shared["maxFrames"], graph.MAX_FRAMES)
        for kind, node in shared["nodes"].items():
            if kind in later:
                continue
            with self.subTest(kind=kind):
                rule = graph.NODE_TYPES[kind]
                ports, fields = set(rule.get("static", ())), set(graph._WIRE_FIELDS.get(kind, ()))
                if kind == "endpoint":      # two fields that Python reads like ports
                    fields |= {"url", "mode"}
                    ports -= {"url", "mode"}
                if kind == "model3d":       # listed there as a port, for a wire from a text step
                    fields.discard("model")
                self.assertEqual(node["title"], rule["title"])
                self.assertEqual(node["runs"], "network" if rule.get("network") else
                                 {"comment": "never", "endpoint": "endpoint"}.get(kind, "local"))
                self.assertEqual(set(node["inputPorts"]) - set(node["unsupportedInputPorts"]), ports)
                # In Python \d takes digits of every script, and $ a line break behind the port.
                self.assertEqual({p.replace(r"\d", "[0-9]").replace("$", r"\Z") for p in node["inputPortFamilies"]},
                                 {p.pattern for p in rule.get("dynamic", ())})
                self.assertEqual([(o["name"], o["type"]) for o in node["outputs"]], rule["outputs"])
                self.assertEqual(set(node["extraOutputPorts"]), set(rule.get("extra_source_ports", ())))
                self.assertEqual(set(node["wireableFields"]) - {"timeoutMs"}, fields)
                if kind in iodef.INPUT_SPECS:       # the others depend on the graph
                    self.assertEqual([(i["field"], i["kind"], bool(i.get("optional"))) for i in node["inputs"]],
                                     [(field, what, optional) for field, _, what, optional, _ in iodef.INPUT_SPECS[kind]])
                self.assertEqual([(s["field"], s["kind"], s.get("default"), s.get("options"), s.get("min"), s.get("max"),
                                   tuple(s["when"]) if "when" in s else None, s.get("always"), s.get("onlySet"),
                                   tuple(s["unlessSet"]) if "unlessSet" in s else None) for s in node["settings"]],
                                 [(field, what, default, options, *map((more[0] if more else {}).get, (
                                     "min", "max", "when", "always", "only_set", "unless_set")))
                                  for field, _, what, default, options, *more in iodef.SETTING_SPECS.get(kind, ())])

    def test_the_example_of_a_new_step_type_is_complete(self):
        code = blocks(read("docs/DESIGN.md").split("## Add a step type")[1], "python")[0]
        tables = {"NODE_TYPES": graph.NODE_TYPES, "_WIRE_FIELDS": graph._WIRE_FIELDS,
                  "SETTING_SPECS": iodef.SETTING_SPECS, "_MEDIA": requirements._MEDIA, "_EXECUTORS": engine._EXECUTORS}
        for table in tables.values():
            patch = mock.patch.dict(table)
            patch.start()
            self.addCleanup(patch.stop)
        exec(code, {**tables, "text_field": text_field})
        data = {"nodes": [ASK["nodes"][0], {"id": "s", "type": "shout", "fields": {}}],
                "links": [wire("t", "text", "s", "text")]}
        self.assertEqual(Workflow.from_dict(data).run()["Shout"], "HI!")
        self.assertEqual(Workflow.from_dict(data).run(settings={"s.mark": "?"})["Shout"], "HI?")
        with self.assertRaises(nanoodle.NanoodleError) as refused:
            Workflow.from_dict({**data, "links": []}).run()
        self.assertEqual((refused.exception.code, refused.exception.node_id), ("missing-input", "s"))


# ---- examples and commands ----------------------------------------------------------

class ExamplesTest(DocsTest):
    def setUp(self):
        super().setUp()
        self.file("greeting.json", GREETING)
        shutil.copy(STARTER, self.cwd / "noodle-graph.json")
        shutil.copy(POSTER, self.cwd / "poster.noodle-graph.json")

    def test_the_program_in_design_prints_what_it_says(self):
        design = read("docs/DESIGN.md")
        self.assertEqual(self.script(blocks(design, "python")[0]), blocks(design, "text")[0])

    def test_the_estimate_example(self):
        text = read("docs/ESTIMATE.md")
        self.assertEqual(self.script(blocks(text, "python")[0]), re.search(r"it prints `([^`]+)`", text)[1])

    def test_every_other_python_example_runs(self):
        """The snippets that stand in the middle of a program get what they assume."""
        server = self.provider()
        server.script("POST", "/api/v1/chat/completions", chat_response("A harbor", cost_usd=0.001))
        server.script("POST", "/v1/images/generations", image_response(b64_list=[PNG], cost=0.02))
        pictures = Workflow.from_dict({"nodes": [
            {"id": "p", "type": "upload", "name": "Image", "fields": {"optional": True}},
            {"id": "d", "type": "dupload", "name": "Document", "fields": {"optional": True}}]})
        starter = Workflow.load(str(STARTER), api_key="test-key", base_url=server.base_url)
        (self.cwd / "photo.jpg").write_bytes(nanoodle.MediaRef("data:image/png;base64," + PNG).bytes())
        (self.cwd / "report.pdf").write_bytes(b"%PDF-1.7")
        link = json.loads((ROOT / "tests/fixtures/share/g-starter.json").read_text(encoding="utf-8"))
        link = next(v for v in link.values() if isinstance(v, str) and "#g=" in v)
        readme = read("README.md")
        python = blocks(readme, "python")
        self.assertEqual(len(python), 6, "a new example needs a place here")
        quickstart, stranger, interface, media, progress, _invoice = python     # test_workflow_reference pays that one
        save = blocks(read("docs/DESIGN.md"), "python")[1]
        self.assertEqual(self.script(quickstart), "Hello, reader!")
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(self.cwd)
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            names = {"link": link}
            exec(stranger, names)
            self.assertEqual([o.key for o in names["wf"].outputs], ["Image"])
            exec(interface, {"wf": starter})
            for comment in re.findall(r'key="([^"]+)"', interface):
                self.assertIn(comment, [s.key for s in (*starter.inputs, *starter.outputs, *starter.settings)])
            exec(media, {"wf": pictures, "raw_bytes": (self.cwd / "photo.jpg").read_bytes()})
            self.assertEqual(server.requests, [])
            exec(progress, {"wf": starter})
            self.assertIn("node-done Image", printed.getvalue())
            self.assertEqual(server.requests[-1].json["model"], "flux-dev")
            result = pictures.run({"Image": media_from_file("photo.jpg")})
            exec(save, {"wf": pictures, "result": result, "MediaRef": nanoodle.MediaRef})
        os.chdir(before)
        self.assertEqual(len(list(self.cwd.glob("p.*"))), 1)

    def commands(self, doc):
        for block in blocks(read(doc), "sh", "bash"):
            for line in block.replace("\\\n", " ").splitlines():
                words = shlex.split(line, comments=True)
                if words[:1] == ["nanoodle-py"]:
                    yield words[1:]
                elif words[:3] == ["python", "-m", "nanoodle"]:
                    yield words[3:]

    def test_every_documented_command_is_one_the_program_takes(self):
        seen = 0
        for doc in OWN:
            for args in self.commands(doc):
                if args[0].startswith("--"):
                    continue
                seen += 1
                with self.subTest(doc=doc, args=args):
                    build_parser().parse_args(args)     # wrong usage raises SystemExit
        self.assertGreater(seen, 20)

    def test_the_free_commands_run(self):
        done = 0
        for doc in ("AGENTS.md", "README.md", "docs/DESIGN.md"):
            for args in self.commands(doc):
                if args[0] == "inspect" and (self.cwd / args[1]).is_file() or args[1:2] == ["greeting.json"] \
                        or args[0].startswith("--"):
                    printed = self.cli(*args)
                    done += 1
                    if args[0] == "run":
                        self.assertIn("Hello, reader!" if "--input" in args else "Hello, world!", printed)
        self.assertGreater(done, 10)

    def test_changing_the_language_is_changing_the_command(self):
        lines = next(b for b in blocks(read("README.md"), "sh") if "nanoodle-rs" in b).splitlines()
        self.assertEqual([line.split(" run ")[0].strip() for line in lines], ["nanoodle-py", "npx nanoodle", "nanoodle-rs"])
        self.assertEqual(len({line.split(" run ")[1] for line in lines}), 1)

    def test_flags_in_the_spec_and_in_help_are_the_same(self):
        def flags(text):
            return set(re.findall(r"--[a-z][a-z-]+", text))
        shown = flags(self.cli("--help"))
        documented = flags(read("docs/SPEC-report.md").split("## Commands")[1].split("## Exit codes")[0]) - {"--flag"}
        self.assertEqual(documented - shown, set())
        self.assertEqual(shown - documented, {"--pay", "--timeout"})    # under "Known differences"


# ---- where things are ---------------------------------------------------------------

def anchors(text):
    """GitHub's anchors for the headings."""
    found = set()
    for heading in re.findall(r"^#{1,6} (.+)$", re.sub(r"```.*?```", "", text, flags=re.S), re.M):
        heading = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).lower()
        name = base = re.sub(r"\s", "-", re.sub(r"[^\w\s-]", "", heading).strip())
        count = 0
        while name in found:
            count += 1
            name = "%s-%d" % (base, count)
        found.add(name)
    return found


def links(doc):
    return re.findall(r"\]\(([^)\s]+)\)", re.sub(r"```.*?```", "", read(doc), flags=re.S))


def shipped():
    """Repo path -> path in the installed package, for the docs that pyproject.toml ships."""
    tool = tomllib.loads(read("pyproject.toml"))["tool"]["setuptools"]
    found = {}
    for package in tool["packages"]:
        folder = tool["package-dir"].get(package)
        if folder:
            for pattern in tool["package-data"][package]:
                for path in (ROOT / folder).glob(pattern) if ".." not in pattern else [ROOT / folder / pattern]:
                    name = posixpath.normpath(posixpath.join(folder, os.path.relpath(path, ROOT / folder).replace(os.sep, "/")))
                    inside = posixpath.join(*package.split("."), os.path.relpath(path, ROOT / folder).replace(os.sep, "/"))
                    found[name] = posixpath.normpath(inside)
    return found


class PlacesTest(DocsTest):
    def test_links_lead_somewhere(self):
        bad = []
        for doc in [*SHARED, *OWN, "conformance/README.md", "examples/x402/README.md"]:
            for target in links(doc):
                own = re.sub(r"^https://github\.com/nanoodlecom/nanoodle-py/(?:blob|tree)/main/", "/", target)
                own = re.sub(r"^https://github\.com/nanoodlecom/nanoodle-py(?=#)", "/README.md", own)
                own = re.sub(r"^https://raw\.githubusercontent\.com/nanoodlecom/nanoodle-py/main/", "/", own)
                if re.match(r"[a-z]+:", own):
                    continue
                path, _, anchor = own.partition("#")
                file = path[1:] if path.startswith("/") else posixpath.normpath(
                    posixpath.join(posixpath.dirname(doc), path)) if path else doc
                if not (ROOT / file).exists():
                    bad.append("%s: %s" % (doc, target))
                elif anchor and anchor != "readme" and anchor not in anchors(read(file)):
                    bad.append("%s: no such heading %s" % (doc, target))
        self.assertEqual(bad, [])

    def test_the_readme_has_no_relative_link_because_pypi_shows_it_too(self):
        self.assertEqual([t for t in links("README.md") if not re.match(r"https://|#", t)], [])

    def test_the_package_has_the_docs_and_their_links_work_there(self):
        found = shipped()
        for path in [*SHARED, *OWN[1:], "docs/report.schema.json", "conformance/README.md", "conformance/nodes.json"]:
            self.assertEqual(found.get(path), "nanoodle/" + path)
        self.assertFalse([p for p in found if "history" in p])
        for doc in [*SHARED, *OWN[1:]]:
            for target in links(doc):
                if not re.match(r"[a-z]+:|#", target):
                    file = posixpath.normpath(posixpath.join(posixpath.dirname(doc), target.split("#")[0]))
                    self.assertIn(file, found, "%s: %s" % (doc, target))

    def test_an_installed_wheel_has_them(self):
        """A build leaves metadata in src/ as well, so look for the installation that has the modules."""
        for found in importlib.metadata.distributions(name="nanoodle"):
            files = {str(f).replace(os.sep, "/") for f in found.files or ()}
            if found.version == nanoodle.__version__ and "nanoodle/workflow.py" in files:
                self.assertEqual(set(shipped().values()) - files, set())
                return
        self.skipTest("this version is not installed from a wheel")

    def test_help_names_the_folder(self):
        folder = re.search(r"^Docs: (.+?) and https://", self.cli("--help"), re.M)[1]
        self.assertTrue((Path(folder) / "SPEC-report.md").is_file(), folder)

    def test_agents_md(self):
        text = read("AGENTS.md")
        self.assertLessEqual(len(text.splitlines()), 120)
        self.assertEqual(read("CLAUDE.md").strip(), "@AGENTS.md")
        for path in re.findall(r"`((?:src|docs|tests|scripts|conformance)/[\w./-]+)`", text):
            self.assertTrue((ROOT / path).exists(), path)

    def test_the_documented_kit_command_tests_this_checkout(self):
        """The kit runs elsewhere, and makes only words with a slash or a dot absolute. With
        PYTHONPATH=src it would test whichever nanoodle is installed."""
        for doc in ("AGENTS.md", "docs/DESIGN.md"):
            found = re.findall(r'--cmd "PYTHONPATH=(\S+) python', read(doc))
            self.assertEqual(set(found), {"./src"}, doc)

    def test_design_names_every_module(self):
        listed = re.findall(r"`((?:cli/)?\w+\.py)`", read("docs/DESIGN.md").split("## Modules")[1].split("\n## ")[0])
        self.assertCountEqual(listed, [p.relative_to(SOURCE).as_posix() for p in SOURCE.rglob("*.py")])

    def test_what_the_website_reads_is_in_the_readme(self):
        """scripts/gen-llms-full.mjs and check-llms-full.mjs of nanoodlecom/nanoodle."""
        readme = read("README.md")
        for heading in ("At a glance", "Install", "Quickstart (library)", "CLI", "Supported nodes"):
            self.assertIn("\n## %s\n" % heading, readme)
        table = re.search(r"^\| runs \| node types \|\n\|[-|]+\|\n((?:\|[^\n]+\|\n)+)", readme, re.M)[1]
        self.assertEqual(len(table.splitlines()), 3)
        named = set(re.findall(r"[a-z][a-z0-9-]*", re.sub(r"\([^)]*\)", "", "".join(
            row.split("|")[2] for row in table.splitlines()))))
        # upload stands for all three. The editor has no depthshift.
        self.assertEqual(named, set(graph.NODE_TYPES) - {"aupload", "vupload", "depthshift"})
        for anchor in ("install", "render-a-3d-model-locally", "make-a-sprite-animation"):
            self.assertIn(anchor, anchors(readme))


if __name__ == "__main__":
    unittest.main()
