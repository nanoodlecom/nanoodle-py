"""Which inputs take all the pictures of a step at once. What goes out is in
conformance/cases/run/whole-picture-lists.json. Twin of nanoodle-js tests/picture-lists.test.mjs."""

import json
import re
import unittest
from pathlib import Path

from nanoodle import NanoodleError
from nanoodle.graph import Node
from nanoodle.model3d_request import plan_pictures
from nanoodle.picture_lists import takes_list
from nanoodle.picture_sets import count_pictures


def views(mid, description, least=2):
    return {"id": mid, "supported_parameters": {"parameters": {"images": {
        "type": "array", "minItems": least, "maxItems": 3, "description": description}}}}


CATALOG = {"model3d": [views("loose", "Pictures of one object."), views("sides", "Ordered views: front, left, back."),
                       {"id": "single"}, views("three", "", 3)]}


class TakesListTest(unittest.TestCase):
    def test_the_inputs_of_every_step_type_that_take_a_whole_list(self):
        nodes = json.loads(Path(__file__).parents[1].joinpath("conformance", "nodes.json").read_text("utf-8"))["nodes"]
        taking = {}
        for ntype, step in nodes.items():
            ports = step["inputPorts"] + [re.sub(r"\\d\*\$$", "2", family[1:]) for family in step["inputPortFamilies"]]
            taking[ntype] = " ".join(port for port in ports if takes_list(Node("n", ntype, {"model": "single"}), port, CATALOG))
        self.assertEqual({ntype: ports for ntype, ports in taking.items() if ports}, {
            "animated": "image2", "build3d": "image2", "composite": "image2", "decide": "img2", "draw2d": "image2", "edit": "image2",
            "endpoint": "audio image text video", "game": "image2", "ivideo": "middle2 ref2 refaudio2 refvideo2",
            "llm": "img2", "trainnet": "image2", "tvideo": "ref2 refaudio2 refvideo2", "vedit": "ref2 refaudio2 refvideo2"})

    def test_a_3d_model_takes_a_list_where_its_pictures_have_no_fixed_sides_and_one_picture_as_the_reference(self):
        # A model that no list has: the step then refuses the list, and pays for no result that lacks a picture.
        for model, port, takes in (("loose", "image", True), ("loose", "image3", True), ("loose", "reference", False),
                                   ("sides", "image", False), ("single", "image", False), ("unknown", "image", True)):
            with self.subTest(model=model, port=port):
                self.assertIs(takes_list(Node("n", "model3d", {"model": model}), port, CATALOG), takes)


class PlanTest(unittest.TestCase):
    def plan(self, model, counts):
        return plan_pictures(CATALOG, model, counts, False, False)

    def test_the_pictures_of_the_lists_go_out_one_after_the_other_up_to_the_limit_of_the_model(self):
        for model, counts, image, sent, left in (
                ("loose", {1: 2, 2: 1}, None, [(1, 0), (1, 1), (2, 0)], 0),
                ("loose", {4: 2, 1: 2}, None, [(1, 0), (1, 1), (4, 0)], 1),
                ("sides", {1: 5, 2: 1}, None, [(1, 0), (2, 0)], 0),
                ("single", {1: 5}, 1, [], 0)):
            with self.subTest(model=model, counts=counts):
                plan = self.plan(model, counts)
                self.assertEqual((plan.image, [(view.port, view.nth) for view in plan.views], plan.left), (image, sent, left))

    def test_before_a_run_a_list_that_nobody_can_count_is_one_picture_for_sure_and_can_be_more(self):
        self.assertEqual(count_pictures(2, {"image": 3}), (4, 4))
        self.assertEqual(count_pictures(1, {"image": 0}), (1, 2))
        with self.assertRaises(NanoodleError) as caught:
            self.plan("three", {1: 1, 2: 1})
        self.assertEqual(caught.exception.code, "missing-input")
        self.assertEqual(len(self.plan("three", {1: 0, 2: 1}).views), 2)    # it can bring the third one that this model needs
        self.assertEqual(self.plan("three", {1: 0}).image, 1)


if __name__ == "__main__":
    unittest.main()
