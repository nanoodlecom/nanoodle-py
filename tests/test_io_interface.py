"""The workflow public interface: input/output/setting derivation and every
key-resolution order incl. ambiguity errors (SPEC-io)."""

import unittest

from tests import fixture
from tests._util import MockedTest, tripwire_http
from tests.harness import MockNanoGPT, chat_response

from nanoodle import NanoodleError, Workflow
from nanoodle.iodef import resolve_input_key, resolve_setting_key


class InputDerivationTest(unittest.TestCase):
    def test_wired_fields_hidden(self):
        wf = Workflow.load(fixture("starter-graph.json"), api_key="k")
        pairs = [(s.node_id, s.field) for s in wf.inputs]
        self.assertIn(("n1", "text"), pairs)
        self.assertIn(("n2", "system"), pairs)
        self.assertNotIn(("n2", "prompt"), pairs)   # wired -> hidden
        self.assertNotIn(("n3", "prompt"), pairs)   # wired -> hidden

    def test_optional_flag_and_defaults(self):
        wf = Workflow.load(fixture("starter-graph.json"), api_key="k")
        by_field = {(s.node_id, s.field): s for s in wf.inputs}
        text = by_field[("n1", "text")]
        self.assertFalse(text.optional)
        self.assertEqual(text.default, "a cozy ramen shop on a rainy night")
        system = by_field[("n2", "system")]
        self.assertTrue(system.optional)
        self.assertTrue(system.default.startswith("You write image prompts."))

    def test_llm_system_spec_default_when_field_empty(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": "n1", "type": "llm", "fields": {"model": "m", "prompt": "p"}}]}, api_key="k")
        system = next(s for s in wf.inputs if s.field == "system")
        self.assertEqual(system.default, "You are a helpful, concise assistant.")

    def test_inpaint_specials_nothing_wired(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": "n1", "type": "inpaint", "fields": {"model": "m"}}]}, api_key="k")
        specs = {(s.node_id, s.field): s for s in wf.inputs}
        self.assertIn(("n1", "prompt"), specs)
        self.assertEqual(specs[("n1", "prompt")].label, "What to paint in")
        # BOTH image and mask surfaced (play.html's combined upload+brush
        # control writes both fields) — otherwise the mask could never be
        # supplied and the workflow would be unrunnable
        self.assertIn(("n1", "image"), specs)
        self.assertIn(("n1", "mask"), specs)
        self.assertEqual(specs[("n1", "image")].label, "Image — the picture to repaint")
        self.assertEqual(specs[("n1", "mask")].label, "Mask (white = repaint)")

    def test_inpaint_mask_input_when_image_wired(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": "n1", "type": "upload", "fields": {"image": "data:image/png;base64,AAA="}},
            {"id": "n2", "type": "inpaint", "fields": {"model": "m"}},
        ], "links": [{"id": "l1", "from": {"node": "n1", "port": "image"},
                      "to": {"node": "n2", "port": "image"}}]}, api_key="k")
        specs = {(s.node_id, s.field): s for s in wf.inputs}
        self.assertIn(("n2", "mask"), specs)
        self.assertEqual(specs[("n2", "mask")].label, "Mask (white = repaint)")
        self.assertNotIn(("n2", "image"), specs)

    def test_inpaint_defaults_expose_baked_image_and_mask(self):
        media = {"image": "data:image/png;base64,QUJD", "mask": "data:image/png;base64,REVG"}
        wf = Workflow.from_dict({"nodes": [
            {"id": "paint", "type": "inpaint", "fields": {"prompt": "baked prompt", **media}},
        ]}, api_key="", http=tripwire_http)
        defaults = {spec.field: spec.default for spec in wf.inputs if spec.kind == "image"}
        self.assertEqual(defaults, media)

    def test_choice_input_options_and_default(self):
        wf = Workflow.load(fixture("join-choice.json"), api_key="k")
        choice = next(s for s in wf.inputs if s.kind == "choice")
        self.assertEqual(choice.options, ["red", "blue", "green"])
        self.assertEqual(choice.default, "blue")

    def test_choice_whose_options_arrive_on_a_wire(self):
        graph = {"nodes": [{"id": "o", "type": "text", "fields": {"text": "red\nblue"}},
                           {"id": "c", "type": "choice", "name": "Color", "fields": {"options": "old", "selected": "old"}}],
                 "links": [{"id": "1", "from": {"node": "o", "port": "text"}, "to": {"node": "c", "port": "options"}}]}
        wf = Workflow.from_dict(graph, api_key="", http=tripwire_http)
        choice = next(s for s in wf.inputs if s.kind == "choice")
        self.assertEqual((choice.optional, choice.options, choice.default), (True, [], "old"),
                         "they are not known yet, so nothing can be offered")
        self.assertEqual(wf.run({"Color": "blue"})["Color"], "blue")

    def test_an_input_is_listed_as_text(self):
        wf = Workflow.from_dict({"nodes": [{"id": "a", "type": "text", "fields": {"text": 7.0}},
                                           {"id": "b", "type": "text", "fields": {"text": True}},
                                           {"id": "c", "type": "text", "fields": {"text": []}}]}, api_key="")
        self.assertEqual([s.default for s in wf.inputs], ["7", "true", None])

    def test_custom_name_single_required_input_names_it(self):
        wf = Workflow.load(fixture("field-override.json"), api_key="k")
        keys = {s.key for s in wf.inputs}
        self.assertIn("Persona", keys)   # PR #138 flat-label rule
        self.assertIn("Prompt", keys)    # n2's unwired prompt keeps its generic label

    def test_duplicate_labels_get_numeric_suffixes(self):
        # cross-language parity: duplicate input labels are suffixed ' 2', ' 3'
        # (like output keys, SPEC-io), matching the JS library — NOT renamed to
        # nodeId.field, which made wf.inputs keys differ between languages
        wf = Workflow.load(fixture("duplicate-names.json"), api_key="k")
        keys = sorted(s.key for s in wf.inputs)
        # the two Writer nodes have their prompt wired, so each contributes ONE input
        # (the optional system prompt) and keeps its custom name as the key — the JS
        # naming rule, verified against nanoodle-js 0.8.0 on this same fixture
        self.assertEqual(keys, ["Text", "Text 2", "Writer", "Writer 2"])
        # friendly keys stay addressable and resolve in derivation order
        first = resolve_input_key(wf.inputs, "Text", wf.graph)
        self.assertEqual((first.node_id, first.field), ("n1", "text"))
        second = resolve_input_key(wf.inputs, "text 2", wf.graph)   # case-insensitive
        self.assertEqual((second.node_id, second.field), ("n2", "text"))


