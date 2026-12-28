"""Directing transitions through the Python API with only a loopback provider."""

import json
import unittest

from nanoodle import NanoodleError, RunError, Workflow, estimate_graph_cost
from nanoodle.cli.report import inspect_report
from nanoodle.estimate import node_unit_usd
from nanoodle.motion_director import check_director
from tests.harness import MockNanoGPT, chat_response

INVALID_TARGETS = (None, "", " \t\n", "\ufeff", False, True, 0, 1, [], ["inktransition"], {}, "ink-transition")
CATALOG = {"chat": [{"id": "test-chat", "pricing": {"prompt": 1, "completion": 2}}]}


def step(name, kind, **fields):
    if kind == "motiondirector":
        fields = {"prompt": "Change the motion", "model": "test-chat", **fields}
    return {"id": name, "type": kind, "fields": fields}


def through(source, target, port="plan", output="text"):
    return {"nodes": [source, target], "links": [
        {"from": {"node": source["id"], "port": output}, "to": {"node": target["id"], "port": port}}]}


SCATTER = '''--- a/motion.json
+++ b/motion.json
@@ -2 +2 @@
-  "scatter": 83,
+  "scatter": 34.5,'''
DIRECTION = '''--- a/motion.json
+++ b/motion.json
@@ -3 +3 @@
-  "direction": "right",
+  "direction": "up",'''


