"""The checks before a run where the shared cases in conformance/cases cannot look."""

import re
import unittest

from nanoodle import NanoodleError, estimate_graph_cost
from nanoodle.graph import NODE_TYPES, Graph, Link, Node, WireIndex
from nanoodle.link_only import sure_links
from nanoodle.missing_outputs import is_still_render
from nanoodle.model3d_request import glb_setting
from nanoodle.model_needs import check_needs, check_port_cap
from nanoodle.open_options import check_each_option
from nanoodle.picture_sets import Settled
from tests._util import MockedTest

FILE, LINK, OWN = "data:video/mp4;base64,AAAA", "https://cdn.example/v.mp4", "http://192.168.1.2/v.mp4"


def graph_of(steps, links):
    """(a graph, its wires) of steps {id: (type, fields)} in run order and wires "from>to.port"."""
    wires = [Link("w%d" % i, source, "out", *target.split("."))
             for i, (source, target) in enumerate(link.split(">") for link in links)]
    return Graph({nid: Node(nid, ntype, dict(*fields)) for nid, (ntype, *fields) in steps.items()}, wires, []), (
        WireIndex(wires))


def link_at(steps, links, pending=(), port="video"):
    """What kind of link comes to this port of the step "n"."""
    graph, wires = graph_of({**steps, "n": ("cleanvoice",)}, links)
    settled = {nid: Settled(node, {field for owner, field in pending if owner == nid}) for nid, node in graph.nodes.items()}
    return sure_links(list(graph.nodes), settled, wires.arriving, lambda link: link == OWN,
                      lambda node: node.type == "tts", lambda link: True)("n", port)


class SureLinksTest(unittest.TestCase):
    def test_every_step_that_makes_a_file_here_is_known_to_make_one(self):
        # These hand on what they hold or what comes in, or call a server.
        other = {"upload", "aupload", "vupload", "mupload", "trimvideo", "endpoint"}
        for ntype, spec in NODE_TYPES.items():
            if spec.get("network") or not any(kind in ("image", "audio", "video") for _port, kind in spec["outputs"]):
                continue
            with self.subTest(ntype):
                self.assertEqual(link_at({"a": (ntype,)}, ["a>n.video"]), None if ntype in other else "file")

    def test_a_file_is_certain_only_when_every_way_to_it_brings_one(self):
        held, linked = ("vupload", {"video": FILE}), ("vupload", {"video": LINK})
        self.assertEqual(link_at({"a": held}, ["a>n.video"]), "file")
        self.assertEqual(link_at({"a": linked}, ["a>n.video"]), "https")
        self.assertIsNone(link_at({"a": held}, ["a>n.video"], {("a", "video")}))
        self.assertEqual(link_at({"a": held, "b": linked}, ["a>n.video", "b>n.video"]), "https")    # the best of several
        self.assertEqual(link_at({"a": held, "b": ("combine",)}, ["a>n.video", "b>n.video"]), "file")
        # A Speech step joins the parts of a long text into a file.
        self.assertEqual(link_at({"a": ("tts",)}, ["a>n.video"]), "file")
        self.assertIsNone(link_at({"a": ("music",)}, ["a>n.video"]))
        # A paid step gets the file behind it.
        self.assertEqual(link_at({"a": ("vupload", {"video": OWN})}, ["a>n.video"]), "file")

        def cut(source, start, pending=(), wired=()):
            return link_at({"a": source, "w": ("text",), "t": ("trimvideo", {"start": start})},
                           ["a>t.video", "t>n.video", *wired], pending)
        self.assertIsNone(cut(linked, "0.009"))
        self.assertEqual(cut(linked, "0.01"), "file")
        self.assertIsNone(cut(linked, "2", {("t", "start")}, ["w>t.start"]))
        self.assertEqual(cut(linked, "2", (), ["w>t.start"]), "file")       # the text of the wire is known
        self.assertEqual(cut(held, ""), "file")


