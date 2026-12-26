"""Settings that used to get lost between the graph and the request: the language of speech, the
frame rate of a video and the shape of a picture. And an avatar's sound, which used to be cut.
Twin of nanoodle-js tests/dropped-settings.test.mjs. The kit has many more cases of these settings."""

import io
import math
import unittest

from PIL import Image

from tests._util import FAST, MockedTest
from tests.harness import binary_response
from tests.test_inline_images import PictureCase, inline, noise, opened, send
from tests.test_video_jobs import wav

from nanoodle import NanoodleError, Workflow
from nanoodle.iodef import SettingResolver, SettingSpec
from nanoodle.media import make_data_url, parse_data_url
from nanoodle.preflight import _apply_settings

PNG = make_data_url(b"\x89PNG\r\n\x1a\n", "image/png")
LINK = "https://cdn.example/i.png"


class SpeechTest(unittest.TestCase):
    HEYGEN = {"values": ["ar", "en"], "autodetect_when_omitted": True}

    def speak(self, language, listed, extra=None, **fields):
        """(the language that goes out or None, the notices)."""
        catalog = listed and {"audio": [{"id": "m", "supported_parameters": {"language": listed}}]}
        bodies, notices, _error = send("tts", {"language": language, "extraJson": extra, **fields}, {}, catalog,
                                       [(200, {"url": "https://cdn.example/a.mp3"})])
        self.assertEqual(len(bodies), 1)
        return bodies[0].get("language"), notices

    def test_a_chosen_language_goes_out_and_nothing_when_the_model_should_find_out(self):
        listed = {"values": ["Auto", "English", "French"], "default": "Auto"}
        self.assertEqual(self.speak(" French ", listed), ("French", []))
        for none in ("", "  ", None, 7, "Auto", "auto", "AUTO"):
            self.assertEqual(self.speak(none, listed), (None, []), none)
        for row in ({"default": ""}, {"values": [], "default": ""}):
            self.assertEqual(self.speak("French", row), (None, []), row)
        sent, (notice,) = self.speak("French", None)
        self.assertEqual((sent, notice["code"]), (None, "setting-dropped"))

    def test_the_language_that_the_editor_filled_in_by_itself_never_goes_out(self):
        sent, (notice,) = self.speak("ar", self.HEYGEN)
        self.assertEqual((sent, notice["code"]), (None, "setting-dropped"))
        self.assertIn('{"language": "ar"} into extraJson', notice["message"])
        self.assertEqual(self.speak("en", self.HEYGEN), ("en", []))
        self.assertEqual(self.speak("ar", self.HEYGEN, '{"language": "ar"}'), ("ar", []))
        sent, (notice,) = self.speak("xx", self.HEYGEN)
        self.assertEqual((sent, notice["code"]), (None, "setting-dropped"))

    def test_the_first_language_goes_out_when_somebody_picked_it(self):
        for language, picked in (("ar", "ar"), (" ar ", "ar"), ("ar", " ar ")):
            self.assertEqual(self.speak(language, self.HEYGEN, languagePicked=picked), ("ar", []), (language, picked))
        # A mark that was left behind by another choice says nothing about this one.
        for picked in ("en", "AR", "", None, True, {}):
            sent, notices = self.speak("ar", self.HEYGEN, languagePicked=picked)
            self.assertEqual((sent, [n["code"] for n in notices]), (None, ["setting-dropped"]), picked)
        # The mark does not send what the model does not list, or what needs no sending.
        sent, (notice,) = self.speak("xx", self.HEYGEN, languagePicked="xx")
        self.assertIn('"xx" is not offered by m', notice["message"])
        self.assertIsNone(sent)
        for none in ("", "auto"):
            self.assertEqual(self.speak(none, self.HEYGEN, languagePicked=none), (None, []), none)
        self.assertEqual(self.speak("ar", {"values": ["ar", "en"], "default": "ar"}, languagePicked="ar"), (None, []))

    def test_a_language_from_a_setting_is_a_choice(self):
        # Speech does not list its language as a setting yet, so the setting is made here.
        speech = {"id": "n", "type": "tts", "fields": {"language": "en"}}
        graph = Workflow.from_dict({"nodes": [speech], "links": []}).graph
        spec = SettingSpec("n.language", "n", "language", "text", "Language")
        _apply_settings(graph, SettingResolver([spec], graph), {"n.language": "ar"})
        fields = graph.node("n").fields
        self.assertEqual((fields["language"], fields["languagePicked"]), ("ar", "ar"))