class KeyResolutionTest(unittest.TestCase):
    def test_resolution_orders(self):
        wf = Workflow.load(fixture("field-override.json"), api_key="k")
        specs = wf.inputs
        by_name = resolve_input_key(specs, " persona ", wf.graph)   # trimmed, case-insensitive
        self.assertEqual((by_name.node_id, by_name.field), ("n1", "text"))
        by_id_field = resolve_input_key(specs, "n1.text", wf.graph)
        self.assertIs(by_id_field, by_name)
        bare_id = resolve_input_key(specs, "n2", wf.graph)          # single input on the node
        self.assertEqual(bare_id.field, "prompt")
        by_label = resolve_input_key(specs, "PROMPT", wf.graph)
        self.assertIs(by_label, bare_id)
        by_field = resolve_input_key(specs, "text", wf.graph)
        self.assertIs(by_field, by_name)

    def test_unknown_key_lists_available(self):
        wf = Workflow.load(fixture("field-override.json"), api_key="k")
        with self.assertRaises(NanoodleError) as ctx:
            wf.run({"Bogus": "x"})
        msg = str(ctx.exception)
        self.assertIn("Bogus", msg)
        self.assertIn("Persona", msg)
        self.assertIn("Prompt", msg)

    def test_duplicate_names_resolve_by_key_then_report_ambiguity(self):
        wf = Workflow.load(fixture("duplicate-names.json"), api_key="k")
        # two nodes named Writer: each ADVERTISED key resolves to its own node
        first = resolve_input_key(wf.inputs, "Writer", wf.graph)
        self.assertEqual((first.node_id, first.field), ("n3", "system"))
        second = resolve_input_key(wf.inputs, "Writer 2", wf.graph)
        self.assertEqual((second.node_id, second.field), ("n4", "system"))
        # the shared generic label still names two inputs, so it stays ambiguous
        with self.assertRaises(NanoodleError) as ctx:
            resolve_input_key(wf.inputs, "System prompt", wf.graph)
        self.assertIn("ambiguous", str(ctx.exception))

    def test_the_label_of_one_input_and_the_field_of_another_are_ambiguous(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": "a", "type": "llm", "fields": {"model": "m"}, "name": "One"},
            {"id": "b", "type": "tvideo", "fields": {"model": "v"}, "name": "Two"}]}, api_key="k")
        self.assertEqual([(s.field, s.label) for s in wf.inputs if not s.optional],
                         [("prompt", "Prompt"), ("prompt", "Video prompt")])
        with self.assertRaises(NanoodleError) as ctx:
            resolve_input_key(wf.inputs, "prompt", wf.graph)
        self.assertEqual(ctx.exception.code, "ambiguous-name")

    def test_custom_name_resolves_to_single_required_input(self):
        # regression: a named llm with prompt AND optional system derived — the
        # advertised key ("Poet", assigned by the PR #138 flat-label rule) MUST
        # resolve to the required prompt, not raise "ambiguous"
        wf = Workflow.from_dict({"nodes": [
            {"id": "n1", "type": "llm", "fields": {"model": "m"}, "name": "Poet"}]},
            api_key="k")
        self.assertIn("Poet", [s.key for s in wf.inputs])   # the advertised key
        spec = resolve_input_key(wf.inputs, "Poet", wf.graph)
        self.assertEqual((spec.node_id, spec.field), ("n1", "prompt"))


    def test_same_custom_name_on_two_nodes_resolves_by_advertised_key(self):
        # two DIFFERENT nodes sharing one name: keys are suffixed ("Poet",
        # "Poet 2") and each ADVERTISED key resolves to its own node — the
        # assigned-key check runs before the custom-name check (JS parity)
        wf = Workflow.from_dict({"nodes": [
            {"id": "n1", "type": "llm", "fields": {"model": "m"}, "name": "Poet"},
            {"id": "n2", "type": "image", "fields": {"model": "m"}, "name": "Poet"}]},
            api_key="k")
        self.assertEqual([s.key for s in wf.inputs if s.field == "prompt"],
                         ["Poet", "Poet 2"])
        first = resolve_input_key(wf.inputs, "Poet", wf.graph)
        self.assertEqual((first.node_id, first.field), ("n1", "prompt"))
        second = resolve_input_key(wf.inputs, "Poet 2", wf.graph)
        self.assertEqual((second.node_id, second.field), ("n2", "prompt"))

    def test_bare_scalar_refused_with_multiple_required(self):
        wf = Workflow.load(fixture("llm-vision.json"), api_key="k")
        with self.assertRaises(NanoodleError) as ctx:
            wf.run("hello")
        self.assertIn("exactly one required input", str(ctx.exception))

    def test_missing_required_input_named(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": "n1", "type": "llm", "fields": {"model": "m"}},
        ]}, api_key="k")
        with self.assertRaises(NanoodleError) as ctx:
            wf.run()
        self.assertIn("missing required input", str(ctx.exception))
        self.assertIn("Prompt", str(ctx.exception))

    def test_choice_value_validated_against_options(self):
        wf = Workflow.load(fixture("join-choice.json"), api_key="k")
        with self.assertRaises(NanoodleError) as ctx:
            wf.run({"Choice": "purple"})
        self.assertIn("options", str(ctx.exception))



