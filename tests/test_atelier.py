"""Spell and world designs. The only model answers here are scripted."""

import io
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from nanoodle import MediaRef, NanoodleError, NodeRun, RunError, RunResult, Workflow
from nanoodle.cli.report import inspect_report
from nanoodle.cli.save import ResultSaver
from nanoodle.estimate import node_unit_usd
from nanoodle.media import make_data_url
from nanoodle.preflight import plan_run
from tests.harness import MockNanoGPT, chat_response
from tests.test_makers import OPEN, OUR_PAGES, PNG, Played, asking, chat, needs_browser

HELIUM = "google/gemini-4-helium"
CATALOG = {"chat": [{"id": HELIUM, "pricing": {"prompt": 1, "completion": 2}}]}
LIGHTNING = '''--- a/design.json
+++ b/design.json
@@ -2 +2 @@
-  "spell": "portal",
+  "spell": "lightning",'''


def step(name, kind, **fields):
    return {"id": name, "type": kind, "fields": fields}


def director(name="d", **fields):
    return step(name, "artdirector", **{"model": HELIUM, "prompt": "Turn the portal into lightning.", **fields})


def wire(source, port, target, to):
    return {"from": {"node": source, "port": port}, "to": {"node": target, "port": to}}


def plan(nodes, *links, **settings):
    wf = Workflow.from_dict({"nodes": nodes, "links": list(links)})
    return plan_run(wf._copy_graph(), specs=wf.inputs, unlisted=wf._unlisted_inputs, setting_specs=wf.settings,
                    inputs=None, settings=settings, catalog=None, base_url=wf.base_url)