class WiredLanguageTest(MockedTest):
    CATALOG = {"audio": [{"id": "m", "supported_parameters": {"language": SpeechTest.HEYGEN}}]}

    def speak(self, wired, stored):
        """(the languages that went out, the codes of the warnings) with ``wired`` on the language input."""
        self.mock.reset()
        self.mock.script("POST", "/api/v1/audio/speech", binary_response(b"ID3-mp3"))
        result = self.wf_dict({
            "nodes": [{"id": "t", "type": "text", "fields": {"text": wired}},
                      {"id": "n", "type": "tts", "fields": {"model": "m", "prompt": "hi", **stored}}],
            "links": [{"from": {"node": "t", "port": "text"}, "to": {"node": "n", "port": "language"}}],
        }, catalog=self.CATALOG).run()
        sent = [r.json.get("language") for r in self.mock.requests_to("/api/v1/audio/speech")]
        return sent, [notice["code"] for notice in result.notices]

    def test_a_wired_language_is_a_choice(self):
        self.assertEqual(self.speak("ar", {"language": "en"}), (["ar"], []))
        self.assertEqual(self.speak("ar", {"language": "ar"}), (["ar"], []))
        self.assertEqual(self.speak("en", {"language": "ar", "languagePicked": "ar"}), (["en"], []))
        self.assertEqual(self.speak("auto", {"language": "ar"}), ([None], []))


class FrameRateTest(unittest.TestCase):
    def rate(self, kind, listed, fps, options=None):
        """(the frame rate keys of the request, the number of warnings)."""
        catalog = listed is not None and {"video": [{"id": "m", "supported_parameters": {"parameters": listed}}]}
        inp = {"tvideo": {}, "ivideo": {"image": LINK}, "vedit": {"video": "https://cdn.example/v.mp4"},
               "lipsync": {"image": LINK, "audio": "https://cdn.example/a.mp3"}}[kind]
        (body,), notices, error = send(kind, {"fps": fps, "modelOpts": options}, inp, catalog or None)
        self.assertIsNone(error)
        dropped = [notice for notice in notices if notice["code"] == "setting-dropped"]
        return {key: body[key] for key in ("fps", "frames_per_second", "num_frames") if key in body}, len(dropped)

    def test_every_video_step_sends_it_under_the_name_the_model_lists(self):
        for kind in ("tvideo", "ivideo", "vedit", "lipsync"):
            with self.subTest(kind):
                offer = {"options": [24, 50, 60], "default": 24}
                self.assertEqual(self.rate(kind, {"fps": offer}, "50"), ({"fps": "50"}, 0))
                self.assertEqual(self.rate(kind, {"frames_per_second": offer, "num_frames": {}}, 60), ({"frames_per_second": 60}, 0))
                self.assertEqual(self.rate(kind, {"fps": offer}, "120"), ({"fps": "24"}, 1), "not offered")
                self.assertEqual(self.rate(kind, {"duration": {}}, "50"), ({}, 0), "the model has no such setting")
                self.assertEqual(self.rate(kind, None, "50"), ({}, 1), "nothing says that it has one")

    def test_the_steps_own_wins_over_model_options_and_an_empty_one_is_the_default(self):
        listed, options = {"fps": {"default": 24}}, {"fps": 24, "num_frames": 81}
        self.assertEqual(self.rate("tvideo", listed, "50", options), ({"fps": "50", "num_frames": 81}, 1))
        for empty in ("", "0", 0, None, False):
            self.assertEqual(self.rate("tvideo", listed, empty), ({"fps": 24}, 0), empty)
            self.assertEqual(self.rate("tvideo", listed, empty, {"fps": 60}), ({"fps": 60}, 0), empty)