class DuplicateCustomNamesAtRunTest(MockedTest):
    def test_duplicate_custom_names_are_no_longer_ambiguous_at_run(self):
        """The run() path for two nodes sharing a custom name. Deliberately silent.

        Before the nanoodle-js 0.8.0 key rule, wf.run({"Writer": "x"}) on this graph raised
        "ambiguous". It no longer does: "Writer" is now node n3's OWN advertised key and
        "Writer 2" is n4's, so the pair is addressable and neither is a guess. The cost of
        that is real and is pinned here — a caller who meant the SECOND Writer and wrote
        "Writer" now silently configures the first, where they used to be told to choose.
        That is the accepted trade for one set of keys across both languages. The generic
        label they share is still ambiguous, which is the case where nothing is advertised
        and a guess would be one.
        """
        wf = self.wf("duplicate-names.json")
        self.mock.script("POST", "/api/v1/chat/completions",
                         [chat_response("one"), chat_response("two")])
        wf.run({"Writer": "FIRST ONLY"})

        sent = {}
        for req in self.mock.requests_to("/api/v1/chat/completions"):
            messages = req.json["messages"]
            user = [m["content"] for m in messages if m["role"] == "user"][0]
            system = [m["content"] for m in messages if m["role"] == "system"]
            sent[user] = system
        self.assertEqual(sent["alpha"], ["FIRST ONLY"], "n3 — the first Writer — took it")
        self.assertNotIn("FIRST ONLY", sent["beta"], "n4 was NOT configured, and no error said so")

        # the second Writer is reachable, by the key the interface advertises for it
        self.mock.reset()
        self.mock.script("POST", "/api/v1/chat/completions",
                         [chat_response("one"), chat_response("two")])
        wf.run({"Writer 2": "SECOND ONLY"})
        sent = {}
        for req in self.mock.requests_to("/api/v1/chat/completions"):
            messages = req.json["messages"]
            user = [m["content"] for m in messages if m["role"] == "user"][0]
            sent[user] = [m["content"] for m in messages if m["role"] == "system"]
        self.assertEqual(sent["beta"], ["SECOND ONLY"])
        self.assertNotIn("SECOND ONLY", sent["alpha"])

        # what they SHARE is the generic label, and that one still refuses to guess
        with self.assertRaises(NanoodleError) as ctx:
            wf.run({"System prompt": "x"})
        self.assertIn("ambiguous", str(ctx.exception))


