"""Text wires into settings: what the shared cases (run/setting-texts, run/setting-wires) cannot show."""

import copy
import threading
import time
import unittest

from nanoodle import NanoodleError, RunError, estimate_graph_cost, model_lists
from nanoodle.graph import Node
from nanoodle.setting_kit import setting_kit
from nanoodle.setting_ports import is_setting_port
from nanoodle.wired_settings import fill_wired_settings
from tests._util import MockedTest
from tests.harness import image_response


def row(model, parameters, **more):
    return {"id": model, "supported_parameters": parameters, **more}


CATALOG = {
    "image": [row("pixels", {"resolutions": ["1024x1024", "768x1024"], "quality": ["low", "high"]}),
              row("steps", {"resolutions": ["1k", "2k"], "aspect_ratio": ["auto", "1:1", "9:16"]})],
    "video": [row("clip", {"parameters": {"duration": {"options": ["4", "8"]}, "resolution": {"options": ["480p", "1080p"]},
                                          "guidance": {"type": "number", "min": 0, "max": 1}}})],
    "audio": [row("voices", {"voices": ["ash", "nova"], "language": {"values": ["Auto", "German"]}})],
}
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


def fill(ntype, model, wires, **saved):
    """The filled fields, or the code of the refusal."""
    fields = {"model": model, **saved}
    try:
        return fill_wired_settings(ntype, fields, wires, setting_kit(Node("n", ntype, fields), CATALOG))
    except NanoodleError as error:
        return error.code


def graph(port, text, ntype="image", model="pixels", source="text"):
    return {"nodes": [{"id": "t", "type": source, "fields": {"text": text, "model": "c", "prompt": "p"}},
                      {"id": "n", "type": ntype, "fields": {"model": model, "prompt": "p"}}],
            "links": [{"from": {"node": "t", "port": "text"}, "to": {"node": "n", "port": port}}]}


