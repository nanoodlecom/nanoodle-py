"""Network recipes and the Game job before it opens a browser."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from nanoodle import NanoodleError, Workflow
from nanoodle.cli.save import ResultSaver
from nanoodle.makers import _Host


def node(name, kind, **fields):
    return {"id": name, "type": kind, "fields": fields}


def link(source, port, target, field):
    return {"from": {"node": source, "port": port}, "to": {"node": target, "port": field}}


class GameNetworks(unittest.TestCase):
    def test_local_steps_need_no_tools_or_key_and_save_the_exact_recipe(self):
        wf = Workflow.from_dict({"nodes": [
            node("c", "collisionnet"), node("e", "effectsnet", style=" bloom ", seed="0099"),
            node("s", "steeringnet", style="  ", strength=100.0, seed=0),
        ]})
        self.assertEqual(wf.inputs, [])
        self.assertEqual(wf.estimate().items, [])
        self.assertEqual([out.ports for out in wf.outputs], [["network"]] * 3)
        with patch("nanoodle.preflight.check_tool", side_effect=AssertionError("unexpected tool")):
            run = wf.run(settings={"e.strength": "0"})
        self.assertEqual((run.cost_usd, run.cost_exact), (0, True))
        expected = {
            "c": '{"version":1,"kind":"collision","style":"rubber","strength":70,"seed":1}',
            "e": '{"version":1,"kind":"effects","style":"bloom","strength":0,"seed":99}',
            "s": '{"version":1,"kind":"steering","style":"seek","strength":100,"seed":0}',
        }
        with tempfile.TemporaryDirectory() as folder:
            saver = ResultSaver(wf, run, folder)
            saver.save_steps(wf.graph.nodes.values())
            self.assertFalse(saver.errors)
            for key, answer in expected.items():
                self.assertEqual(run.nodes[key].out, {"network": answer})
                path = Path(saver.step_files[key]["network"])
                self.assertEqual(path.suffix, ".json")
                self.assertEqual(path.read_text("utf-8"), answer)

    def test_text_can_override_all_controls_and_read_the_result(self):
        fields = {"style": "orbit", "seed": "9999", "strength": " 08 "}
        wf = Workflow.from_dict({
            "nodes": [node("s", "steeringnet", style="invalid", seed=False, strength=-1), node("j", "join"),
                      *(node(key, "text", text=text) for key, text in fields.items())],
            "links": [link("s", "network", "j", "a"), *(link(key, "text", "s", key) for key in fields)],
        })
        self.assertFalse(any(item.node_id == "s" for item in wf.settings))
        self.assertEqual(wf.run().nodes["j"].out["text"],
                         '{"version":1,"kind":"steering","style":"orbit","strength":8,"seed":9999}')

    def test_recipes_reach_game_outside_files_and_prompt(self):
        seen = []

        def capture(engine, step, inputs, on_cost):
            seen.append(_Host(engine, step, inputs, on_cost))
            return {"game": "data:text/html;base64,PGI+"}

        http = Mock(side_effect=AssertionError("unexpected provider request"))
        ports = ("collision", "effects", "steering", "voice")
        for active, fields in (((), {}), (ports[:1], {"voice": None}), (ports[:3], {"voice": "  "}), (ports, {"voice": ""})):
            game = node("g", "game", model="m", prompt="Build a pond.", networks="untrusted", **fields)
            wf = Workflow.from_dict({
                "nodes": [game, *(node(p, p + "net") for p in active)],
                "links": [link(p, "network", "g", p) for p in active],
            }, api_key="test-key", http=http)
            with patch("nanoodle.preflight.check_tool"), patch("nanoodle.makers.run_maker", capture):
                run = wf.run()
            host = seen.pop()
            self.assertEqual(host.files, {})
            self.assertEqual(host.job["ports"], [])
            self.assertEqual(host.job["prompt"], "Build a pond.")
            self.assertEqual("networks" in host.job, bool(active))
            self.assertEqual(host.job.get("networks", {}), {p: run.nodes[p].out["network"] for p in active})
        http.assert_not_called()

    def refuse(self, nodes, links, code, reason):
        http = Mock(side_effect=AssertionError("unexpected provider request"))
        paid = node("paid", "llm", model="m", prompt="Write one line")
        wf = Workflow.from_dict({"nodes": [paid, *nodes], "links": links}, api_key="test-key", http=http)
        with self.assertRaisesRegex(NanoodleError, reason) as problem:
            wf.run()
        self.assertEqual(problem.exception.code, code)
        http.assert_not_called()

    def test_refuse_bad_settings_before_an_independent_paid_step(self):
        for field, value, reason in [
            ("style", "Stone", "choose rubber, stone or gel"), ("style", [], "choose rubber"),
            ("strength", 1.5, "strength must"), ("strength", 101, "strength must"),
            ("seed", "1e2", "seed must"), ("seed", "0x10", "seed must"),
            ("seed", True, "seed must"), ("seed", "１", "seed must"), ("seed", -1, "seed must"),
        ]:
            self.refuse([node("n", "collisionnet", **{field: value})], [], "invalid-input", reason)
        self.refuse([node("n", "effectsnet"), node("t", "text", text="1.0")],
                    [link("t", "text", "n", "seed")], "invalid-input", "Effects Network: seed must")

    def test_only_matching_networks_feed_game(self):
        for kind, port in [("text", "text"), ("collisionnet", "network")]:
            self.refuse([node("s", kind), node("g", "game")], [link("s", port, "g", "effects")],
                        "invalid-target-port", "effects takes only the network output of Effects Network")
        self.refuse([node("p", "upload"), node("s", "steeringnet")], [link("p", "image", "s", "style")],
                    "invalid-target-port", "Connect text to this network setting")

    def test_trained_networks_travel_as_text_to_a_game_and_to_a_step_that_changes_one(self):
        seen = {}

        def capture(engine, step, inputs, on_cost):
            seen[step.id] = host = _Host(engine, step, inputs, on_cost)
            return {"network": '{"kind":"trained"}', "preview": "data:text/html;base64,PGI+"} if step.type == "trainnet" else {
                "game": "data:text/html;base64,PGI+"}

        kept = '{"version":1,"kind":"trained","title":"Kept"}'
        wf = Workflow.from_dict({
            "nodes": [node("kept", "text", text=kept), node("t", "trainnet", model="m", prompt="Calmer.", training="quick"),
                      node("g", "game", model="m", prompt="Sail.")],
            "links": [link("kept", "text", "t", "network"), link("t", "network", "g", "trained"), link("kept", "text", "g", "trained2")],
        }, api_key="test-key", http=Mock(side_effect=AssertionError("unexpected provider request")))
        with patch("nanoodle.preflight.check_tool"), patch("nanoodle.makers.run_maker", capture):
            run = wf.run()
        self.assertEqual(run.nodes["t"].out["network"], '{"kind":"trained"}')
        learns, plays = seen["t"], seen["g"]
        self.assertEqual((learns.job["ports"], learns.job["training"], learns.files), (["network"], "quick", {"network": [kept]}))
        self.assertEqual((plays.job["ports"], plays.files), ([], {}))
        self.assertEqual(plays.job["networks"], {"trained": '{"kind":"trained"}', "trained2": kept})

    def test_only_a_trained_network_fits_its_inputs(self):
        train = node("t", "trainnet", model="m", prompt="Waves.")
        for nodes, wire, reason in [
            ([node("s", "collisionnet"), node("g", "game")], ("s", "network", "g", "trained"), "trained takes only the network output of Train Network"),
            ([train, node("g", "game")], ("t", "guide", "g", "trained3"), "trained3 takes only the network output of Train Network"),
            ([train, node("g", "game")], ("t", "preview", "g", "game"), "connect the network output of Train Network to trained on Game"),
            ([train, node("g", "game")], ("t", "network", "g", "image"), "connect the network output of Train Network to trained on Game"),
            ([node("u", "upload"), train], ("u", "image", "t", "network"), "network takes only the network output of Train Network"),
        ]:
            with self.subTest(wire=wire):
                self.refuse(nodes, [link(*wire)], "invalid-target-port", reason)
        self.refuse([node("t", "trainnet", model="m")], [], "missing-input", "What should it learn")

    def test_game_voice_requires_a_network_wire(self):
        for voice in ([], [None], [""], {}, {"toString": "3"}, False, 0, "warm"):
            with self.subTest(voice=voice):
                game = node("g", "game", model="m", prompt="Build a pond.", voice=voice)
                self.refuse([game], [], "invalid-setting", "Connect Voice Network")
        self.refuse([node("t", "text", text='{"kind":"voice"}'), node("g", "game")],
                    [link("t", "text", "g", "voice")], "invalid-target-port", "network output of Voice Network")

    def test_voice_controls_and_lip_sync_choices_need_single_values(self):
        for kind, fields in (("voicenet", {"speaker": "warm", "delivery": "gentle", "pace": 100,
                                           "pronunciations": "Nyx = nicks"}),
                             ("lipsync3d", {"mode": "game", "expression": "neutral", "blink": True})):
            for key, valid in fields.items():
                for value in ([valid], [], [None], {"toString": valid}):
                    with self.subTest(kind=kind, key=key, value=value):
                        self.refuse([node("n", kind, **{key: value})], [], "invalid-setting", key)

    def test_valid_or_wired_lip_sync_mode_still_needs_a_face(self):
        for mode in (None, "  ", "recording", " game "):
            self.refuse([node("n", "lipsync3d", mode=mode, expression="happy", blink=False)],
                        [], "missing-input", "Connect a face rig")
        self.refuse([node("n", "lipsync3d", mode=["stale"]), node("t", "text", text="game")],
                    [link("t", "text", "n", "mode")], "missing-input", "Connect a face rig")