class LockedFieldsTest(MockedTest):
    def test_author_lock_rejects_user_overrides_and_preserves_graph_wires(self):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("ok"))
        graph = {"nodes": [
            {"id": "label", "type": "text", "name": "Banner", "fields": {
                "text": "authored prompt", "locked": True,
            }},
            {"id": "writer", "type": "llm", "name": "Writer", "fields": {
                "model": "authored-model", "system": "authored system", "locked": "true",
            }},
        ], "links": [
            {"from": {"node": "label", "port": "text"}, "to": {"node": "writer", "port": "prompt"}},
        ]}
        wf = self.wf_dict(graph)
        self.assertEqual(wf.inputs, [])
        with self.assertRaisesRegex(NanoodleError, "targets locked node label") as refused:
            wf.run({"label.text": "replacement"})
        self.assertEqual((refused.exception.code, refused.exception.node_id), ("locked", "label"))
        with self.assertRaisesRegex(NanoodleError, "targets locked node writer"):
            wf.run(settings={"writer.model": "replacement"})
        self.assertEqual(self.mock.requests, [])

        self.assertEqual(wf.run()["Writer"], "ok")
        req, = self.mock.requests_to("/api/v1/chat/completions")
        self.assertEqual(req.json["model"], "authored-model")
        self.assertEqual(req.json["messages"], [
            {"role": "system", "content": "authored system"},
            {"role": "user", "content": "authored prompt"},
        ])

        graph["nodes"][1]["fields"]["locked"] = False
        self.wf_dict(graph).run(settings={"writer.model": "replacement"})
        self.assertEqual(self.mock.requests[-1].json["model"], "replacement")


