"""A director emits an entire plan. Only a control certain to consume it is refused before spending."""
import unittest
from copy import deepcopy

from nanoodle import NanoodleError, RunError, Workflow
from nanoodle.motion import check_motion
from nanoodle.motion_plan import read_plan, write_plan
from tests.harness import MockNanoGPT


def wire(source, target, port, output="text"):
    return {"from": {"node": source, "port": output}, "to": {"node": target, "port": port}}


class DirectorControlTest(unittest.TestCase):
    def setUp(self):
        self.server = MockNanoGPT().start()
        self.addCleanup(self.server.stop)

    def refusal(self, kind, field, settings, *, extra=(), links=(), refused="film"):
        nodes = [{"id": "first", "type": "llm", "fields": {"model": "chat", "prompt": "Describe the motion"}},
                 {"id": "d", "type": "motiondirector", "fields": {"model": "chat", "prompt": "Move"}},
                 *extra, {"id": "film", "type": kind, "fields": settings},
                 # If the control can be ignored, the run reaches this last preflight check.
                 {"id": "last", "type": "particles", "fields": {"effect": "invalid"}}]
        data = {"nodes": nodes, "links": [wire("d", "film", field), *links]}
        wf = Workflow.from_dict(data, api_key="test-key", base_url=self.server.base_url)
        saved = deepcopy(wf.graph.node("film").fields)
        with self.assertRaises(NanoodleError) as caught:
            wf.run()
        self.assertNotIsInstance(caught.exception, RunError)
        self.assertEqual((caught.exception.code, caught.exception.node_id), ("invalid-setting", refused))
        self.assertEqual(self.server.requests, [])
        self.assertEqual(wf.graph.node("film").fields, saved)
        return str(caught.exception)

    def test_every_active_control_matches_the_error_for_a_real_director_plan(self):
        plan = write_plan(read_plan())
        control_sets = {
            "animate2d": "path size travel aspect duration backdrop color density cycles seed",
            "particles": "aspect duration density cycles seed",
            "particlemorph": "aspect color mode backdrop fit scatter playback hold duration seed",
            "inktransition": "aspect color fit direction detail playback hold duration seed",
        }
        for kind, controls in control_sets.items():
            for field in controls.split():
                with self.subTest(kind=kind, field=field):
                    settings = {"effect": "stars"} if kind == "animate2d" else {}
                    end = kind == "particlemorph" and field == "fit"
                    pic = {"id": "pic", "type": "image", "fields": {"model": "draw", "prompt": "A tree"}}
                    message = self.refusal(kind, field, settings, extra=[pic] if end else [],
                                           links=[wire("pic", "film", "image2", "image")] if end else [])
                    with self.assertRaises(NanoodleError) as actual:
                        check_motion(kind, {**settings, field: plan}, known=lambda key: True,
                                     has=lambda key: end and key == "image2", sources=lambda key: ())
                    self.assertIn(str(actual.exception), message)

    def test_a_plan_or_disabled_layer_can_make_a_wire_irrelevant(self):
        for kind, field, settings in [
                ("animate2d", "path", {"path": "bad", "plan": "orbit"}),
                ("animate2d", "size", {"plan": {"size": 60}}),
                ("animate2d", "seed", {}),
                ("animate2d", "cycles", {"plan": {"effect": "stars"}, "effect": "none"}),
                ("particlemorph", "fit", {"word": "BLOOM"}),
                ("particlemorph", "scatter", {"plan": {"scatter": 20}}),
                ("inktransition", "duration", {"plan": {"duration": 2}})]:
            with self.subTest(kind=kind, field=field):
                self.refusal(kind, field, settings, refused="last")

    def test_a_pending_path_cannot_be_custom_if_it_is_a_directors_json(self):
        message = self.refusal("animate2d", "path", {"plan": {"points": [[0, 1, 2], [90, 3, 4]]}})
        self.assertIn("Choose drift", message)

    def test_a_pending_upload_only_guarantees_an_end_picture_if_required(self):
        for optional, expected in [(True, "last"), (False, "film")]:
            with self.subTest(optional=optional):
                pic = {"id": "pic", "type": "upload", "fields": {"optional": optional}}
                self.refusal("particlemorph", "fit", {}, extra=[pic], refused=expected,
                             links=[wire("first", "pic", "image"), wire("pic", "film", "image2", "image")])

    def test_ordinary_or_uncertain_writers_must_wait_for_their_text(self):
        for writers, certain in [(["motiondirector", "llm"], True), (["motiondirector"], False), (["text"], True)]:
            with self.subTest(writers=writers, certain=certain):
                sources = [("s", "text", kind) for kind in writers]
                check_motion("animate2d", {"size": "stale"}, known=lambda key: key != "size",
                             has=lambda key: False, sources=lambda key: sources if key == "size" else [],
                             sure=lambda key: certain)
