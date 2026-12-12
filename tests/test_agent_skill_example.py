"""Guards examples/agent-skill/poster-generator against engine renames: its SKILL.md
documents --input "Idea=..." and output key Poster (saved as Poster.<ext> by MIME).
The CLI replay uses two local responses and a temporary copy of the skill."""

import base64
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
from tests import FIXTURES
from tests.harness import MockNanoGPT, chat_response, image_response

WORKFLOW = os.path.join(
    os.path.dirname(os.path.dirname(FIXTURES)),  # repo root (tests/fixtures -> repo)
    "examples", "agent-skill", "poster-generator", "workflows", "poster.noodle-graph.json")


class AgentSkillExampleTest(unittest.TestCase):
    def test_poster_generator_derives_idea_input_and_poster_output(self):
        wf = Workflow.load(WORKFLOW, api_key="unused")
        self.assertEqual(
            [s.key for s in wf.inputs if not s.optional], ["Idea"],
            "required input keys must match SKILL.md's --input flag")
        self.assertEqual(
            [o.key for o in wf.outputs], ["Poster"],
            "output keys must match SKILL.md's documented Poster.<ext>")
        # Optional LLM system field is a useful advanced --input; keep it exposed.
        opt = [s for s in wf.inputs if s.key == "System prompt"]
        self.assertEqual(len(opt), 1)
        self.assertTrue(opt[0].optional)
        self.assertEqual(wf.warnings, [])

    def test_copied_skill_runs_and_saves_the_documented_file(self):
        server = MockNanoGPT().start()
        self.addCleanup(server.stop)
        png = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
               "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
        server.script("POST", "/api/v1/chat/completions",
                      chat_response("A vivid poster", cost_usd=0.0012))
        server.script("POST", "/v1/images/generations",
                      image_response(b64_list=[png], cost=0.02))
        with tempfile.TemporaryDirectory() as folder:
            cwd = Path(folder)
            shutil.copytree(Path(WORKFLOW).parents[1], cwd, dirs_exist_ok=True)
            graph = "workflows/poster.noodle-graph.json"
            idea = "a paper dragon above a rainy market"
            command = f'python -m nanoodle run {graph} --input "Idea={idea}" --out ./poster-out --json'
            for path in (cwd / "SKILL.md", Path(__file__).parents[1] / "docs" / "agent-skills.md"):
                text = path.read_text(encoding="utf-8").replace("\\\n  ", "")
                self.assertIn("python -m nanoodle inspect " + graph, text)
                self.assertIn(command, text)
                self.assertIn("outputs.Poster.file", text)
            env = dict(os.environ, NANOGPT_API_KEY="test-key", PYTHONIOENCODING="utf-8",
                       PYTHONPATH=str(Path(nanoodle.__file__).resolve().parents[1]))
            result = json.loads(subprocess.check_output([
                sys.executable, "-m", "nanoodle", "run", graph, "--input", "Idea=" + idea,
                "--out", "./poster-out", "--json", "--base-url", server.base_url,
            ], cwd=cwd, env=env, timeout=15, encoding="utf-8"))
            self.assertEqual(result["errors"], [])
            self.assertTrue(result["costExact"])
            self.assertAlmostEqual(result["costUsd"], 0.0212)
            self.assertEqual(server.requests[0].json["messages"][-1]["content"], idea)
            self.assertEqual(server.requests[1].json["prompt"], "A vivid poster")
            saved = Path(result["outputs"]["Poster"]["file"])
            self.assertEqual(saved, Path("poster-out/Poster.png"))
            self.assertEqual((cwd / saved).read_bytes(), base64.b64decode(png))


if __name__ == "__main__":
    unittest.main()