class TransitionInterfaceTest(unittest.TestCase):
    def test_animate_controls_are_hidden_only_when_all_plan_writers_supply_them(self):
        film = step("f", "animate2d", plan={"size": 84})
        controls = {"path", "size", "travel"}
        director = step("d", "motiondirector")
        paths = step("paths", "choice", options="  Orbit \n\nSTILL\r\n")
        mixed = step("mixed", "choice", options='drift\n{"size":42}')
        text = step("text", "text", text="bounce")
        for sources, shown in (([], controls), ([text], controls), ([mixed], controls), ([director], set()),
                               ([paths], {"size", "travel"}), ([paths, director], {"size", "travel"}),
                               ([director, mixed], controls), ([step("blank", "choice", options=" ")], controls)):
            data = {"nodes": [film, *sources], "links": [through(n, film)["links"][0] for n in sources]}
            with self.subTest(sources=[n["id"] for n in sources]):
                wf = Workflow.from_dict(data)
                self.assertEqual({s.field for s in wf.settings if s.node_id == "f"} & controls, shown)
        wf = Workflow.from_dict({"nodes": [film]})
        settings = {s.field: s for s in wf.settings}
        for field, saved, low, high in (("size", "42", 1, 100), ("travel", "18", 0, 45)):
            spec = settings[field]
            self.assertEqual((spec.kind, spec.default, spec.min, spec.max), ("number", saved, low, high))
            wired = Workflow.from_dict(through(text, film, field))
            self.assertNotIn(field, {s.field for s in wired.settings if s.node_id == "f"})
        self.assertEqual(wf.estimate().items, [])

    def test_invalid_targets_stay_visible_and_never_receive_a_quote(self):
        for target in INVALID_TARGETS:
            with self.subTest(target=target):
                director = step("d", "motiondirector", target=target)
                data = {"nodes": [director]}
                wf = Workflow.from_dict(data)
                setting = next(s for s in inspect_report(wf)["settings"] if s["key"] == "d.target")
                self.assertEqual(setting["def"], target)
                with self.assertRaisesRegex(NanoodleError, "Choose Animate 2D"):
                    check_director(director["fields"], lambda field: False)
                for quote in (wf.estimate, lambda: wf.estimate(CATALOG, strict=True),
                              lambda: estimate_graph_cost(data, CATALOG), lambda: node_unit_usd(director)):
                    with self.assertRaisesRegex(NanoodleError, "Choose Animate 2D") as caught:
                        quote()
                    self.assertEqual((caught.exception.code, caught.exception.node_id), ("invalid-setting", "d"))

    def test_only_an_omitted_target_uses_the_default_for_estimates(self):
        director = step("d", "motiondirector")
        default = node_unit_usd(director, CATALOG)
        self.assertGreater(default, 0)
        for target in (" Animate2D ", " PARTICLEMORPH", "inkTransition\t"):
            with self.subTest(target=target):
                node = step("d", "motiondirector", target=target)
                self.assertEqual(estimate_graph_cost({"nodes": [node]}, CATALOG).usd, default)

    def test_text_plans_and_default_target(self):
        data = {"nodes": [step("d", "motiondirector"), step("p", "particlemorph", plan={"scatter": 74}),
                          step("i", "inktransition", plan={"direction": "center"})]}
        wf = Workflow.from_dict(data)
        settings = {s.key: s for s in wf.settings}
        self.assertEqual(settings["d.target"].default, "animate2d")
        self.assertEqual(settings["d.target"].options, ["animate2d", "particlemorph", "inktransition"])
        self.assertEqual(settings["p.plan"].default, '{"scatter":74}')
        self.assertEqual(settings["i.plan"].default, '{"direction":"center"}')
        self.assertEqual(settings["p.effect"].options, ["particlemorph", "inktransition"])
        self.assertEqual(settings["i.effect"].default, "inktransition")
        self.assertEqual(settings["i.seed"].default, "42")
        self.assertEqual(settings["p.scatter"].default, "83")
        self.assertEqual(settings["i.direction"].default, "right")
        self.assertEqual(data["nodes"][1]["fields"]["plan"], {"scatter": 74})
        self.assertEqual([item["type"] for item in wf.estimate().items], ["motiondirector"])

    def test_an_optional_second_upload_still_leaves_an_end_word(self):
        for optional in (False, True):
            data = through(step("pic", "upload", optional=optional), step("p", "particlemorph"), "image2", "image")
            settings = {s.key: s for s in Workflow.from_dict(data).settings}
            self.assertEqual("p.word" in settings, optional)
            fit = settings["p.morphFit"]
            self.assertEqual((fit.default, fit.options), ("original", ["auto", "original"]))
        data = through(step("title", "text", text="LIFE"), step("p", "particlemorph"), "word")
        self.assertNotIn("p.morphFit", [s.key for s in Workflow.from_dict(data).settings])
        self.assertNotIn("p.word", [s.key for s in Workflow.from_dict(data).settings])

    def test_a_missing_picture_source_does_not_hide_the_end_word_on_inspect(self):
        data = through(step("pic", "upload"), step("p", "particlemorph"), "image2", "image")
        del data["nodes"][0]
        wf = Workflow.from_dict(data)
        self.assertIn("p.word", [s.key for s in wf.settings])
        with self.assertRaises(NanoodleError) as caught:
            wf.run()
        self.assertEqual(caught.exception.code, "missing-wire-node")

    def test_the_second_picture_and_wired_settings_have_distinct_types(self):
        for kind in ("particlemorph", "inktransition"):
            with self.subTest(kind=kind):
                film = step("film", kind)
                text = step("words", "text", text="{}")
                image = step("art", "upload")
                for data, expected in [(through(text, film, "image2"), "Connect a picture"),
                                       (through(image, film, "plan", "image"), "Connect a text output")]:
                    wf = Workflow.from_dict(data)
                    with self.assertRaisesRegex(NanoodleError, expected) as caught:
                        wf.run()
                    self.assertEqual(caught.exception.code, "invalid-target-port")