class DesignTest(unittest.TestCase):
    def refuse(self, code, message, nodes, *links, **settings):
        # Even an independent paid step at the start of the graph must not run.
        first = step("first", "llm", model=HELIUM, prompt="Write a line.")
        http = Mock(side_effect=AssertionError("unexpected request"))
        wf = Workflow.from_dict({"nodes": [first, *nodes], "links": list(links)}, api_key="test-key", http=http)
        with self.assertRaisesRegex(NanoodleError, message) as error:
            wf.run(settings=settings)
        self.assertEqual(error.exception.code, code)
        http.assert_not_called()

    def test_local_assets_and_their_plans(self):
        nodes = [step("b", "spellforge", plan={"frames": 6}), step("c", "livingworlds")]
        wf = Workflow.from_dict({"nodes": nodes})
        self.assertEqual(wf.inputs, [])
        self.assertEqual(wf.estimate().items, [])
        self.assertEqual([o.ports for o in wf.outputs], [
            ["image", "sheet", "layout", "plan", "report"],
            ["model", "image", "sheet", "map", "plan", "report"]])
        fields = {s.key: s for s in wf.settings}
        self.assertEqual(fields["b.plan"].default, '{"frames":6}')
        self.assertEqual((fields["b.duration"].min, fields["b.duration"].max), (0.5, 8))
        self.assertEqual(nodes[0]["fields"]["plan"], {"frames": 6})
        self.assertFalse(any(s.field in ("model", "prompt") for s in wf.settings))

    def test_only_complete_plan_and_palette_wires_hide_the_controls_they_replace(self):
        asset = step("a", "spellforge")

        def controls(*nodes, port="plan", output="plan"):
            wf = Workflow.from_dict({"nodes": [*nodes, asset], "links": [
                wire(n["id"], output if n["type"] != "text" else "text", "a", port) for n in nodes]})
            return {s.field for s in wf.settings if s.node_id == "a"}

        all_fields = controls()
        manual = step("t", "text", text='{"seed":3}')
        for source in (director(), step("p", "spellforge")):
            self.assertEqual(controls(source), set())
            self.assertEqual(controls(source, manual), all_fields - {"plan"})
        self.assertEqual(controls(manual), all_fields - {"plan"})
        for optional in (True, False):
            shown = controls(step("p", "upload", optional=optional), port="image", output="image")
            self.assertEqual("color" in shown, optional)
        self.assertNotIn("color", controls(step("p", "build3d"), port="image", output="image"))

    def test_one_text_edit_is_always_an_estimate(self):
        wf = Workflow.from_dict({"nodes": [director(prompt="A🌙🌙🌙", plan={"seed": 1})]})
        brief, = wf.inputs
        self.assertEqual((brief.key, brief.optional), ("Design brief", False))
        target = next(s for s in wf.settings if s.field == "target")
        self.assertEqual(target.options, ["spellforge", "livingworlds"])
        self.assertEqual(target.default, "spellforge")
        item, = wf.estimate(CATALOG).items
        self.assertFalse(item["exact"])
        self.assertAlmostEqual(item["usd"], (950 + (7 + len('{"seed":1}') + 2) // 4 + 2 * 500) / 1e6)
        self.assertEqual(wf.estimate(CATALOG, strict=True).usd, item["usd"])
        wired = Workflow.from_dict({"nodes": [step("a", "spellforge"), director(prompt="Go!", target="spellforge")],
                                    "links": [wire("a", "plan", "d", "plan")]})
        expected = 950 + (3 + len("<wired plan>") + 2) // 4 + 2 * 500
        self.assertAlmostEqual(wired.estimate(CATALOG).usd, expected / 1e6)

    def test_step_exports_keep_the_json_and_distinguish_a_world_map_from_a_game_picture(self):
        wf = Workflow.from_dict({"nodes": [director(), step("b", "livingworlds"),
                                           step("s", "spellforge"), step("g", "game")]})
        image = MediaRef(PNG)
        model = MediaRef(make_data_url(b"glTF", "model/gltf-binary"))
        nodes = {}
        for name, values in (("d", {"plan": "{}"}),
                             ("b", {"model": model, "map": '{"version":1}', "plan": "{}"}),
                             ("s", {"image": image, "layout": "{}", "plan": "{}"}),
                             ("g", {"game": MediaRef(make_data_url(b"game", "text/html")), "map": image})):
            run = nodes[name] = NodeRun()
            run.status, run.out = "done", values
        result = RunResult({}, nodes, [], 0, True, None)
        with tempfile.TemporaryDirectory() as folder:
            saver = ResultSaver(wf, result, folder)
            saver.save_steps(wf.graph.nodes.values())
            self.assertEqual(saver.errors, [])
            for key, values in saver.step_files.items():
                for port, path in values.items():
                    if isinstance(nodes[key].out[port], str):
                        self.assertTrue(path.endswith(".json"))
                        self.assertEqual(Path(path).read_text("utf-8"), nodes[key].out[port])
            self.assertEqual(set(saver.extras["s"]), {"layout", "plan"})
            self.assertEqual(set(saver.extras["b"]), {"map", "plan"})
            self.assertEqual(saver.extras["g"]["map"][0], image)
            self.assertTrue(saver.step_files["g"]["map"].endswith(".png"))

    def test_blank_unknown_and_nontext_targets_never_fall_back_to_spells(self):
        message = "Choose Spell Forge or Living Worlds."
        for value in (None, "", "\ufeff", False, 0, "animate2d", "build3d", [], {}):
            with self.subTest(value=value):
                node = director(target=value)
                wf = Workflow.from_dict({"nodes": [node]})
                setting = next(s for s in inspect_report(wf)["settings"] if s["key"] == "d.target")
                self.assertEqual(setting["def"], value)
                for quote in (wf.estimate, lambda: node_unit_usd(node, CATALOG)):
                    with self.assertRaisesRegex(NanoodleError, message):
                        quote()
                self.refuse("invalid-setting", message, [node])
                self.refuse("invalid-setting", message, [director()], **{"d.target": value})

    def test_known_values_are_checked_before_the_first_request(self):
        for kind, fields, message in [
                ("spellforge", {"blendWith": "nimbus"}, "Choose blendWith"),
                ("spellforge", {"blend": 100.5}, "whole number"),
                ("livingworlds", {"forest": -1}, "whole number"),
                ("livingworlds", {"biome": []}, "Choose biome"),
                ("spellforge", {"duration": 0.49}, "number from 0.5 to 8"),
                ("spellforge", {"frames": 10.5}, "whole number"),
                ("spellforge", {"intensity": "high"}, "Spell Forge needs a number"),
                ("spellforge", {"seed": True}, "Spell Forge needs a number"),
                ("livingworlds", {"village": 101}, "whole number"),
                ("livingworlds", {"river": []}, "Living Worlds needs a number"),
                ("livingworlds", {"color": "#xyz"}, "accent color")]:
            with self.subTest(kind=kind, fields=fields):
                self.refuse("invalid-setting", message, [step("a", kind, **fields)])
        for value in ('{"s\\u0065ed":0,"seed":1}', '{"seed":"2"}', '{"seed":true}', '{"color":null}',
                      '{"spell":"PORTAL"}', '{"biome":"frost"}', '{"plan":{}}', "[]", "null", '{"frames":NaN}',
                      '{"color":"48c4ab"}', " " * 16385):
            with self.subTest(plan=value[:40]):
                self.refuse("invalid-setting", ".", [director(plan=value)])
        plan([step("a", "spellforge", spell=" TIDE ", duration=1.25, frames=1, plan={"frames": 4})])

    def test_a_retired_asset_never_starts_a_paid_character_build(self):
        retired = "creaturebreeder"
        node = step("a", retired, model=HELIUM, prompt="A water sprite.")
        wf = Workflow.from_dict({"nodes": [node]})
        self.assertEqual(wf.graph.node("a").type, retired)
        self.assertEqual(wf.graph.warnings[0].code, "unknown-node-type")
        self.assertEqual(wf.estimate(CATALOG).items, [])
        self.refuse("unknown-node-type", "unknown node type", [node])
        self.refuse("invalid-setting", "Choose Spell Forge or Living Worlds.", [director(target=retired)])
        self.refuse("invalid-setting", "Choose Spell Forge or Living Worlds.", [director()], **{"d.target": retired})
        with self.assertRaisesRegex(NanoodleError, "Choose Spell Forge or Living Worlds."):
            Workflow.from_dict({"nodes": [director(target=retired)]}).estimate(CATALOG)

    def test_build_3d_is_a_separate_chat_step_that_can_supply_a_palette(self):
        nodes = [step("model", "build3d", model=HELIUM, prompt="A water sprite."), step("s", "spellforge")]
        palette = wire("model", "image", "s", "image")
        plan(nodes, palette)
        wf = Workflow.from_dict({"nodes": nodes, "links": [palette]})
        item, = wf.estimate(CATALOG).items
        self.assertEqual((item["type"], item["kind"]), ("build3d", "chat"))
        self.assertGreater(item["usd"], 0)
        self.assertNotIn("s.color", {s.key for s in wf.settings})

    def test_files_stay_out_of_the_edit_request(self):
        message = "Art Director takes a text brief and a design plan. Connect artwork to the asset."
        for text in ("look at data:image/png;base64,aA==", "Blob:a"):
            self.refuse("invalid-input", message, [director(prompt=text)])
        self.refuse("no-model", "chat model", [director(model="")])
        self.refuse("missing-input", ".", [director(prompt="")])
        nodes = [step("a", "livingworlds"), director()]
        for port, to, problem in (("plan", "model", "plan input"), ("report", "plan", "design plan")):
            self.refuse("invalid-input", problem, nodes, wire("a", port, "d", to))
        self.refuse("invalid-target-port", "design setting", nodes, wire("a", "model", "d", "prompt"))
        self.refuse("invalid-target-port", "Palette image", nodes, wire("d", "plan", "a", "image"))
        self.refuse("unsupported-target-port", "target", nodes, wire("a", "report", "d", "target"))
        for port, text in (("prompt", "look at blob:art"), ("model", "data:geometry,raw")):
            self.refuse("invalid-input", message, [step("a", "text", text=text), director()],
                        wire("a", "text", "d", port))

    def test_generated_plans_match_the_effective_target_and_replace_local_controls(self):
        asset = step("a", "spellforge", spell="typo", frames=99)
        link = wire("d", "plan", "a", "plan")
        for source in (director(target="livingworlds"), step("d", "livingworlds")):
            self.refuse("invalid-setting", "matching asset", [source, asset], link)
        plan([director(), asset], link)
        plan([director(target=None), asset], link, **{"d.target": " SpellForge "})
        plan([director(), director("a")], link)
        self.refuse("invalid-setting", "matching asset", [director(), director("a")], link,
                    **{"a.target": "LivingWorlds"})
        motion = step("m", "motiondirector", model=HELIUM, prompt="Jump.")
        self.refuse("invalid-setting", "matching asset", [director(), motion], wire("d", "plan", "m", "plan"))
        self.refuse("invalid-setting", "matching asset", [motion, director()], wire("m", "text", "d", "plan"))
        self.refuse("invalid-setting", "needs a number", [director(), step("a", "spellforge", seed="bad")], link)
        self.refuse("invalid-setting", "Choose spell", [step("d", "text", text='{"seed":4}'), asset],
                    wire("d", "text", "a", "plan"))

    def test_wire_values_are_checked_and_the_sheet_needs_its_layout(self):
        self.refuse("invalid-setting", "whole number", [step("s", "text", text="7.5"), step("a", "spellforge")],
                    wire("s", "text", "a", "frames"))
        self.refuse("invalid-setting", "JSON design plan", [step("s", "text", text='{"biome":"frost"}'), director()],
                    wire("s", "text", "d", "plan"))
        nodes = [step("s", "spellforge"), step("a", "animate2d")]
        sheet, still, layout = (wire("s", "sheet", "a", "image"), wire("s", "image", "a", "image"),
                                wire("s", "layout", "a", "layout"))
        self.refuse("missing-input", "layout output from Spell Forge", nodes, sheet)
        self.refuse("missing-input", "sheet output of Spell Forge", nodes, still, layout)
        plan(nodes, sheet, layout)


@needs_browser
class MakerTest(unittest.TestCase):
    def local(self, nodes, *links):
        http = Mock(side_effect=AssertionError("local assets made a request"))
        wf = Workflow.from_dict({"nodes": nodes, "links": list(links)}, api_key="", http=http)
        with patch.dict(os.environ, OUR_PAGES):
            result = wf.run(max_concurrency=1)
        self.assertEqual(result.cost_usd, 0)
        http.assert_not_called()
        return {key: node.out for key, node in result.nodes.items()}

    def clips(self, out):
        raw = out["model"].bytes()
        self.assertEqual(struct.unpack("<4sII", raw[:12]), (b"glTF", 2, len(raw)))
        length, kind = struct.unpack("<I4s", raw[12:20])
        self.assertEqual(kind, b"JSON")
        model = json.loads(raw[20:20 + length])
        self.assertTrue(model["meshes"])
        for port in ("image", "sheet"):
            with Image.open(io.BytesIO(out[port].bytes())) as picture:
                self.assertEqual(picture.size, (1024, 1024))
                self.assertEqual(picture.getchannel("A").getextrema(), (0, 255))
        return {a["name"] for a in model["animations"]}

    def test_wired_palette_overrides_the_accent_and_the_plan_replays_the_same_world(self):
        png = io.BytesIO()
        Image.new("RGB", (16, 16), "#d14f9e").save(png, "PNG")
        results = self.local([step("swatch", "upload", image=make_data_url(png.getvalue(), "image/png")),
                              step("a", "livingworlds", biome="lagoon", seed=74, color="#ffeebc"),
                              step("b", "livingworlds", biome="frost", seed=99)],
                             wire("swatch", "image", "a", "image"), wire("a", "plan", "b", "plan"))
        original, replay = results["a"], results["b"]
        self.assertEqual(json.loads(original["plan"])["color"], "#d14f9e")
        self.assertEqual(original["plan"], replay["plan"])
        self.assertEqual(original["map"], replay["map"])
        self.assertEqual(original["model"].bytes(), replay["model"].bytes())

    def test_island_has_a_glb_and_matching_tile_and_height_grids(self):
        out = self.local([step("w", "livingworlds", biome="sakura", seed=271)])["w"]
        self.assertEqual(self.clips(out), {"Breeze"})
        self.assertEqual(json.loads(out["plan"])["biome"], "sakura")
        grid = json.loads(out["map"])
        self.assertTrue(grid["tiles"])
        for row, heights in zip(grid["tiles"], grid["heights"], strict=True):
            self.assertEqual(len(row), len(heights))
            self.assertLessEqual(set(row), grid["key"].keys())

    def test_spell_loop_has_distinct_transparent_frames_and_replay_timing(self):
        out = self.local([step("s", "spellforge", spell="portal", blendWith="lightning", blend=27,
                               frames=8, duration=1.25)])["s"]
        layout = json.loads(out["layout"])
        clip, = layout["clips"].values()
        self.assertEqual((clip["frames"], clip["seconds"], clip["loop"]), (8, 1.25, True))
        width, height = layout["cell"]
        with Image.open(io.BytesIO(out["sheet"].bytes())) as sheet:
            self.assertEqual(sheet.size, (8 * width, height))
            self.assertEqual(sheet.getchannel("A").getextrema()[0], 0)
            self.assertEqual(json.loads(sheet.text["nanoodle.sheet"]), layout)
            frames = [sheet.crop((i * width, 0, (i + 1) * width, height)).tobytes() for i in range(8)]
            self.assertGreater(len(set(frames)), 4)
        self.assertEqual(json.loads(out["plan"])["blendWith"], "lightning")

    def directed(self, first, second):
        self.server = MockNanoGPT().start()
        self.addCleanup(self.server.stop)
        self.server.script("POST", "/api/v1/chat/completions", chat_response(LIGHTNING, cost_usd=0.07))
        data = {"nodes": [first, second], "links": [wire("d", "plan", "a", "plan")]}
        wf = Workflow.from_dict(data, api_key="test-key", base_url=self.server.base_url)
        with patch.dict(os.environ, OUR_PAGES):
            return wf.run()

    def test_helium_edits_once_and_spell_forge_receives_the_complete_plan(self):
        run = self.directed(director(plan={"seed": 37}, reasoningEffort="high", temperature=1, maxTokens=8),
                            step("a", "spellforge", spell="obsolete", seed=10000))
        design = run.nodes["d"].out["plan"]
        self.assertEqual(json.loads(design),
                         {"spell": "lightning", "blendWith": "void", "blend": 0, "intensity": 65, "seed": 37,
                          "duration": 2, "frames": 16, "color": ""})
        self.assertEqual(run.nodes["a"].out["plan"], design)
        self.assertIn("lightning", json.loads(run.nodes["a"].out["layout"])["clips"])
        sent, = self.server.requests
        request = sent.json
        system, user = request["messages"]
        self.assertEqual(request, {"model": HELIUM, "temperature": 0, "reasoning_effort": "low",
                                   "messages": [system, user]})
        self.assertIn("design.json", system["content"])
        self.assertIn("Turn the portal into lightning.", user["content"])
        self.assertIn('"seed": 37', user["content"])
        self.assertEqual(run.cost_usd, 0.07)

    def test_conditional_sources_are_checked_when_a_plan_arrives(self):
        with self.assertRaises(RunError) as caught:
            self.directed(director(onError="skip"), director("a", target="livingworlds"))
        second = caught.exception.result.nodes["a"]
        self.assertEqual(second.code, "invalid-setting")
        self.assertIn("matching asset", second.error)
        self.assertEqual(len(self.server.requests), 1)

    def test_a_bad_diff_is_billed_once_without_a_repair(self):
        run = Played(kind="artdirector", chat=lambda _: LIGHTNING.replace("lightning", "unknown"), limits=(60, 120))
        self.assertEqual(run.code, "empty-result")
        self.assertIn("Choose spell", run.error)
        self.assertEqual((len(run.chats), run.result.cost_usd), (1, 0.5))

    def test_only_the_director_can_chat_and_it_cannot_read_or_render_files(self):
        one = chat(effort="low")
        for kind, messages, calls in (
                ("spellforge", [one], 0), ("livingworlds", [one], 0),
                ("artdirector", [OPEN], 0), ("artdirector", [{"type": "file", "port": "image", "id": 1}], 0),
                ("artdirector", [chat(effort="low", stream=True)], 0),
                ("artdirector", [chat(effort="low", model="repair")], 0),
                ("artdirector", [one, chat(effort="low", id=3)], 1)):
            with self.subTest(kind=kind, messages=messages):
                run = Played(asking(*messages), kind=kind, limits=(60, 120))
                self.assertIn("the loop page asked for what it may not have", run.error)
                self.assertEqual(len(run.chats), calls)


if __name__ == "__main__":
    unittest.main()