class OutputDerivationTest(unittest.TestCase):
    def test_sinks_only(self):
        wf = Workflow.load(fixture("starter-graph.json"), api_key="k")
        self.assertEqual([(o.key, o.node_id, o.type) for o in wf.outputs],
                         [("Image", "n3", "image")])
        self.assertEqual(wf.outputs[0].ports, ["image"])

    def test_duplicate_output_names_suffixed_in_topo_order(self):
        wf = Workflow.load(fixture("duplicate-names.json"), api_key="k")
        self.assertEqual([o.key for o in wf.outputs], ["Writer", "Writer 2"])
        self.assertEqual([o.node_id for o in wf.outputs], ["n3", "n4"])

    def test_numeric_node_ids_allow_normalized_output_lookup_and_missing_keys(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": 7, "type": "text", "name": "Numeric", "fields": {"text": "first"}},
            {"id": "second", "type": "text", "name": "Other", "fields": {"text": "second"}},
        ]}, api_key="", http=tripwire_http)
        result = wf.run()
        self.assertIn("7", result.outputs)
        self.assertEqual(result[7], "first")
        self.assertEqual(result["7"], "first")
        self.assertEqual(result[" OTHER "], "second")
        self.assertEqual(result.get("missing", "fallback"), "fallback")
        self.assertNotIn("missing", result)
        with self.assertRaisesRegex(KeyError, "available: 7, Numeric, Other, second"):
            result["missing"]
        self.assertIn("outputs=['7', 'Numeric', 'Other', 'second']", repr(result))

    def test_authored_suffixes_and_case_variants_stay_addressable(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": f"n{i}", "type": "text", "name": name, "fields": {}}
            for i, name in enumerate(("A", "A", "A 2", "a 2"), start=1)
        ]}, api_key="")
        keys = ["A", "A 2", "A 2 2", "a 2 3"]
        self.assertEqual([spec.key for spec in wf.inputs], keys)
        self.assertEqual([spec.key for spec in wf.outputs], keys)
        result = wf.run({key.upper(): f"value {i}" for i, key in enumerate(keys, start=1)})
        for i, key in enumerate(keys, start=1):
            self.assertEqual(result[key], f"value {i}")
            self.assertEqual(result[f"n{i}"], f"value {i}")

    def test_friendly_aliases_cannot_shadow_another_nodes_canonical_addresses(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": "route.alpha", "type": "text", "name": "A", "fields": {}},
            {"id": "n2", "type": "text", "name": "ROUTE.ALPHA", "fields": {}},
            {"id": "n3", "type": "text", "name": "route.alpha.text", "fields": {}},
        ]}, api_key="")
        self.assertEqual([spec.key for spec in wf.inputs], ["A", "ROUTE.ALPHA 2", "route.alpha.text 2"])
        self.assertEqual([spec.key for spec in wf.outputs], ["A", "ROUTE.ALPHA 2", "route.alpha.text"])
        self.assertEqual(resolve_input_key(wf.inputs, "route.alpha", wf.graph).node_id, "route.alpha")
        result = wf.run({"route.alpha.text": "first", "ROUTE.ALPHA 2": "second", "n3.text": "third"})
        self.assertEqual(result["route.alpha"], "first")
        self.assertEqual(result["route.alpha 2"], "second")
        self.assertEqual(result["n2"], "second")
        self.assertEqual(result["route.alpha.text"], "third")