class ShapeTest(unittest.TestCase):
    def shape(self, kind, params, **fields):
        """(the shape that goes out or None, the number of warnings)."""
        catalog = params and {"image": [{"id": fields.get("model", "m"), "supported_parameters": params}]}
        inp = {} if kind == "image" else {"image": LINK} if kind == "edit" else {"image": opaque(), "mask": opaque()}
        bodies, notices, error = send(kind, {"aspect": "9:16", **fields}, inp, catalog)
        self.assertIsNone(error)
        self.assertLessEqual({notice["code"] for notice in notices}, {"setting-dropped"})
        return bodies[0].get("aspect_ratio"), len(notices)

    def test_it_goes_to_a_model_that_lists_sizes_and_ratios(self):
        tiers = {"resolutions": ["1k", "2k"], "aspect_ratio": ["1:1", "9:16"]}
        for kind in ("image", "edit", "inpaint"):
            with self.subTest(kind):
                self.assertEqual(self.shape(kind, tiers), ("9:16", 0))
                self.assertEqual(self.shape(kind, tiers, modelOpts={"aspect_ratio": "1:1"}), ("9:16", 1), "the step's own wins")
                self.assertEqual(self.shape(kind, tiers, modelOpts={"aspect_ratio": " "}), ("9:16", 0), "a blank copy")
                self.assertEqual(self.shape(kind, tiers, aspect="", modelOpts={"aspect_ratio": "9:16"}), ("9:16", 0), "only a copy")
                self.assertEqual(self.shape(kind, tiers, aspect=""), ("1:1", 0), "nothing chosen")
                self.assertEqual(self.shape(kind, None), (None, 1), "no catalog")
        for params in ({"resolutions": ["1:1", "9:16"], "aspect_ratio": ["", "9:16", "1:1"]}, {"aspect_ratio": ["9:16"]},
                       {"aspect_ratio": {"min": 0.4, "max": 2.5}}):
            self.assertEqual(self.shape("image", params), (None, 0), params)

    def test_the_one_model_that_needs_no_catalog(self):
        fibo = "bria/fibo-generate-1.5/text-to-image"
        self.assertEqual(self.shape("image", None, model=fibo, aspect=""), ("1:1", 0))
        self.assertEqual(self.shape("image", None, model=fibo, modelOpts={"aspect_ratio": "4:5"}), ("9:16", 1))


def opaque():
    out = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(out, "PNG")
    return make_data_url(out.getvalue(), "image/png")


def trimmed(seconds):
    """The length of what a Trim step makes of this many seconds: 16-bit mono WAV at 16 kHz."""
    return 22 + 4 * math.ceil((44 + 32000 * seconds) / 3)


def too_long(seconds):
    return 400, {"error": "INVALID_AUDIO_DURATION: audio up to %s seconds" % seconds}


class AvatarTest(PictureCase):
    def seconds_named(self, error):
        self.assertEqual(error.code, "body-too-large")
        self.assertRegex(str(error), r"About \d+ seconds fit: put a Trim audio step")
        return int(str(error).split("About ")[1].split()[0])

    def test_the_portrait_gives_way_to_the_sound(self):
        sound = inline("audio/wav", 3_000_000)
        (body,), notices, error = send("lipsync", {}, {"image": noise(1300, 1200, "PNG"), "audio": sound})
        self.assertIsNone(error)
        self.same(body["audioDataUrl"], sound, "the sound goes out whole")
        self.assertEqual(opened(body["imageDataUrl"]).format, "JPEG")
        self.assertLessEqual(len(notices), 1)

    def test_a_sound_that_cannot_go_out_is_refused_for_free_and_told_how_many_seconds_would(self):
        for image, length, seconds in ((LINK, 4_700_000, 105), (PNG, 4_700_000, 105),
                                       (noise(700, 500, "PNG"), 4_475_000, 92),
                                       # Nothing can make this one smaller, so it keeps all of its characters.
                                       (inline("image/png", 1_000_000), 4_475_000, 81)):
            bodies, notices, error = send("lipsync", {}, {"image": image, "audio": inline("audio/wav", length)})
            self.assertEqual((self.seconds_named(error), bodies, notices), (seconds, [], []))

    def test_as_many_seconds_as_it_says_do_fit_also_beside_a_see_through_portrait(self):
        for image in (noise(1300, 1200, "PNG"), noise(1100, 1000, "PNG", see_through=True)):
            named = []
            for seconds in (110, 92):
                bodies, _notices, error = send("lipsync", {}, {"image": image, "audio": inline("audio/wav", trimmed(seconds))})
                self.assertEqual(len(bodies), 0 if error else 1)
                named.append(self.seconds_named(error) if error else seconds)
            self.assertEqual(named[0], named[1], "a longer and a shorter sound get the same advice")
            sound = inline("audio/wav", trimmed(named[0]))
            (body,), _notices, error = send("lipsync", {}, {"image": image, "audio": sound})
            self.assertIsNone(error)
            self.same(body["audioDataUrl"], sound, "the sound goes out whole")

    def test_the_sound_is_cut_only_to_a_length_the_provider_named_and_leaves_a_warning(self):
        sound = make_data_url(wav(130), "audio/wav")
        for longest, cut, message in ((30, 29.9, r"first 29\.9 s .* at most 30 s for this model$"),
                                      (120, 60, r"first 60 s .* at most 120 s .* 60 s fit")):
            bodies, notices, error = send("lipsync", {}, {"image": LINK, "audio": sound}, None, [too_long(longest)])
            self.assertEqual((error, len(bodies)), (None, 2))
            sent = parse_data_url(bodies[1]["audioDataUrl"])[1]
            self.assertAlmostEqual((len(sent) - 44) / 2 / 24000, cut, places=2)
            self.assertEqual([notice["code"] for notice in notices], ["audio-trimmed"])
            self.assertRegex(notices[0]["message"], message)
        for words in ("the payload is too large", "FUNCTION_PAYLOAD_TOO_LARGE", "audio over the ~4 MB inline limit"):
            bodies, notices, error = send("lipsync", {}, {"image": LINK, "audio": sound}, None, [(400, {"error": words})])
            self.assertEqual((error.code, len(bodies), notices), ("http", 1, []))

    def test_a_cut_sound_goes_out_with_the_same_portrait_or_one_that_fits_beside_it(self):
        sound, song = make_data_url(wav(130), "audio/wav"), make_data_url(wav(20), "audio/wav")
        small = noise(400, 300, "PNG")
        bodies, _notices, error = send("lipsync", {}, {"image": small, "audio": song}, None, [too_long(10)])
        self.assertIsNone(error)
        self.same(bodies[1]["imageDataUrl"], small)
        # A minute at 24 kHz takes 3.84 million characters, more than 130 seconds at 8 kHz did.
        bodies, notices, error = send("lipsync", {}, {"image": noise(700, 600, "PNG"), "audio": sound}, None, [too_long(120)])
        self.assertIsNone(error)
        self.assertEqual([opened(body["imageDataUrl"]).format for body in bodies], ["PNG", "JPEG"])
        self.assertEqual([notice["code"] for notice in notices], ["audio-trimmed"])
        cutout = noise(700, 500, "PNG", see_through=True)
        bodies, notices, error = send("lipsync", {}, {"image": cutout, "audio": sound}, None, [too_long(120)])
        self.assertEqual((error.code, len(bodies)), ("http", 1))
        self.assertIn("up to 120 seconds", str(error), "the answer of the provider")


