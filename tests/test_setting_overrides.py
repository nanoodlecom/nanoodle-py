"""Setting overrides are checked before the first paid request.

A runner reads each setting its own way: a switch is on only for True or "true",
a Decide mode it does not know falls back to "pick", and a number it cannot read
is dropped (seed, variations) or fails only when its step starts (temperature).
So a typo in --set either became a different paid run or failed after earlier
steps had already been billed. These tests pin the checks in Workflow.run.
"""

import unittest

from tests._util import MockedTest
from tests.harness import chat_response, image_response
from tests.test_cli import PNG_B64, run_cli
from tests.test_decide import decision, gate_graph

from nanoodle import NanoodleError

WRITER_THEN_IMAGE = {
    "nodes": [
        {"id": "t", "type": "text", "fields": {"text": "a red square"}},
        {"id": "w", "type": "llm", "name": "Writer", "fields": {"model": "gpt-x"}},
        {"id": "i", "type": "image", "name": "Poster", "fields": {"model": "flux-dev"}},
    ],
    "links": [
        {"id": "l1", "from": {"node": "t", "port": "text"}, "to": {"node": "w", "port": "prompt"}},
        {"id": "l2", "from": {"node": "w", "port": "text"}, "to": {"node": "i", "port": "prompt"}},
    ],
}


class SettingOverridesTest(MockedTest):
    def setUp(self):
        super().setUp()
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("a poem", cost_usd=0.01))
        self.mock.script("POST", "/v1/images/generations", image_response([PNG_B64], cost=0.04))

    def assert_refused_before_any_request(self, graph, settings, message):
        with self.assertRaisesRegex(NanoodleError, message):
            self.wf_dict(graph).run(settings=settings)
        self.assertEqual(self.mock.requests, [])

    def test_a_gate_switch_written_as_true_yes_or_1_still_closes_the_gate(self):
        for spelling in ("True", "TRUE", "yes", "1", "on", True):
            with self.subTest(gate=spelling):
                self.mock.reset()
                self.mock.script("POST", "/api/v1/decisions",
                                 decision({"type": "noul", "noul": 0.1}, 0.000001))
                result = self.wf_dict(gate_graph(gate=False)).run(settings={"g.gate": spelling})
                self.assertEqual(result.nodes["g"].status, "gated")
                self.assertEqual(result.nodes["l"].status, "skipped")
                # the step behind the gate was never paid for
                self.assertEqual(self.mock.requests_to("/api/v1/chat/completions"), [])

    def test_a_gate_switch_written_as_false_opens_the_gate(self):
        self.mock.script("POST", "/api/v1/decisions", decision({"type": "noul", "noul": 0.1}, 0.000001))
        result = self.wf_dict(gate_graph(gate=True)).run(settings={"g.gate": "False"})
        self.assertEqual(result.nodes["l"].status, "done")

    def test_an_unreadable_switch_is_refused(self):
        self.assert_refused_before_any_request(gate_graph(gate=False), {"g.gate": "maybe"},
                                               "setting 'g.gate' is a switch")

    def test_a_misspelled_decide_mode_is_refused_instead_of_becoming_pick(self):
        self.assert_refused_before_any_request(
            gate_graph(gate=True), {"g.mode": "yes/no"},
            r"invalid choice 'yes/no' for setting g\.mode — options: pick, choose, score, yesno")

    def test_a_choice_in_another_case_uses_the_listed_spelling(self):
        result = self.wf_dict(WRITER_THEN_IMAGE).run(settings={"w.format": "json"})
        self.assertEqual(result.nodes["w"].status, "done")
        body = self.mock.requests_to("/api/v1/chat/completions")[0].json
        self.assertEqual(body["response_format"], {"type": "json_object"})

    def test_numbers_that_cannot_be_read_are_refused_before_the_writer_is_billed(self):
        for key, value in (("i.seed", "abc"), ("i.variations", "two"), ("w.temperature", "hot"),
                           ("w.maxTokens", "nan"), ("i.variations", "inf"), ("i.seed", True)):
            with self.subTest(key=key, value=value):
                self.mock.reset()
                self.assert_refused_before_any_request(WRITER_THEN_IMAGE, {key: value},
                                                       "setting %r expects a number" % key)

    def test_numbers_outside_the_listed_range_are_refused(self):
        graph = {"nodes": [{"id": "v", "type": "vupload", "fields": {}},
                           {"id": "f", "type": "vframes", "fields": {"frames": "2"}}],
                 "links": [{"id": "l1", "from": {"node": "v", "port": "video"},
                            "to": {"node": "f", "port": "video"}}]}
        with self.assertRaisesRegex(NanoodleError, "setting 'f.frames' must be at least 1"):
            self.wf_dict(graph).run({"Video": "data:video/mp4;base64,AAAA"},
                                    settings={"f.frames": "0"})

    def test_ordinary_values_still_reach_the_request(self):
        result = self.wf_dict(WRITER_THEN_IMAGE).run(settings={
            "i.seed": " 42 ", "i.variations": 1, "w.temperature": "0.2", "w.maxTokens": "",
            # model-dependent choices pass through as typed
            "i.size": "2k", "w.reasoningEffort": "minimal"})
        self.assertEqual(result.nodes["i"].status, "done")
        image = self.mock.requests_to("/v1/images/generations")[0].json
        self.assertEqual((image["seed"], image["size"]), (42, "2k"))
        chat = self.mock.requests_to("/api/v1/chat/completions")[0].json
        self.assertEqual((chat["temperature"], chat["reasoning_effort"]), (0.2, "minimal"))

    def test_a_structured_value_is_refused(self):
        self.assert_refused_before_any_request(WRITER_THEN_IMAGE, {"i.size": ["2k"]},
                                               "setting 'i.size' expects a single value")

    def test_inspect_lists_the_values_a_fixed_choice_or_switch_accepts(self):
        import json
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "g.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(gate_graph(), f)
            code, out, _ = run_cli(["inspect", path])
        self.assertEqual(code, 0)
        lines = {line.split()[0]: line for line in out.splitlines() if line.startswith("  g.")}
        self.assertIn("options=pick|choose|score|yesno", lines["g.mode"])
        self.assertIn("options=true|false", lines["g.gate"])
        self.assertNotIn("options=", lines["g.model"])

    def test_cli_set_typo_exits_before_any_request(self):
        import json
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "g.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(WRITER_THEN_IMAGE, f)
            code, out, err = run_cli(["run", path, "--api-key", "k", "--base-url", self.mock.base_url,
                                      "--set", "i.seed=4two", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["costUsd"], 0.0)
        self.assertIn("setting 'i.seed' expects a number", err)
        self.assertEqual(self.mock.requests, [])


if __name__ == "__main__":
    unittest.main()
