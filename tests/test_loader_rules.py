"""One rule per question about a saved graph, the same in the three executors: what loads, how
values and ids are read, which ports exist, and which names a caller can use."""

import json
import unittest

from nanoodle import NanoodleError, Workflow
from nanoodle.fields import choice_options
from nanoodle.graph import materialize, parse_graph_json, topo_order
from nanoodle.inputs import setting_value
from nanoodle.steps import port_number

IMG = "data:image/png;base64,iVBORw0KGgo="


def text(nid, value="x", **node):
    return {"id": nid, "type": "text", "fields": {"text": value}, **node}


def link(source, target, port="a", out="text"):
    return {"from": {"node": source, "port": out}, "to": {"node": target, "port": port}}


class LoadTest(unittest.TestCase):
    def refuse(self, code, data):
        with self.assertRaises(NanoodleError) as ctx:
            (Workflow.from_dict if isinstance(data, str) else materialize)(data)
        self.assertEqual(ctx.exception.code, code, str(ctx.exception))

    def test_what_is_not_a_graph(self):
        for data in ({}, [], {"graph": {"nodes": []}}, {"nodes": None}, {"nodes": [], "links": {"a": 1}}):
            with self.subTest(data=data):
                self.refuse("invalid-graph", data)
        self.assertEqual(materialize({"nodes": [], "links": None}).links, [])

    def test_what_is_not_json(self):
        for data in ("", "{", '{"nodes": [], "x": NaN}', '{"nodes": [], "x": -Infinity}', "[" * 100000):
            with self.subTest(data=data[:30]):
                self.refuse("invalid-json", data)
        self.assertEqual(parse_graph_json("\ufeff" + json.dumps({"nodes": []})), {"nodes": []})

    def test_bad_records(self):
        for fields in ("abc", 7, [["model", "m"]]):
            with self.subTest(fields=fields):
                self.refuse("invalid-node-record", {"nodes": [{"id": "a", "type": "llm", "fields": fields}]})
        self.refuse("invalid-graph", {"nodes": [text(1), text("1")]})

    def test_ids_are_text(self):
        graph = materialize({"nodes": [text(1.0), text(2.5), {"id": 3, "type": "join"}], "links": [link("1", 3.0)]})
        self.assertEqual(list(graph.nodes), ["1", "2.5", "3"])
        self.assertEqual([l.from_node for l in graph.inbound("3")], ["1"])

    def test_a_number_is_a_name_and_other_values_are_not(self):
        wf = Workflow.from_dict({"nodes": [text("a", name=5), text("b", name={"x": 1})]}, api_key="")
        self.assertEqual([o.key for o in wf.outputs], ["5", "Text"])

    def test_a_name_is_trimmed_as_javascript_does(self):
        for name, key in (("\ufeffTitle ", "Title"), ("Title\x1c", "Title\x1c"), ("\ufeff", "Text")):
            with self.subTest(name=name):
                wf = Workflow.from_dict({"nodes": [text("t", name=name)]}, api_key="")
                self.assertEqual([wf.inputs[0].key, wf.outputs[0].key], [key, key])
                self.assertEqual(wf.run({"\ufeff" + key: "yo"})["\ufeff" + key.lower()], "yo")
        self.refuse("invalid-node-record", {"nodes": [text("\ufeff")]})

    def test_a_choice_without_a_list_of_options(self):
        for options in (False, 0, ["a"], {"a": 1}):
            with self.subTest(options=options):
                graph = materialize({"nodes": [{"id": "c", "type": "choice", "fields": {"options": options}}]})
                self.assertEqual(choice_options(graph.node("c").fields["options"]), [])

    def test_order_counts_every_wire(self):
        graph = materialize({"nodes": [text("t"), {"id": "p", "type": "llm"}, {"id": "q", "type": "llm"}],
                             "links": [link("t", "p", "prompt"), link("t", "q", "prompt"), link("t", "p", "system")]})
        self.assertEqual(topo_order(graph), ["t", "q", "p"])

    def test_a_cycle_names_its_steps_in_graph_order(self):
        wf = Workflow.from_dict({"nodes": [{"id": "z", "type": "join", "name": "First"}, {"id": "b", "type": "join"}],
                                 "links": [link("z", "b"), link("b", "z")]}, api_key="")
        self.assertEqual(len(wf.outputs), 0)
        with self.assertRaisesRegex(NanoodleError, r"First \(z\), Join \(b\)"):
            wf.run()

    def test_a_numbered_port_has_the_digits_0_to_9(self):
        for ntype, port in (("llm", "img"), ("edit", "image"), ("combine", "clip"), ("tvideo", "ref"), ("model3d", "image")):
            for number, issues in (("2", 0), ("\u0663", 1), ("2\n", 1)):
                with self.subTest(ntype=ntype, number=number):
                    graph = materialize({"nodes": [{"id": "p", "type": "upload"}, {"id": "n", "type": ntype}],
                                         "links": [{"from": {"node": "p", "port": "image"}, "to": {"node": "n", "port": port + number}}]})
                    self.assertEqual(len(graph.warnings), issues)
        self.assertGreater(port_number("image" + "9" * 5000), port_number("image3"))

    def test_fields_a_wire_can_set(self):
        for ntype, port in (("image", "negativePrompt"), ("edit", "aspect"), ("join", "timeoutMs")):
            with self.subTest(ntype=ntype, port=port):
                graph = materialize({"nodes": [text("t"), {"id": "n", "type": ntype}], "links": [link("t", "n", port)]})
                self.assertEqual(graph.warnings, [])
        graph = materialize({"nodes": [text("t"), {"id": "n", "type": "comment"}], "links": [link("t", "n", "timeoutMs")]})
        self.assertTrue(graph.warnings)