class StillRenderTest(unittest.TestCase):
    def test_a_stack_is_a_still_picture_only_when_it_is_sure_to_have_one_pose(self):
        def still(fields, source, pending=()):
            graph, wires = graph_of({"s": source, "r": ("sprite-stack-render", fields)}, ["s>r.sheet"])
            return is_still_render("r", graph, wires.inbound, lambda nid, field: (nid, field) in pending)
        self.assertTrue(still({}, ("slice-3d",)))
        self.assertTrue(still({}, ("slice-3d", {"frames": "1"})))
        self.assertFalse(still({"turntable": "true"}, ("slice-3d",)))
        self.assertFalse(still({}, ("slice-3d", {"frames": "8"})))
        self.assertFalse(still({}, ("slice-3d",), {("s", "frames")}))
        self.assertFalse(still({}, ("slice-3d",), {("r", "turntable")}))
        self.assertFalse(still({}, ("upload", {"image": FILE})))     # the picture can be a strip of poses


class OpenOptionsTest(unittest.TestCase):
    def test_up_to_500_sets_of_open_options_are_tried(self):
        menu = {"type": "select", "options": [{"value": value} for value in "1234"]}
        catalog = {"video": [{"id": "m1", "supported_parameters": {"parameters": dict.fromkeys("abcd", menu)}}]}
        node = Node("n", "tvideo", {"model": "m1", "modelOpts": {"a": "4"}})

        def tried(keys, works=lambda options: False):
            """(how many sets, the message of the failure)"""
            seen = []

            def check(options):
                seen.append(options)
                if not works(options):
                    raise NanoodleError("refused %s" % options)
            try:
                check_each_option(node, ["modelOpts." + key for key in keys], catalog, check)
            except NanoodleError as error:
                return len(seen), str(error)
            return len(seen), ""
        saved = "refused {'a': '4'}"
        self.assertEqual(tried(""), (1, saved))
        # The saved value first, and its problem is the one that is told.
        self.assertEqual(tried("a"), (5, saved))
        self.assertEqual(tried("abc"), (125, saved))
        self.assertEqual(tried("abcd"), (0, ""))        # 625 are left to the turn of the step
        self.assertEqual(tried("ab", lambda options: options["a"] == "2" and options.get("b") == "3")[1], "")


class MeshTest(unittest.TestCase):
    def test_the_file_that_a_next_step_opens_is_asked_for(self):
        render, game = ("GLB", "GLTF"), ("GLB",)

        def choice(*options, **more):
            return {"type": "select", "options": [{"value": value} for value in options], "default": options[0], **more}

        def setting(param, readers, options=None, model="m1"):
            catalog = {"model3d": [{"id": model, "supported_parameters": {"parameters": {"target_formats": param}}}]}
            found = glb_setting(options or {}, catalog, model, [("Next", reads) for reads in readers])
            return found and found[1]
        self.assertEqual(setting(choice("FBX", "glb", "GLTF"), [render]), "glb")
        self.assertEqual(setting(choice("FBX", "GLTF"), [render]), "GLTF")
        self.assertIsNone(setting(choice("FBX", "GLTF"), [game]))
        self.assertEqual(setting(choice("FBX", "GLTF"), [game, render]), "GLTF")
        self.assertIsNone(setting(choice("FBX", "GLB"), []))
        self.assertEqual(setting(choice("fbx", "gltf", type="multiselect", default=["fbx"]), [render]), ["fbx", "gltf"])
        # A quad mesh is an FBX whatever is asked for.
        self.assertIsNone(setting(choice("FBX", "GLTF"), [render], {"quad": True}, "tripo3d/p2"))
        self.assertEqual(setting(choice("FBX", "GLTF"), [render], {"quad": "false"}, "tripo3d/p2"), "GLTF")