class TransitionDirectorTest(unittest.TestCase):
    def setUp(self):
        self.server = MockNanoGPT().start()
        self.addCleanup(self.server.stop)

    def workflow(self, data, *answers):
        self.server.script("POST", "/api/v1/chat/completions", [chat_response(a, cost_usd=.03) for a in answers])
        return Workflow.from_dict(data, api_key="test-key", base_url=self.server.base_url)

    def test_bad_morph_fit_stops_the_model_drawing_the_second_picture(self):
        image = step("i", "image", model="art", prompt="cloud")
        for wired in (False, True):
            data = through(image, step("f", "particlemorph", fit="stretch"), "image2", "image")
            if wired:
                data["nodes"][1]["fields"]["fit"] = "auto"
                data["nodes"].append(step("bad", "text", text="cover"))
                data["links"].append({"from": {"node": "bad", "port": "text"}, "to": {"node": "f", "port": "fit"}})
            wf = self.workflow(data)
            with self.subTest(wired=wired), self.assertRaisesRegex(NanoodleError, "Auto-fit both") as caught:
                wf.run()
            self.assertEqual((caught.exception.code, caught.exception.node_id), ("invalid-setting", "f"))
            self.assertEqual(self.server.requests, [])

    def test_overrides_choose_the_brief_and_chain_matching_directors(self):
        a = step("a", "motiondirector", model="models/gemini-demo", plan={"seed": 91})
        b = step("b", "motiondirector", target="particlemorph", plan="stale")
        second = SCATTER.replace("83", "34.5").replace('+  "scatter": 34.5', '+  "scatter": 67')
        wf = self.workflow(through(a, b), SCATTER, second)
        result = wf.run(settings={"a.target": " PARTICLEMORPH "})
        first, last = (r.json["messages"] for r in self.server.requests)
        self.assertIn("Particle morph. scatter", first[0]["content"])
        self.assertNotIn("Ink transition", first[0]["content"])
        self.assertTrue(first[1]["content"].startswith(first[0]["content"] + "\n"))
        self.assertTrue(last[1]["content"].endswith(result.nodes["a"].out["text"]))
        plan = {"scatter": 67, "duration": 8, "playback": "loop", "hold": 10, "seed": 91}
        self.assertEqual(result.nodes["b"].out, {"text": json.dumps(plan, indent=2)})
        self.assertAlmostEqual(result.cost_usd, .06)

    def test_the_ink_plan_uses_only_the_directors_motion_fields(self):
        node = step("d", "motiondirector", target="INKTRANSITION", plan={"duration": 3.5},
                    word="private text", fit="contain", image="private picture", seed=99)
        result = self.workflow({"nodes": [node]}, DIRECTION).run()
        request, = self.server.requests
        self.assertIn("Ink transition. detail", request.json["messages"][0]["content"])
        self.assertNotIn("private", str(request.json))
        self.assertNotIn("fit", request.json["messages"][1]["content"])
        plan = {"detail": 74, "direction": "up", "duration": 3.5, "playback": "loop", "hold": 6, "seed": 42}
        self.assertEqual(result.nodes["d"].out, {"text": json.dumps(plan, indent=2)})

    def test_target_errors_precede_every_request(self):
        source = step("d", "motiondirector", target="inktransition")
        for kind, port, code in [
                ("motiondirector", "plan", "invalid-setting"),
                ("particlemorph", "plan", "invalid-setting"),
                ("animate2d", "plan", "invalid-setting"),
                ("particlemorph", "word", "invalid-input"),
                ("particles", "effect", "invalid-input"),
                ("animate2d", "layout", "invalid-input"),
                ("animate2d", "clip", "invalid-input"),
                ("motiondirector", "target", "unsupported-target-port")]:
            with self.subTest(kind=kind, port=port):
                wf = self.workflow(through(source, step("b", kind), port), DIRECTION)
                with self.assertRaises(NanoodleError) as caught:
                    wf.run()
                self.assertNotIsInstance(caught.exception, RunError)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(self.server.requests, [])

    def test_a_late_plan_does_not_hide_an_invalid_target(self):
        data = through(step("s", "llm", model="test-chat", prompt="plan"),
                       step("d", "motiondirector", target="ink"))
        with self.assertRaisesRegex(NanoodleError, "Choose Animate 2D") as caught:
            self.workflow(data, "{}").run()
        self.assertEqual(caught.exception.code, "invalid-setting")
        self.assertEqual(self.server.requests, [])

    def test_an_invalid_target_precedes_wire_compatibility(self):
        data = through(step("a", "motiondirector"), step("b", "motiondirector", target="ink"))
        with self.assertRaisesRegex(NanoodleError, "Choose Animate 2D") as caught:
            self.workflow(data, SCATTER).run()
        self.assertEqual((caught.exception.code, caught.exception.node_id), ("invalid-setting", "b"))
        self.assertEqual(self.server.requests, [])

    def test_bad_saved_and_overridden_targets_stop_an_earlier_model(self):
        writer = step("w", "llm", model="test-chat", prompt="Write a motion")
        for target in INVALID_TARGETS:
            for override in (False, True):
                with self.subTest(target=target, override=override):
                    node = step("d", "motiondirector", target="particlemorph" if override else target)
                    settings = {"d.target": target} if override else {}
                    wf = self.workflow(through(writer, node, "prompt"), SCATTER)
                    with self.assertRaisesRegex(NanoodleError, "Choose Animate 2D") as caught:
                        wf.run(settings=settings)
                    self.assertEqual((caught.exception.code, caught.exception.node_id), ("invalid-setting", "d"))
                    self.assertEqual(self.server.requests, [])

    def test_an_invalid_static_target_is_checked_even_if_the_step_might_skip(self):
        writer = step("w", "llm", model="test-chat", prompt="Describe a change")
        for port, fields in [("runIf", {}), ("plan", {"onError": "skip"})]:
            with self.subTest(port=port):
                data = through(writer, step("d", "motiondirector", target=None, **fields), port)
                with self.assertRaisesRegex(NanoodleError, "Choose Animate 2D") as caught:
                    self.workflow(data, SCATTER).run()
                self.assertEqual((caught.exception.code, caught.exception.node_id), ("invalid-setting", "d"))
                self.assertEqual(self.server.requests, [])

    def test_a_valid_override_can_repair_a_saved_null_for_one_run(self):
        data = {"nodes": [step("d", "motiondirector", target=None)]}
        wf = self.workflow(data, DIRECTION)
        result = wf.run(settings={"d.target": " InkTransition "})
        self.assertEqual(json.loads(result.nodes["d"].out["text"])["direction"], "up")
        with self.assertRaisesRegex(NanoodleError, "Choose Animate 2D"):
            wf.run()
        self.assertEqual(len(self.server.requests), 1)

    def test_target_mismatch_after_an_uncertain_source_is_checked_on_delivery(self):
        data = through(step("a", "motiondirector", target="particlemorph", onError="skip"),
                       step("b", "motiondirector", target="inktransition"))
        with self.assertRaises(RunError) as failure:
            self.workflow(data, SCATTER).run()
        nodes = failure.exception.result.nodes
        self.assertEqual(nodes["a"].status, "done")
        self.assertEqual(nodes["b"].code, "invalid-setting")
        self.assertIn("matching animation", nodes["b"].error)
        self.assertEqual(len(self.server.requests), 1)

    def test_a_bad_edit_is_billed_once_and_never_repaired(self):
        for answer, message in [(SCATTER.replace("34.5", "151"), "Set scatter"),
                                (SCATTER.replace("34.5", '"5"'), "Set scatter"),
                                (SCATTER.replace("34.5", "83"), "did not change"),
                                (SCATTER.replace("34.5", '1, "scatter": 7'), "repeated")]:
            with self.subTest(message=message):
                self.server.reset()
                wf = self.workflow({"nodes": [step("d", "motiondirector", target="particlemorph")]}, answer)
                with self.assertRaises(RunError) as failure:
                    wf.run()
                d = failure.exception.result.nodes["d"]
                self.assertEqual(d.code, "empty-result")
                self.assertIn(message, d.error)
                self.assertEqual(d.cost_usd, .03)
                self.assertEqual(len(self.server.requests), 1)