class InterfaceTest(unittest.TestCase):
    def test_a_number_where_the_model_of_a_3d_step_belongs(self):
        wf = Workflow.from_dict({"nodes": [{"id": "n", "type": "model3d", "fields": {"model": 5}}]}, api_key="")
        self.assertEqual([spec.field for spec in wf.inputs], ["prompt"])

    def test_a_list_as_the_picked_option_is_refused_before_the_run(self):
        wf = Workflow.from_dict({"nodes": [{"id": "c", "type": "choice", "fields": {"options": "a", "selected": ["a"]}}]}, api_key="")
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertEqual((ctx.exception.code, ctx.exception.node_id), ("invalid-input", "c"))

    def test_a_list_as_the_saved_game_is_refused_before_the_run_also_under_a_wire(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": "t", "type": "text", "fields": {"text": "", "optional": True}},
            {"id": "g", "type": "game", "fields": {"model": "m", "prompt": "faster", "game": ["<p>"]}},
        ], "links": [link("t", "g", "game")]}, api_key="k")
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertEqual((ctx.exception.code, ctx.exception.node_id), ("invalid-input", "g"))

    def test_old_inpaint_label_still_works(self):
        wf = Workflow.from_dict({"nodes": [{"id": "n", "type": "inpaint", "fields": {"model": "m", "prompt": "p"}}]},
                                api_key="")
        for name in ("Image — the picture to repaint", "Image — brush the area to repaint"):
            with self.subTest(name=name), self.assertRaises(NanoodleError) as ctx:
                wf.run({name: IMG, "Mask (white = repaint)": IMG})
            self.assertEqual(ctx.exception.code, "no-key")

    def test_settings_are_read_before_anything_runs(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": "l", "type": "llm", "fields": {"model": "m", "prompt": "p", "temperature": "warm"}}]}, api_key="k")
        spec = next(s for s in wf.settings if s.field == "temperature")
        self.assertEqual(setting_value(spec, "warm", "warm"), "warm")   # what is stored may be sent back
        self.assertEqual(setting_value(spec, " 7 ", 7), " 7 ")
        self.assertEqual(setting_value(spec, 7, 7), "7")    # as the editor saves it
        self.assertEqual(setting_value(spec, "", "warm"), "")
        for value in ("1_0", "nan", float("inf"), True, [1], {"a": 1}, b"1"):
            with self.subTest(value=value), self.assertRaises(NanoodleError) as ctx:
                setting_value(spec, value, "warm")
            self.assertEqual(ctx.exception.code, "invalid-setting")

    def test_only_a_saved_scalar_can_be_repeated_as_a_setting_override(self):
        wf = Workflow.from_dict({"nodes": [{"id": "c", "type": "collisionnet"}, {"id": "v", "type": "overlayvideo"}]})
        settings = {spec.key: spec for spec in wf.settings}
        for key, stored, text in [
            ("c.style", ["invalid"], "invalid"), ("c.style", {}, "[object Object]"),
            ("c.strength", [101], "101"), ("v.fitInside", ["maybe"], "maybe"),
        ]:
            with self.subTest(key=key, stored=stored):
                with self.assertRaises(NanoodleError) as ctx:
                    setting_value(settings[key], text, stored)
                self.assertEqual(ctx.exception.code, "invalid-setting")
                self.assertEqual(setting_value(settings[key], text, text), text)
        self.assertEqual(setting_value(settings["c.strength"], "42", {"toString": "3"}), "42")
        self.assertEqual(setting_value(settings["v.fitInside"], False, False), "false")

    def test_motion_overrides_are_normalized_even_when_they_repeat_a_saved_value(self):
        fields = {"color": "FFFFFF", "backdrop": " SEA "}
        wf = Workflow.from_dict({"nodes": [{"id": "n", "type": "animate2d", "fields": fields}]})
        settings = {s.field: s for s in wf.settings}
        self.assertEqual(setting_value(settings["color"], " FFFFFF ", fields["color"]), "#ffffff")
        self.assertEqual(setting_value(settings["color"], 336699, fields["color"]), "#336699")
        self.assertEqual(setting_value(settings["backdrop"], "SEA", fields["backdrop"]), "sea")

    def test_a_locked_setting(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": "l", "type": "llm", "fields": {"model": "m", "prompt": "p", "locked": True}}]}, api_key="k")
        with self.assertRaises(NanoodleError) as ctx:
            wf.run(settings={"l.temperature": 1})
        self.assertEqual(ctx.exception.code, "locked")

    def test_the_picture_of_a_locked_3d_step_is_locked_although_it_is_not_listed(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": "m", "type": "model3d", "fields": {"model": "tripo", "prompt": "p", "locked": True}}]}, api_key="k")
        with self.assertRaises(NanoodleError) as ctx:
            wf.run({"m.image": "https://example.com/a.png"})
        self.assertEqual((ctx.exception.code, ctx.exception.node_id), ("locked", "m"))


if __name__ == "__main__":
    unittest.main()
