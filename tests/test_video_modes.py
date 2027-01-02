"""What the shared cases do not show of the jobs of video models: the words of a guess, strict prices, and which steps
wait for the list. Twin of nanoodle-js tests/video-modes.test.mjs."""

import struct
import unittest

from nanoodle import NanoodleError, estimate_graph_cost
from nanoodle.graph import Node
from nanoodle.media import make_data_url
from nanoodle.shot_list import json_list
from nanoodle.sound_limit import check_held_length
from nanoodle.video_jobs import needs_video_list


def pick(*values):
    return {"type": "select", "default": values[0], "options": [{"value": value} for value in values]}


def row(mid, parameters, pricing):
    return {"id": mid, "supported_parameters": {"parameters": parameters}, "pricing": pricing,
            "capabilities": {"audio_input": True, "image_to_video": True}}


TALKS = {"mode": pick("auto", "talking-avatar"), "resolution": pick("1080p", "720p")}
VIDEO = [
    row("seedance", TALKS, {"per_second_by_resolution": {"720p": 0.3, "1080p": 0.9}, "talking_avatar": {
        "per_second_by_resolution": {"720p": 0.5}, "billing": "max(4, ceil(audio))", "max_duration": 120}}),
    row("wan", TALKS, {"talking_avatar_per_second_by_resolution": {"720p": 0.1}, "maximum_billable_duration": 45}),
    row("p-video", {"generation_mode": pick("auto", "talking-avatar", "lipsync"), "video": {}, "audio": {
        "description": "Talking Avatar follows the supplied audio for 1–180 seconds; Lipsync dubs up to 60 seconds."}},
        {"per_second": 0.04, "lipsync": {"per_second": 0.025}}),
    row("shots", {"duration": pick("5", "7"), "multi_prompt": {
        "type": "text", "description": "Use either prompt or multi_prompt."}}, {"per_second": 0.1}),
    row("layout", {"mode": pick("upscale", "layout-to-render"), "reference_image_url": {}}, {"modes": {"layout-to-render": {
        "unit": "output_video_second", "per_second_by_output_short_side": {"up_to_1080": 0.2},
        "minimum_billable_seconds": 1}}})]
SOURCES = {"image": ("upload", "image", {}), "audio": ("aupload", "audio", {"duration": "8"}),
           "video": ("vupload", "video", {"duration": "6.5"}), "look": ("upload", "image", {})}


def wav(seconds):
    size = round(8000 * seconds)
    data = (b"RIFF" + struct.pack("<I", 36 + size) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 8000, 1, 8)
            + b"data" + struct.pack("<I", size) + bytes(size))
    return make_data_url(data, "audio/wav")


def priced(ntype, fields, ports, strict=False, **sources):
    wires = {port: sources.get(port) or SOURCES[port] for port in ports}
    graph = {"nodes": [*({"id": port, "type": kind, "fields": own} for port, (kind, _out, own) in wires.items()),
                       {"id": "n", "type": ntype, "fields": {"prompt": "p", **fields}}],
             "links": [{"id": port, "from": {"node": port, "port": out}, "to": {"node": "n", "port": port}}
                       for port, (_kind, out, _own) in wires.items()]}
    item = next(item for item in estimate_graph_cost(graph, {"video": VIDEO}, strict=strict).items if item["node_id"] == "n")
    return item["usd"] and round(item["usd"], 6), item.get("guesses") or []