class SettingsTest(unittest.TestCase):
    def test_settings_derived_with_current_values(self):
        wf = Workflow.load(fixture("starter-graph.json"), api_key="k")
        settings = {s.key: s for s in wf.settings}
        self.assertIn("n2.model", settings)
        self.assertEqual(settings["n2.model"].default, "z-ai/glm-5.3-flash")
        self.assertEqual(settings["n3.size"].default, "2k")
        self.assertNotIn("n3.prompt", settings)   # wired IO, never a setting

    def test_wired_setting_refused(self):
        wf = Workflow.load(fixture("starter-graph.json"), api_key="k")
        with self.assertRaises(NanoodleError) as ctx:
            wf.run({"Text": "x"}, settings={"n3.prompt": "sneaky"})
        self.assertIn("wired", str(ctx.exception))

    def test_unknown_setting_lists_available(self):
        wf = Workflow.load(fixture("starter-graph.json"), api_key="k")
        with self.assertRaises(NanoodleError) as ctx:
            wf.run({"Text": "x"}, settings={"n9.zap": "1"})
        msg = str(ctx.exception)
        self.assertIn("unknown setting", msg)
        self.assertIn("n2.model", msg)

    def test_setting_resolved_by_unique_field_name(self):
        wf = Workflow.load(fixture("starter-graph.json"), api_key="k")
        spec = resolve_setting_key(wf.settings, "size", wf.graph)
        self.assertEqual((spec.node_id, spec.field), ("n3", "size"))

    def test_ambiguous_setting_field_errors(self):
        wf = Workflow.load(fixture("starter-graph.json"), api_key="k")
        with self.assertRaises(NanoodleError) as ctx:
            resolve_setting_key(wf.settings, "model", wf.graph)   # n2.model and n3.model
        self.assertIn("ambiguous", str(ctx.exception))

    def test_setting_dot_form_matches_custom_name_and_title(self):
        # cross-language parity: "CustomName.field" / "Title.field" resolve like
        # "nodeId.field" (SPEC-io: settings resolve the same way as inputs)
        wf = Workflow.from_dict({"nodes": [
            {"id": "n1", "type": "llm", "fields": {"model": "a"}, "name": "Writer"},
            {"id": "n2", "type": "tts", "fields": {"model": "b", "prompt": "p"}}]},
            api_key="k")
        spec = resolve_setting_key(wf.settings, "Writer.model", wf.graph)
        self.assertEqual((spec.node_id, spec.field), ("n1", "model"))
        spec2 = resolve_setting_key(wf.settings, "speech.voice", wf.graph)   # type title
        self.assertEqual((spec2.node_id, spec2.field), ("n2", "voice"))

    def test_advertised_setting_key_wins_over_another_nodes_name(self):
        with MockNanoGPT() as mock:
            mock.script("POST", "/api/v1/chat/completions", chat_response("ok"))
            wf = Workflow.from_dict({"nodes": [
                {"id": "draft", "type": "llm", "name": "writer",
                 "fields": {"model": "draft-original", "prompt": "draft"}},
                {"id": "writer", "type": "llm", "name": "Final.Writer",
                 "fields": {"model": "writer-original", "prompt": "writer"}},
            ]}, api_key="fixture", base_url=mock.base_url)
            self.assertIn("writer.model", {s.key for s in wf.settings})
            wf.run(settings={"  WRITER.MODEL  ": "updated"})
            picked = resolve_setting_key(wf.settings, " Final.Writer.MODEL ", wf.graph)
            self.assertEqual(picked.key, "writer.model")
            requests = mock.requests_to("/api/v1/chat/completions")
        self.assertEqual({req.json["messages"][-1]["content"]: req.json["model"] for req in requests},
                         {"draft": "draft-original", "writer": "updated"})

    def test_wired_node_address_does_not_fall_back_to_another_nodes_name(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": "draft", "type": "llm", "name": "writer", "fields": {"model": "draft"}},
            {"id": "writer", "type": "llm", "name": "Finisher", "fields": {"model": "writer"}},
            {"id": "model_name", "type": "text", "fields": {"text": "wired-model"}},
        ], "links": [
            {"id": "l", "from": {"node": "model_name", "port": "text"},
             "to": {"node": "writer", "port": "model"}},
        ]}, api_key="fixture")
        self.assertNotIn("writer.model", {s.key for s in wf.settings})
        for key in (" WRITEr.MODEL ", "Finisher.model"):
            with self.subTest(key=key), self.assertRaisesRegex(NanoodleError, "wired"):
                resolve_setting_key(wf.settings, key, wf.graph)

    def test_case_colliding_node_ids_keep_their_exact_addresses(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": "chapter.writer", "type": "llm", "fields": {"model": "model-a"}},
            {"id": "chapter.Writer", "type": "llm", "fields": {"model": "model-b"}},
        ]}, api_key="fixture")
        for key in ("chapter.writer", "chapter.Writer"):
            with self.subTest(key=key):
                self.assertEqual(resolve_setting_key(wf.settings, key + ".MODEL", wf.graph).node_id, key)
        with self.assertRaisesRegex(NanoodleError, r"ambiguous.*chapter\.writer\.model.*chapter\.Writer\.model"):
            resolve_setting_key(wf.settings, "chapter.WRITER.model", wf.graph)

    def test_image_size_options_match_the_app(self):
        # ground truth play.html SIZES — no invented values, 'auto' included
        wf = Workflow.from_dict({"nodes": [
            {"id": "n1", "type": "image", "fields": {"model": "m", "prompt": "p"}}]},
            api_key="k")
        size = next(s for s in wf.settings if s.field == "size")
        self.assertEqual(size.options, ["1024x1024", "1024x1536", "1536x1024", "auto"])

    def test_custom_civitai_air_setting_surfaces(self):
        wf = Workflow.from_dict({"nodes": [
            {"id": "n1", "type": "image",
             "fields": {"model": "custom-civitai", "prompt": "p",
                        "customCivitaiAir": "urn:air:x"}}]}, api_key="k")
        keys = {s.key for s in wf.settings}
        self.assertIn("n1.customCivitaiAir", keys)


if __name__ == "__main__":
    unittest.main()
