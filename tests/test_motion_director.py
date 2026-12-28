"""Motion director in the Python API. All requests stay on the loopback mock."""

import unittest

from nanoodle import NanoodleError, RunError, Workflow
from nanoodle.motion_plan import read_plan, write_plan
from tests.harness import MockNanoGPT, chat_response


def graph(**fields):
    return {"nodes": [{"id": "d", "type": "motiondirector",
                       "fields": {"prompt": "circle", "model": "chat", **fields}}], "links": []}


def wire(port):
    return {"from": {"node": "s", "port": "text"}, "to": {"node": "d", "port": port}}


CHANGE = '''--- a/motion.json
+++ b/motion.json
@@ -2 +2 @@
-  "path": "drift",
+  "path": "orbit",'''


class PlanTest(unittest.TestCase):
    def test_canonical_json(self):
        raw = '{"effect":"stars","path":"custom","points":[[-0.0,5e1,0.000001],[50,1e-7,4.3]],"x":0,"x":33.5}'
        plan = read_plan("\ufeff```JSON\n" + raw + "\n```  ")
        self.assertEqual(write_plan(plan), '''{
  "path": "custom",
  "x": 33.5,
  "y": 50,
  "size": 42,
  "travel": 18,
  "tilt": 0,
  "cycles": 1,
  "trail": 0,
  "effect": "stars",
  "points": [
    [
      0,
      50,
      0.000001
    ],
    [
      50,
      1e-7,
      4.3
    ]
  ]
}''')
        self.assertEqual(plan, read_plan(write_plan(plan)))
        self.assertEqual(read_plan("  FIGURE8  "), read_plan({"path": "figure8"}))
        self.assertEqual(read_plan(), read_plan(" \t"))

    def test_invalid_values_are_never_defaulted(self):
        for value, reason in [
                ({"x": False}, "Set x"), ({"cycles": 2.5}, "a whole number"),
                ({"points": [[0, 0, 0]]}, "Only a custom path"),
                ({"path": "custom", "points": [[0, 0, 0], [100, 50, 0]]}, "increase time"),
                ({"path": "custom", "points": [[0, 0, 0], [1, True, 0]]}, "increase time"),
                ('{"x":NaN}', "valid JSON"), ('{"x":1e500}', "Set x"), ('{"x":' + "9" * 5000 + "}", "Set x"),
                ("🌙" * 8192, "valid JSON"), ("🌙" * 8192 + "a", "too long")]:
            with self.subTest(reason=reason), self.assertRaisesRegex(NanoodleError, reason) as caught:
                read_plan(value)
            self.assertEqual(caught.exception.code, "invalid-setting")


class DirectorTest(unittest.TestCase):
    def setUp(self):
        self.server = MockNanoGPT().start()
        self.addCleanup(self.server.stop)

    def workflow(self, data, answer=CHANGE):
        self.server.script("POST", "/api/v1/chat/completions", chat_response(answer, cost_usd=0.07))
        return Workflow.from_dict(data, api_key="mock", base_url=self.server.base_url)

    def test_one_text_request_edits_only_the_plan(self):
        data = graph(plan={"trail": 1}, model=" models/gemini-demo ", temperature=1, maxTokens=8,
                     reasoningEffort="high", prompt="  circle  ")
        wf = self.workflow(data)
        self.assertEqual(next(s.default for s in wf.settings if s.field == "plan"), '{"trail":1}')
        result = wf.run()
        self.assertEqual(result.nodes["d"].out, {"text": write_plan(read_plan({"trail": 1, "path": "orbit"}))})
        self.assertEqual(result.cost_usd, 0.07)
        self.assertEqual(data["nodes"][0]["fields"]["plan"], {"trail": 1})
        request, = self.server.requests
        system, user = request.json["messages"]
        self.assertEqual(request.json, {"model": "models/gemini-demo", "temperature": 0, "messages": [system, user]})
        self.assertEqual(system["role"], "system")
        self.assertIn("Edit only motion.json", system["content"])
        initial = write_plan(read_plan({"trail": 1}))
        self.assertEqual(user, {"role": "user", "content": system["content"] + "\ncircle\nFile: motion.json\nContent:\n"
                                + initial})

    def test_paid_bad_edits_have_no_repair_or_fallback(self):
        for reply, message in [
                ("nothing", "no diff"), (CHANGE.replace("orbit", "drift"), "did not change"),
                (CHANGE.replace("orbit", "unknown"), "Choose drift"),
                (CHANGE.replace('"orbit"', '"orbit", "path": "still"'), "repeated"),
                (CHANGE.replace('"path": "orbit"', '"path":'), "invalid JSON"),
                (CHANGE.replace('"path": "orbit",', ''), "removed"),
                (CHANGE.replace("motion.json", "other.json"), "motion.json alone")]:
            with self.subTest(message=message):
                self.server.reset()
                with self.assertRaises(RunError) as failure:
                    self.workflow(graph(), reply).run()
                run = failure.exception.result.nodes["d"]
                self.assertEqual(len(self.server.requests), 1)
                self.assertEqual(run.cost_usd, 0.07)
                self.assertEqual(run.code, "empty-result")
                self.assertIn(message, run.error)

    def test_a_known_bad_wire_stops_even_an_earlier_paid_step(self):
        for port, text, code in [("plan", '{"x":true}', "invalid-setting"),
                                 ("prompt", "floatDaTa:image/webp;base64,AA", "invalid-input"),
                                 ("model", "nameBlob:abc", "invalid-setting")]:
            with self.subTest(port=port):
                data = graph()
                data["nodes"][:0] = [{"id": "a", "type": "llm", "fields": {"model": "chat", "prompt": "write"}},
                                     {"id": "s", "type": "text", "fields": {"text": text}}]
                data["links"].append(wire(port))
                with self.assertRaises(NanoodleError) as caught:
                    self.workflow(data).run()
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(self.server.requests, [])

    def test_a_file_discovered_during_the_run_never_reaches_the_director(self):
        data = graph()
        data["nodes"].append({"id": "s", "type": "llm", "fields": {"model": "chat", "prompt": "write"}})
        data["links"].append(wire("prompt"))
        with self.assertRaises(RunError) as caught:
            self.workflow(data, "go data:image/png;base64,AA").run()
        self.assertEqual(caught.exception.result.nodes["d"].code, "invalid-input")
        self.assertEqual(len(self.server.requests), 1)

    def test_estimate_counts_utf16_and_unknown_wires(self):
        catalog = {"chat": [{"id": "chat", "pricing": {"prompt": 1, "completion": 2}}]}
        for source, units in [({"type": "text", "fields": {"text": "A🌙🌙🌙"}}, 7),
                              ({"type": "llm", "fields": {"model": "chat", "prompt": "write"}}, len("<wired prompt>"))]:
            with self.subTest(source=source["type"]):
                data = graph(plan={"trail": 1})
                data["nodes"].append({"id": "s", **source})
                data["links"].append(wire("prompt"))
                estimate = self.workflow(data).estimate(catalog)
                step = next(item for item in estimate.items if item["node_id"] == "d")
                n = (units + len('{"trail":1}') + 2) // 4
                self.assertAlmostEqual(step["usd"], (950 + n + 2 * 500) / 1e6)
                self.assertFalse(step["exact"])
                self.assertEqual(self.server.requests, [])
