"""A Text step uses the limits shared by automatic routes of its final model."""

import unittest

from tests._util import MockedTest
from tests.harness import chat_response

from nanoodle.graph import Node
from nanoodle.model_settings import temperature_limits
from nanoodle.setting_kit import setting_kit


def declared(**limits):
    return {"scope": "automatic_routes", "status": "declared", "supported_parameters": ["top_p", "temperature"],
            "constraints": {"temperature": limits}}


class TemperatureLimitsTest(unittest.TestCase):
    def test_one_bad_end_invalidates_the_entire_range(self):
        node = Node("n", "llm", {"model": "m"})
        for bad in (None, False, True, "1", [], {}, -0.1, 2.1, float("nan"), float("inf"), 10 ** 400):
            for limits in ({"minimum": bad, "maximum": 1}, {"minimum": 1, "maximum": bad}):
                with self.subTest(limits):
                    self.assertIsNone(temperature_limits(node, {"sampling_parameters": declared(**limits)}))

    def test_only_the_shared_declaration_sets_the_wire_range(self):
        node = Node("n", "llm", {"model": "m"})

        def bounds(sampling):
            kit = setting_kit(node, {"chat": [{"id": "m", "sampling_parameters": sampling}]})
            control, = [s for s in kit.settings(node.fields) if s.port == "temperature"]
            return control.low, control.high

        self.assertEqual(bounds(declared(maximum=0)), (0, 0))
        self.assertEqual(bounds(declared(minimum=1.2)), (1.2, 2))
        self.assertEqual(bounds(declared(minimum=.5, maximum=.5)), (.5, .5))
        short = declared(maximum=1)
        for change in ({"status": "unknown"}, {"scope": "provider"}, {"supported_parameters": "temperature"},
                       {"supported_parameters": ["temperature", 1]}, {"supported_parameters": ["top_p"]},
                       {"constraints": []}, {"constraints": {"temperature": [{"maximum": 1}]}}):
            self.assertEqual(bounds({**short, **change}), (0, 2), change)
        for sampling in (None, [], declared(), declared(minimum=1.1, maximum=1), {"providers": [short]}):
            self.assertEqual(bounds(sampling), (0, 2), sampling)


class ChatTemperatureTest(MockedTest):
    def step(self, **settings):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("ok"))
        fields = {"model": "m", "prompt": "P", **settings}
        row = {"id": "m", "sampling_parameters": declared(minimum=.25, maximum=.5),
               "capabilities": {"reasoning": True}, "reasoning_efforts": ["low", "medium"]}
        return self.wf_dict({"nodes": [{"id": "n", "type": "llm", "fields": fields}]}, catalog={"chat": [row]})

    def test_a_fitted_default_is_silent(self):
        for saved in ({}, {"temperature": ""}, {"temperature": "hot"}, {"temperature": None}):
            with self.subTest(saved):
                self.assertEqual(self.step(**saved).run().notices, [])
                self.assertEqual(self.mock.requests[-1].json["temperature"], .5)

    def test_warnings_follow_effort_and_leave_the_workflow_unchanged(self):
        wf = self.step(temperature="1.5", reasoningEffort="high", maxTokens=73)
        for override, wanted in (({"n.temperature": "0"}, .25), ({}, .5)):
            with self.assertWarnsRegex(RuntimeWarning, "temperature"):
                result = wf.run(settings=override)
            self.assertEqual([w["code"] for w in result.notices], ["setting-dropped"] * 2)
            self.assertEqual([w["message"].split()[0] for w in result.notices], ["reasoningEffort", "temperature"])
            sent = self.mock.requests[-1].json
            self.assertEqual((sent["temperature"], sent["reasoning_effort"], sent["max_tokens"]), (wanted, "medium", 73))
        self.assertEqual(wf.graph.node("n").fields["temperature"], "1.5")
        self.assertEqual([r.method for r in self.mock.requests], ["POST", "POST"])