class WiredTextsTest(unittest.TestCase):
    def test_a_long_text_on_a_wire_is_read_at_once_whatever_it_is_made_of(self):
        length, since = 100_000, time.process_time()
        for part in ("1", " ", '"', ".", ",", "1,", "1:", "1 ", "1 x ", "a", "é", "s ", "-", "_", "(1)", "1m", "min ",
                     "portrait ", "16:9 ", "\u00a0", "1.5k "):
            run = part * (length // len(part))
            for text in (run, run + "!", "x" + run + "x", "8" + run + "s", run + "\n9:16"):
                for ntype, model, ports in (
                        ("image", "pixels", ("size", "seed", "modelOpts.quality")), ("image", "steps", ("size", "aspect")),
                        ("edit", "steps", ("size",)), ("tvideo", "clip", ("duration", "resolution", "modelOpts.guidance")),
                        ("tts", "voices", ("voice", "language", "speed")), ("trim", "", ("start",))):
                    for port in ports:
                        fill(ntype, model, {port: text})
        self.assertLess(time.process_time() - since, 120)

    def test_names_of_the_language_itself_are_neither_ports_options_nor_choices(self):
        for name in ("__proto__", "constructor", "__class__", "keys", "get"):
            with self.subTest(name):
                self.assertFalse(is_setting_port("image", name))
                self.assertFalse(is_setting_port(name, "size"))
                self.assertEqual(fill("image", "pixels", {"modelOpts." + name: "low"}), "invalid-setting")
                self.assertEqual(fill("image", "pixels", {"size": name}), "invalid-setting")
                self.assertEqual(fill("image", name, {"size": "1:1"}), "invalid-setting")

    def test_a_list_with_odd_values_in_it_is_read_and_a_text_that_does_not_fit_gets_a_readable_answer(self):
        def odd(ntype, parameters, wires):
            fields = {"model": "odd"}
            catalog = {kind: [row("odd", parameters)] for kind in ("image", "video", "audio")}
            try:
                return fill_wired_settings(ntype, fields, wires, setting_kit(Node("n", ntype, fields), catalog))
            except NanoodleError as error:
                return str(error)
        spoken = {"language": {"values": ["Auto", "German"], "default": 5}}
        self.assertEqual(odd("tts", spoken, {"language": "german"})["language"], "German")
        self.assertIn("Use one of these: 5, Auto, German.", odd("tts", spoken, {"language": "x"}))
        style = {"parameters": {"style": {"type": "select", "options": ["a", "b"], "label": []}}}
        self.assertEqual(odd("tvideo", style, {"modelOpts.style": "x"}), " got “x” from its wire. Use one of these: a, b.")
        self.assertIn("Use one number.", odd("remix", {"strength": {"min": 0, "max": {}}}, {"strength": "x"}))
        shapes = {"aspect_ratio": ["auto", "1:1", "9:16"]}
        self.assertNotIn("matchSource", odd("edit", shapes, {"aspect": "portrait"}))

    def test_the_saved_fields_stay_as_they_are(self):
        saved = {"model": "pixels", "size": "1024x1024", "modelOpts": {"quality": "low"}}
        before = copy.deepcopy(saved)
        filled = fill_wired_settings("image", saved, {"modelOpts.quality": "high", "size": "portrait"},
                                     setting_kit(Node("n", "image", saved), CATALOG))
        self.assertEqual((filled["size"], filled["modelOpts"]), ("768x1024", {"quality": "high"}))
        self.assertEqual(saved, before)

    def test_a_wired_option_leaves_the_price_a_guess_and_unknown_in_strict_mode(self):
        priced = {"image": [row("pixels", {"resolutions": ["1024x1024"], "quality": ["low", "high"]},
                                pricing={"per_image": {"1024x1024": 0.02}})]}

        def item(strict):
            items = estimate_graph_cost(graph("modelOpts.quality", "", source="llm"), priced, strict=strict).items
            return next(item for item in items if item["node_id"] == "n")
        self.assertEqual((item(False)["usd"], item(False)["basis"], item(True)["usd"]), (0.02, "guess", None))


class ModelListTest(MockedTest):
    """The list a run needs to read a wire or place a saved setting."""

    LIST = "/api/v1/image-models"

    def refused(self, wf, **options):
        with self.assertRaises(NanoodleError) as caught:
            wf.run(**options)
        return caught.exception

    def test_it_is_asked_for_without_the_key_and_again_by_the_next_run(self):
        self.mock.script("GET", self.LIST, {"json": {"data": CATALOG["image"]}})
        self.mock.script("POST", "/v1/images/generations", image_response([PNG], cost=0.01))
        wf = self.wf_dict(graph("modelOpts.quality", "high"))
        self.assertTrue(wf.outputs and wf.settings)
        self.assertEqual(self.mock.requests, [], "loading asks for nothing")
        wf.run()
        wf.run()
        once = [("GET", self.LIST, False, None), ("POST", "/v1/images/generations", True, "high")]
        self.assertEqual([(request.method, request.path, "test-key" in str(request.headers), (request.json or {}).get("quality"))
                          for request in self.mock.requests], once * 2)

    def test_a_saved_shape_asks_once_for_the_list_and_leaves_the_saved_options_alone(self):
        self.mock.script("GET", self.LIST, {"json": {"data": CATALOG["image"]}})
        self.mock.script("POST", "/v1/images/generations", image_response([PNG], cost=0))
        fields = {"model": "steps", "prompt": "p", "aspect": "9:16", "modelOpts": {"aspect_ratio": "1:1"}}
        wf = self.wf_dict({"nodes": [{"id": nid, "type": "image", "fields": fields} for nid in ("a", "b")]})
        wf.estimate()
        self.assertEqual(self.mock.requests, [])
        with self.assertWarnsRegex(RuntimeWarning, "aspect_ratio"):
            wf.run()
        self.assertEqual([req.method for req in self.mock.requests], ["GET", "POST", "POST"])
        self.assertNotIn("test-key", str(self.mock.requests[0].headers))
        self.assertEqual([req.json["aspect_ratio"] for req in self.mock.requests[1:]], ["9:16", "9:16"])
        self.assertEqual(wf.graph.node("a").fields["modelOpts"], {"aspect_ratio": "1:1"})

    def test_known_broken_options_refuse_even_a_list_lookup(self):
        for text in ("[1]", '{"n":' + "[" * 600 + "]" * 600 + "}"):
            wired = graph("modelOpts", text, "tvideo", "clip")
            wired["nodes"][1]["fields"]["resolution"] = "480p"
            error = self.refused(self.wf_dict(wired))
            self.assertNotIsInstance(error, RunError)
            self.assertEqual((error.code, error.node_id), ("invalid-setting", "n"))
            self.assertIn("modelOpts expects a JSON object", str(error))
            self.assertEqual(self.mock.requests, [])

    def test_a_run_that_is_stopped_while_it_waits_sends_nothing_more(self):
        self.mock.script("GET", self.LIST, {"delay": 3, "json": {"data": CATALOG["image"]}})
        cancel = threading.Event()
        threading.Timer(0.3, cancel.set).start()
        since = time.monotonic()
        for options, code in (({"cancel": cancel}, "cancelled"), ({"timeout": 0.3}, "timeout")):
            with self.assertRaises(RunError) as caught:
                self.wf_dict(graph("size", "1:1")).run(**options)
            self.assertEqual(caught.exception.code, code)
        self.assertLess(time.monotonic() - since, 2.5)
        self.assertEqual({request.path for request in self.mock.requests}, {self.LIST})

    def test_a_list_that_does_not_come_refuses_the_wire_before_anything_is_paid(self):
        for answer in ({"status": 404}, {"status": 200, "body": b"<html>"}, {"json": {"data": 5}}, {"json": [5, None]},
                       {"status": 200, "body": b"[" * 100_000}, {"status": 200, "body": b"[NaN]"},
                       {"status": 302, "headers": {"Location": "http://127.0.0.1:9/elsewhere"}}):
            with self.subTest(answer.get("status")):
                self.mock.script("GET", self.LIST, answer)
                error = self.refused(self.wf_dict(graph("size", "1:1")))
                self.assertEqual((error.code, "are not known" in str(error)), ("invalid-setting", True))
        self.assertEqual({request.method for request in self.mock.requests}, {"GET"})

    def test_a_wired_time_limit_is_read_after_the_other_settings(self):
        self.mock.script("POST", "/api/v1/chat/completions", {"json": {"choices": [{"message": {"content": "no size"}}]}})
        self.mock.script("GET", self.LIST, {"json": {"data": CATALOG["image"]}})
        for order in (1, -1):
            wired = graph("size", "", source="llm")
            wired["links"] = [*wired["links"], {"from": {"node": "t", "port": "text"},
                                                "to": {"node": "n", "port": "timeoutMs"}}][::order]
            self.assertEqual(self.refused(self.wf_dict(wired)).code, "invalid-setting")

    def test_a_transport_of_the_caller_may_fail_in_any_way(self):
        def broken(*_args, **_kwargs):
            raise RuntimeError("no network here")
        self.assertEqual(self.refused(self.wf_dict(graph("size", "1:1"), http=broken)).code, "invalid-setting")

    def test_a_list_that_never_comes_holds_the_run_for_one_time_limit_in_all(self):
        limit = model_lists.LIST_TIMEOUT_S
        self.addCleanup(setattr, model_lists, "LIST_TIMEOUT_S", limit)
        model_lists.LIST_TIMEOUT_S = 0.4
        for answer in ({"delay": 2, "json": []}, {"delay": 0.3, "status": 503}):     # a server that is busy is asked again
            with self.subTest(answer):
                self.mock.script("GET", self.LIST, answer)
                since = time.monotonic()
                self.assertEqual(self.refused(self.wf_dict(graph("size", "1:1"))).code, "invalid-setting")
                self.assertLess(time.monotonic() - since, 1.5)


if __name__ == "__main__":
    unittest.main()