class ModelNeedsTest(unittest.TestCase):
    def test_text_alone_requires_positive_evidence_and_no_reference_inputs(self):
        text = {"id": "m", "architecture": {"modality": "text->video"},
                "capabilities": {"text_to_video": True, "image_to_video": False}}
        for arch in (text["architecture"], {"input_modalities": ["text"]}):
            with self.assertRaisesRegex(NanoodleError, "Use it on the Text→Video step"):
                check_needs("ivideo", {**text, "architecture": arch})
        check_needs("tvideo", text)
        for change in (
                {"architecture": {}}, {"capabilities": {"text_to_video": True}}, {"i2v": True},
                {"capabilities": {"text_to_video": 1, "image_to_video": False}},
                {"architecture": {"modality": "text->video", "input_modalities": ["text", "image"]}},
                {"tags": ["Image-to-video"]}, {"id": "acme/reference-to-video"},
                {"supported_parameters": {"photoUrl": {}}},
                {"supported_parameters": {"parameters": {"first": {"aliases": ["imageUrl"]}}}},
                {"supported_parameters": {"mode": {"options": ["reference-to-video"]}}},
                {"supported_parameters": {"generation_mode": {"options": [{"value": "image-to-video"}]}}},
                {"pricing": {"included_reference_images": 1}}):
            with self.subTest(change=change):
                check_needs("ivideo", {**text, **change})

    def test_an_avatar_or_clip_input_overrides_an_otherwise_text_only_declaration(self):
        flags = {"text_to_video": True, "image_to_video": False}
        text = {"id": "m", "architecture": {"input_modalities": ["text"]},
                "supported_parameters": {"save_audio": {}, "enable_audio": {}}}
        for ntype, flag, alternates in (
                ("lipsync", "audio_input", ({"tags": ["lip_sync"]}, {"id": "voice-avatar"},
                                            {"supported_parameters": {"left_audio": {}}},
                                            {"supported_parameters": {"track": {"aliases": ["sourceVoiceUrl"]}}})),
                ("vedit", "video_to_video", ({"supported_tasks": ["generate", "extend"]},
                                             {"supported_parameters": {"mode": {"options": ["motion-control"]}}},
                                             {"supported_parameters": {"input_video_data_url": {}}},
                                             {"supported_parameters": {"clip": {"aliases": ["videoUrl"]}}}))):
            check_needs(ntype, {**text, "capabilities": flags})
            row = {**text, "capabilities": {**flags, flag: False}}
            with self.assertRaisesRegex(NanoodleError, "Use it on the Text→Video step"):
                check_needs(ntype, row)
            for change in alternates:
                with self.subTest(step=ntype, change=change):
                    check_needs(ntype, {**row, **change})

    def test_incompatible_jobs_have_no_price(self):
        def price(ntype, row):
            graph = {"nodes": [{"id": "v", "type": ntype, "fields": {"model": "m"}}], "links": []}
            catalog = {"video": [{"id": "m", "pricing": {"per_video": .05}, **row}]}
            return estimate_graph_cost(graph, catalog).items[0]["usd"]

        for row in ({"architecture": {"modality": "video+audio->video"}},
                    {"supported_parameters": {"videoUrl": {"required": True}}},
                    {"supported_parameters": {"parameters": {"task": {"options": [{"value": "edit"}]}}}}):
            with self.subTest(row=row):
                for ntype in ("tvideo", "ivideo", "lipsync"):
                    self.assertIsNone(price(ntype, row))
                self.assertEqual(price("vedit", row), .05)
        text = {"architecture": {"input_modalities": ["text"]},
                "capabilities": {"text_to_video": True, "image_to_video": False, "video_to_video": False,
                                 "audio_input": False}}
        for ntype in ("ivideo", "vedit", "lipsync"):
            self.assertIsNone(price(ntype, text))
        self.assertEqual(price("tvideo", text), .05)
        self.assertEqual(price("ivideo", {**text, "tags": ["reference-to-video"]}), .05)
        voice = {"architecture": {"modality": "image+audio->video"}}
        for ntype in ("tvideo", "ivideo", "vedit"):
            self.assertIsNone(price(ntype, voice))
        self.assertEqual(price("lipsync", voice), .05)
        image = {"architecture": {"modality": "image->video"},
                 "capabilities": {"text_to_video": False, "image_to_video": True}}
        self.assertIsNone(price("tvideo", image))
        self.assertEqual(price("ivideo", image), .05)
        photo = {"description": "Animate a subject using a reference photo."}
        for ntype in ("tvideo", "ivideo", "vedit", "lipsync"):
            self.assertIsNone(price(ntype, photo))
        self.assertEqual(price("tvideo", {**photo, "supported_parameters": {"photoUrl": {}}}), .05)

    def test_wires_count_and_not_the_numbers_of_their_ports(self):
        def over(cap, *wired):
            try:
                check_port_cap(wired, cap, "M", str, "image")
                return ""
            except NanoodleError as error:
                return str(error)
        self.assertEqual(over(2, "ref9", "ref"), "")
        self.assertIn("limit for M is 2. Remove the wire to “ref12”", over(2, "ref12", "ref", "ref2"))
        self.assertIn("can’t send “ref3” to M", over(0, "ref3"))

    def test_the_step_that_a_refusal_names_takes_the_model(self):
        def video(modality, flags, **more):
            kinds = ("text_to_video", "image_to_video", "video_to_video", "audio_input")
            return {"id": "m", "architecture": {"modality": modality}, "capabilities": {
                kind: kind in flags for kind in kinds}, **more}
        lengthen = {"parameters": {"task": {"options": [{"value": "extend"}]}}}
        avatar = "Avatar / lipsync"
        rows = (
            (("image", "edit"), {"id": "acme/upscaler"}, {"image": "Edit"}),
            (("image", "edit"), {"id": "acme/inpainting"}, {"image": "Inpaint", "edit": "Inpaint"}),
            ((), video("image+audio->video", ("image_to_video", "audio_input"), tags=["avatar", "Audio-Driven"]),
             {"tvideo": avatar, "ivideo": avatar, "vedit": avatar}),
            ((), video("image->video", ("image_to_video",)), {"tvideo": "Image→Video"}),
            ((), video("image+video->video", ("image_to_video", "video_to_video")),
             {"tvideo": "Video edit", "ivideo": "Video edit", "lipsync": "Video edit"}),
            ((), video("text->video", ("text_to_video", "video_to_video"), supported_parameters=lengthen),
             {"tvideo": "Video edit", "ivideo": "Video edit", "lipsync": "Video edit"}),
            ((), video("text+image->video", ("text_to_video", "image_to_video")), {}))
        for steps, row, expected in rows:
            named = {}
            for ntype in steps or ("tvideo", "ivideo", "vedit", "lipsync"):
                try:
                    check_needs(ntype, row)
                except NanoodleError as error:
                    named[ntype] = re.search(r"Use it on the (.+) step\.$", str(error))[1]
            with self.subTest(row["id"]):
                self.assertEqual(named, expected)
                # Never the step that was refused itself.
                self.assertTrue({NODE_TYPES[ntype]["title"] for ntype in named}.isdisjoint(named.values()))