class VideoModesTest(unittest.TestCase):
    def test_a_talking_portrait_has_a_sure_price_also_for_a_host_that_takes_no_guesses(self):
        for strict in (False, True):
            with self.subTest(strict=strict):
                self.assertEqual(priced("lipsync", {"model": "seedance", "resolution": "1080p", "duration": "6"},
                                        ["image", "audio"], strict), (4, []))
                self.assertEqual(priced("lipsync", {"model": "p-video"}, ["image", "audio"], strict), (0.32, []))

    def test_a_talking_portrait_bills_the_held_voice_even_with_a_stale_duration(self):
        def portrait(strict, **fields):
            return priced("lipsync", {"model": "seedance", "resolution": "1080p"}, ["image", "audio"], strict,
                          audio=("aupload", "audio", fields))

        for strict in (False, True):
            with self.subTest(strict=strict):
                self.assertEqual(portrait(strict, audio=wav(8.15)), (4.5, []))
                self.assertEqual(portrait(strict, audio=wav(8.15), duration="3"), (4.5, []))
                self.assertEqual(portrait(strict, audio=wav(0.25), duration="9"), (2, []))
                self.assertEqual(portrait(strict, audio="https://m.example/voice.wav", duration="8.15"), (4.5, []))
                self.assertEqual(portrait(strict, audio="https://m.example/voice.wav"), (
                    None if strict else 2.5, ["the price follows the length of the voice, which is not known"]))

    def test_dubbing_bills_the_shorter_of_the_clip_and_the_held_voice(self):
        dub = {"model": "p-video", "modelOpts": {"generation_mode": "lipsync"}}
        for seconds, price in ((3.25, 0.1), (8.15, 0.175)):
            with self.subTest(seconds=seconds):
                audio = ("aupload", "audio", {"audio": wav(seconds), "duration": "3"})
                self.assertEqual(priced("vedit", dub, ["video", "audio"], audio=audio), (price, []))

    def test_a_guess_says_what_is_not_known(self):
        dub = {"model": "p-video", "modelOpts": {"generation_mode": "lipsync"}}
        self.assertEqual(priced("vedit", dub, ["video", "audio"], video=("vupload", "video", {})), (
            0.2, ["the price follows the length of the clip or its sound, which is not known"]))
        self.assertEqual(priced("vedit", {"model": "layout", "modelOpts": {"mode": "layout-to-render"}}, ["video", "look"]), (
            1.4, ["the price follows the size of the clip, which is not known, so 1080p is priced"]))
        self.assertEqual(priced("tvideo", {"model": "shots"}, ["multi_prompt"],
                                multi_prompt=("llm", "text", {"model": "m", "prompt": "p"})), (
            0.5, ["shots with durations of their own set the length of the clip, and nothing says yet what they are"]))

    def test_a_file_that_is_too_long_for_the_job_is_refused(self):
        def check(ntype, model, seconds, **opts):
            check_held_length(Node("n", ntype, {"model": model, "modelOpts": opts}),
                              {"image": "https://m.example/a.png", "audio": wav(seconds)}, {"video": VIDEO})
        for model, longest in (("seedance", 120), ("wan", 45), ("p-video", 180)):
            with self.subTest(model):
                check("lipsync", model, longest)
                with self.assertRaisesRegex(NanoodleError, "takes up to %d s" % longest) as caught:
                    check("lipsync", model, longest + 1)
                self.assertEqual(caught.exception.code, "unsupported-model-input")
        # The limit of a talking portrait is the one of the avatar step only: new lips end with the clip.
        check("vedit", "p-video", 200, generation_mode="lipsync")

    def test_only_jobs_that_need_the_entry_of_their_model_wait_for_the_list(self):
        # A pending model wire can select MAGIXX on any of the four video steps.
        for ntype in ("tvideo", "ivideo", "vedit", "lipsync"):
            self.assertTrue(needs_video_list(ntype, None, {}))
            self.assertTrue(needs_video_list(ntype, "magixx", {}))
        for model in ("bytedance/seedance-2.6", "bytedance/seedance-2.6-flash", "alibaba/happy-wan", "alibaba/happy-wan/prime",
                      "pruna-ai/p-video-2-pro/text-to-video"):
            with self.subTest(model):
                self.assertTrue(needs_video_list("lipsync", model, {}))
                self.assertFalse(needs_video_list("tvideo", model, {}))
        for ntype, opts, waits in (("lipsync", {"mode": "talking-avatar"}, True), ("vedit", {"generation_mode": "lipsync"}, True),
                                   ("vedit", {"mode": "layout-to-render"}, True), ("image", {"mode": "layout-to-render"}, False),
                                   ("lipsync", {"generation_mode": "single"}, False)):
            with self.subTest(ntype, **opts):
                self.assertIs(needs_video_list(ntype, "new", opts), waits)


class ShotListTest(unittest.TestCase):
    def test_a_list_of_shots_is_read_at_once_however_many_blanks_a_model_writes(self):
        for text in ("```json\n[1]\n```", "```[1]```", " \n```\u00a0[1]\u00a0``` "):
            with self.subTest(text):
                self.assertEqual(json_list(text), [1])
        for text in ("[1" + " " * 200_000 + "x", "```" + "\n" * 200_000 + "x", "[" * 600 + "]" * 600):
            self.assertIsNone(json_list(text))


if __name__ == "__main__":
    unittest.main()