class SoundForOneRunTest(MockedTest):
    def test_it_is_refused_for_an_avatar_before_an_earlier_step_is_paid_for(self):
        gate = {"id": "g", "type": "decide", "fields": {"model": "d", "mode": "yesno", "question": "ok?", "gate": True}}
        cutout = noise(1100, 1000, "PNG", see_through=True)
        # An avatar that is sure to run, one whose failure would be skipped, and one behind a Decide step.
        for fields, gates in (({}, []), ({"onError": "skip"}, []), ({}, [gate])):
            for picture, least, most in ((LINK, 105, 105), (None, 92, 92), (cutout, 60, 91)):
                source = {"type": "upload", "fields": {"image": picture}} if picture else {
                    "type": "image", "fields": {"model": "m", "prompt": "a face"}}
                wires = [("a.audio", "v.audio"), ("i.image", "v.image")]
                wires += [("w.text", "g.text"), ("g.text", "v.prompt")] if gates else [("w.text", "v.prompt")]
                ends = [[dict(zip(("node", "port"), end.split("."))) for end in wire] for wire in wires]
                wf = self.wf_dict({
                    "nodes": [{"id": "w", "type": "llm", "fields": {"model": "m", "prompt": "hi"}},
                              {"id": "a", "type": "aupload", "name": "Song", "fields": {}}, {"id": "i", **source},
                              {"id": "v", "type": "lipsync", "fields": {"model": "m", **fields}}, *gates],
                    "links": [{"id": "l%d" % i, "from": a, "to": b} for i, (a, b) in enumerate(ends)]}, **FAST)
                with self.subTest(fields=fields, gate=bool(gates), least=least), self.assertRaises(NanoodleError) as ctx:
                    wf.run({"Song": inline("audio/wav", 4_800_000)})
                self.assertEqual((ctx.exception.code, ctx.exception.node_id), ("body-too-large", "v"))
                named = int(str(ctx.exception).split("About ")[1].split()[0])
                self.assertTrue(least <= named <= most, named)
        self.assertEqual(self.mock.requests, [])


if __name__ == "__main__":
    unittest.main()