class WholeRunTest(MockedTest):
    """Workflows that broke when the checks met each other."""

    def refusal(self, nodes, links, **opts):
        """How a run is refused, having asked for nothing."""
        with self.assertRaises(NanoodleError) as caught:
            self.wf_dict({"nodes": nodes, "links": [
                {"id": "w%d" % i, "from": dict(zip(("node", "port"), source.split("."))),
                 "to": dict(zip(("node", "port"), target.split(".")))}
                for i, (source, target) in enumerate(link.split(" > ") for link in links)]}, **opts).run()
        self.assertEqual(self.mock.requests, [])
        return caught.exception.code, str(caught.exception)

    def test_a_file_that_the_model_does_not_take_is_named_before_its_size_is_asked_for(self):
        code, message = self.refusal(
            [{"id": "u", "type": "aupload", "fields": {"audio": "data:audio/mpeg;base64,SUQz"}},
             {"id": "n", "type": "tvideo", "fields": {"model": "m", "prompt": "waves"}}], ["u.audio > n.refaudio"],
            catalog={"video": [{"id": "m", "name": "M", "capabilities": {"text_to_video": True}}]})
        self.assertEqual(code, "unsupported-model-input")
        self.assertIn("nanoodle can’t send “ref audio” to M", message)

    def test_a_writer_cannot_supply_a_missing_port_or_make_the_model_take_the_picture(self):
        for ntype, row, needs in (
                ("lipsync", {"architecture": {"modality": "video+audio->video"}}, "needs a video"),
                ("ivideo", {"architecture": {"modality": "text->video"},
                            "capabilities": {"text_to_video": True, "image_to_video": False}}, "takes text only")):
            for wired in (False, True):
                with self.subTest(step=ntype, options=wired):
                    links = ["face.text > clip.image"]
                    if ntype == "lipsync":
                        links.append("voice.text > clip.audio")
                    if wired:
                        links.append("writer.text > clip.modelOpts")
                    code, message = self.refusal(
                        [{"id": "writer", "type": "llm", "fields": {"model": "chat", "prompt": "Settings"}},
                         {"id": "face", "type": "text", "fields": {"text": "https://cdn.example/face.png"}},
                         {"id": "voice", "type": "text", "fields": {"text": "https://cdn.example/sound.wav"}},
                         {"id": "clip", "type": ntype, "fields": {"model": "m", "prompt": "Nod"}}],
                        links, catalog={"video": [{"id": "m", **row}]})
                    self.assertEqual(code, "unsupported-model-input")
                    self.assertIn(needs, message)


if __name__ == "__main__":
    unittest.main()
