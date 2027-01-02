"""The estimate prices the request the run sends.

Where it cannot know or price what goes out, the item is a guess and strict
mode leaves it unpriced. These tests drive the real runner (an http transport
that records the request body and refuses it: no network, nothing billed) next
to the estimate for the same step: a Music or Remix length sent to a model
whose entry has no supported_parameters, a model listed twice in the catalog, a
model id the runner's own catalog checks do not match, and the free-form
settings (modelOpts, extraJson) the runner merges into the request. Strict mode
prices no step that sends free-form settings. Every compared value is a small
request field or price line. Twin of nanoodle-js
tests/estimate-follows-sent.test.mjs, following what this runner sends where
the two differ.
"""

import copy
import json
import unittest

from tests import fixture
from nanoodle import estimate_graph_cost
from nanoodle.catalog import MODEL_KINDS
from nanoodle.engine import Engine
from nanoodle.errors import NanoodleError
from nanoodle.estimate import node_unit_usd
from nanoodle.graph import Node
from nanoodle.transport import HttpResponse

# Public catalog snapshot, not a payment receipt.
with open(fixture("audit-1214-catalog.json"), encoding="utf-8") as _fh:
    FIXTURE = json.load(_fh)

PNG_DATA_URL = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
                "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
WAV_DATA_URL = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA="

_ABSENT = object()


def sent_body(node, cats, inp=None):
    """The JSON body the runner POSTs for one step, or None when it sent nothing."""
    bodies = []

    def http(method, url, headers=None, body=None, timeout=None):
        if method == "POST":
            bodies.append(json.loads(body))
        return HttpResponse(400, {"content-type": "application/json"}, b'{"error":"test stops here"}')

    engine = Engine("test-key", "https://api.invalid", http)
    engine.catalog = cats
    try:
        engine.run_node(Node(node["id"], node["type"], dict(node["fields"])), dict(inp or {}),
                        lambda *a, **k: None)
    except NanoodleError:
        pass   # the refused request; any other error is a runner bug and fails the test
    return bodies[0] if bodies else None


def priced(node, cats, links=(), extra_nodes=()):
    """One step's price line, normal and strict."""
    def line(strict):
        graph = {"nodes": [node] + list(extra_nodes), "links": list(links)}
        it = next(i for i in estimate_graph_cost(graph, cats, strict=strict).items if i["node_id"] == node["id"])
        return {"usd": it["usd"], "basis": it["basis"], "guesses": it.get("guesses") or []}
    return {"loose": line(False), "strict": line(True)}


def has(p, text):
    return any(text in g for g in p["loose"]["guesses"])


def node_with(node, **fields):
    return dict(node, fields=dict(node["fields"], **fields))


def label(v):
    return json.dumps(v)


FREE_FORM = "free-form settings"


class EstimateFollowsSentTest(unittest.TestCase):
    def near(self, actual, expected, msg=""):
        self.assertIsNotNone(actual, msg)
        self.assertLess(abs(actual - expected), 1e-9, "%s %r != %r" % (msg, actual, expected))

    def loose_only(self, p, usd, msg=""):
        """A step that sends free-form settings: loose mode keeps the catalog's
        price, and strict mode leaves the step unpriced, whatever the keys."""
        self.assertEqual(p["loose"]["basis"], "catalog", "%s: %s" % (msg, "; ".join(p["loose"]["guesses"])))
        self.near(p["loose"]["usd"], usd, msg)
        self.assertIsNone(p["strict"]["usd"], msg)
        self.assertTrue(any(FREE_FORM in g for g in p["strict"]["guesses"]),
                        "%s: %s" % (msg, "; ".join(p["strict"]["guesses"])))

    def test_one_speech_request_prices_the_text_on_the_wire(self):
        node = {"id": "s", "type": "tts", "fields": {"model": "voice", "prompt": "A"}}
        cats = {"audio": [{"id": "voice", "pricing": {"per_thousand_chars": 0.051}}]}
        wire = {"from": {"node": "t", "port": "text"}, "to": {"node": "s", "port": "prompt"}}
        source = {"id": "t", "type": "text", "fields": {"text": "  " + "x" * 1000 + "  "}}
        item = priced(node, cats, [wire], [source])
        self.near(item["strict"]["usd"], 0.051)
        self.near(priced(node_with(node, prompt="  hi  "), cats)["loose"]["usd"], 2 * 0.051 / 1000)
        future = {"id": "t", "type": "llm", "fields": {"model": "writer", "prompt": "hi"}}
        self.near(priced(node, cats, [wire], [future])["loose"]["usd"], 600 * 0.051 / 1000)

    def test_an_omitted_audio_length_uses_a_declared_duration_default(self):
        node = {"id": "s", "type": "tts", "fields": {"model": "mureka-ai/skyaudio", "prompt": "hi", "duration": 80}}
        params = {"duration": {"min": 1, "max": 300, "default": 5}, "min_duration": 1, "max_duration": 300}
        row = {"id": node["fields"]["model"], "supported_parameters": params, "pricing": {"per_second": 0.0025}}
        cats = {"audio": [row]}
        self.assertNotIn("duration", sent_body(node, cats))
        self.near(priced(node, cats)["strict"]["usd"], 0.0125)
        self.near(priced(dict(node, type="music"), cats)["strict"]["usd"], 0.2)
        self.near(priced(node_with(node, extraJson='{"duration": 12}'), cats)["loose"]["usd"], 0.03)
        params["default_duration"] = 8
        self.near(priced(node, cats)["strict"]["usd"], 0.02)
        del params["default_duration"]
        params["duration_seconds"] = {"automatic_when_omitted": True}
        self.assertIsNone(priced(node, cats)["strict"]["usd"])
        del params["duration_seconds"]
        params["duration"]["default"] = "5"
        self.near(priced(node, cats)["strict"]["usd"], 0.0125)
        for value in (0, "invalid", True, -1, 301, float("inf")):
            params["duration"]["default"] = value
            self.assertIsNone(priced(node, cats)["strict"]["usd"])

    def test_a_music_or_remix_length_sent_to_a_model_with_no_supported_parameters_is_a_guess(self):
        pricing = {"per_second": 0.01, "default_duration": 45}
        for sp in (_ABSENT, None, False, 0, ""):
            entry = {"id": "x/plain", "pricing": pricing}
            if sp is not _ABSENT:
                entry["supported_parameters"] = sp
            cats = {"audio": [entry]}
            for ntype in ("music", "remix"):
                inp = {"audio": WAV_DATA_URL} if ntype == "remix" else {}

                def node(duration):
                    return {"id": "a", "type": ntype, "fields": {"model": "x/plain", "prompt": "a song",
                                                                 "duration": duration}}
                what = "%s supported_parameters=%s" % (ntype, "absent" if sp is _ABSENT else label(sp))
                # The runner's catalog check passes when there is no parameters object, so the length goes out.
                self.assertEqual(sent_body(node("300"), cats, inp)["duration"], 300, what)
                long = priced(node("300"), cats)
                self.assertIsNone(long["strict"]["usd"], what)
                self.assertEqual(long["loose"]["basis"], "guess", what)
                self.near(long["loose"]["usd"], 3.00, what)
                # A shorter length may be ignored and the stated default billed: the dearer is the guess.
                self.assertEqual(sent_body(node("10"), cats, inp)["duration"], 10, what)
                short = priced(node("10"), cats)
                self.assertIsNone(short["strict"]["usd"], what)
                self.near(short["loose"]["usd"], 0.45, what)
                # A negative length goes out too, and is a guess, never the default as the catalog's price.
                self.assertEqual(sent_body(node("-5"), cats, inp)["duration"], -5, what)
                negative = priced(node("-5"), cats)
                self.assertIsNone(negative["strict"]["usd"], what)
                self.assertTrue(has(negative, "negative length"), "%s: %s" % (what, "; ".join(negative["loose"]["guesses"])))
                self.near(negative["loose"]["usd"], 0.45, what)
        # Where the entry lists the range, the length goes out and is the catalog's price.
        ranged = {"audio": [{"id": "x/plain", "supported_parameters": {"min_duration": 5, "max_duration": 300},
                             "pricing": pricing}]}
        music = {"id": "a", "type": "music", "fields": {"model": "x/plain", "prompt": "x", "duration": "300"}}
        self.assertEqual(sent_body(music, ranged)["duration"], 300)
        listed = priced(music, ranged)
        self.assertEqual(listed["strict"]["basis"], "catalog")
        self.near(listed["strict"]["usd"], 3.00)

    def test_a_model_listed_twice_is_priced_from_the_entry_the_runner_reads_and_a_differing_copy_is_a_guess(self):
        empty = {"id": "x/dup", "supported_parameters": {}, "pricing": {"per_second": 0.01}}
        ranged = {"id": "x/dup", "supported_parameters": {"min_duration": 5, "max_duration": 300},
                  "pricing": {"per_second": 0.01}}
        node = {"id": "a", "type": "music", "fields": {"model": "x/dup", "prompt": "x", "duration": "5"}}
        # The runner reads the first entry: no range, so no length goes out and the provider bills its own.
        self.assertNotIn("duration", sent_body(node, {"audio": [empty, ranged]}))
        self.assertEqual(sent_body(node, {"audio": [ranged, empty]})["duration"], 5)
        for audio in ([empty, ranged], [ranged, empty]):
            p = priced(node, {"audio": audio})
            self.assertIsNone(p["strict"]["usd"])
            self.assertTrue(has(p, "more than once"), "; ".join(p["loose"]["guesses"]))
            self.near(p["loose"]["usd"], 0.30)   # the dearest reading: 30 s assumed for the provider's own length
        # Identical copies are one entry, numbers written 5 or 5.0 alike.
        same = priced(node, {"audio": [ranged, copy.deepcopy(ranged)]})
        self.assertEqual(same["strict"]["basis"], "catalog")
        self.near(same["strict"]["usd"], 0.05)
        floats = dict(ranged, supported_parameters={"min_duration": 5.0, "max_duration": 300.0})
        self.assertEqual(priced(node, {"audio": [ranged, floats]})["strict"]["basis"], "catalog")

        # The same holds for every kind: two image prices for one id are a guess at the dearer.
        def img(usd):
            return {"id": "i/dup", "supported_parameters": {"max_output_images": 1},
                    "pricing": {"per_image": {"1024x1024": usd}}}
        for image in ([img(0.01), img(0.05)], [img(0.05), img(0.01)]):
            p = priced({"id": "i", "type": "image", "fields": {"model": "i/dup", "prompt": "x"}}, {"image": image})
            self.assertIsNone(p["strict"]["usd"])
            self.near(p["loose"]["usd"], 0.05)
            # The one-step price reads the entries the same way.
            self.near(node_unit_usd(Node("i", "image", {"model": "i/dup", "prompt": "x"}), {"image": image}), 0.05)

    def test_a_model_id_the_runners_catalog_checks_do_not_match_is_a_guess(self):
        # The estimate finds an entry by its id as text; the runner compares the
        # id as it is (engine._catalog_item), so an entry listed with the number
        # 7 is no entry for the model "7", and the length goes out unchecked.
        cats = {"audio": [{"id": 7, "supported_parameters": {}, "pricing": {"per_second": 0.01, "default_duration": 45}}]}
        music = {"id": "a", "type": "music", "fields": {"model": "7", "prompt": "x", "duration": "300"}}
        body = sent_body(music, cats)
        self.assertEqual(body["model"], "7")
        self.assertEqual(body["duration"], 300)
        p = priced(music, cats)
        self.assertIsNone(p["strict"]["usd"])
        self.assertTrue(has(p, "catalog checks"), "; ".join(p["loose"]["guesses"]))
        # A video step's checks do the same: with no entry, no resolution goes out.
        params = {"parameters": {"duration": {"type": "integer"}}}
        res = {"per_second_by_resolution": {"480p": 0.05, "1080p": 0.2}, "default_resolution": "1080p"}
        tv = {"id": "v", "type": "tvideo", "fields": {"model": "7", "prompt": "x", "resolution": "480p", "duration": "5"}}
        numbered = {"video": [{"id": 7, "supported_parameters": params, "pricing": res}]}
        self.assertNotIn("resolution", sent_body(tv, numbered))
        self.assertIsNone(priced(tv, numbered)["strict"]["usd"])
        # Listed under the id the step names, both are the catalog's price: the provider's default resolution.
        named = {"video": [{"id": "7", "supported_parameters": params, "pricing": res}]}
        self.assertNotIn("resolution", sent_body(tv, named))
        self.assertEqual(priced(tv, named)["strict"]["basis"], "catalog")
        self.near(priced(tv, named)["strict"]["usd"], 1.0)
        # The entry the runner finds lists no range: no length goes out, and the stated default is the price.
        texts = {"audio": [dict(cats["audio"][0], id="7")]}
        self.assertNotIn("duration", sent_body(music, texts))
        listed = priced(music, texts)
        self.assertEqual(listed["strict"]["basis"], "catalog")
        self.near(listed["strict"]["usd"], 0.45)

    def test_a_length_in_extra_json_replaces_the_steps_own_and_a_different_one_is_a_guess_at_the_dearer(self):
        cats = {"audio": [{"id": "x/ranged", "supported_parameters": {"min_duration": 5, "max_duration": 300},
                           "pricing": {"per_second": 0.01}}]}

        def node(extra_json, duration="30"):
            return {"id": "a", "type": "music", "fields": {"model": "x/ranged", "prompt": "x", "duration": duration,
                                                           "extraJson": extra_json}}
        for extra, sent, usd in (('{"duration":300}', 300, 3.00), ('{"duration":10}', 10, 0.30),
                                 ('{"duration":"300"}', "300", 3.00)):
            self.assertEqual(sent_body(node(extra), cats)["duration"], sent, extra)
            p = priced(node(extra), cats)
            self.assertIsNone(p["strict"]["usd"], extra)
            self.assertEqual(p["loose"]["basis"], "guess", extra)
            self.near(p["loose"]["usd"], usd, extra)
        # The same length as the step's own is the same request.
        self.loose_only(priced(node('{"duration":30}'), cats), 0.30)
        # Anything but an object stops the run before it sends.
        self.assertIsNone(sent_body(node('[["duration",300]]'), cats))
        self.near(priced(node('[["duration",300]]'), cats)["loose"]["usd"], 0.30)
        # A Speech step never sends its own length; one in extraJson goes out and is a guess where the price follows it.
        tts = {"audio": [{"id": "x/tts-seconds", "pricing": {"per_second": 0.01, "default_duration": 20}}]}

        def speech(extra_json):
            return {"id": "s", "type": "tts", "fields": {"model": "x/tts-seconds", "prompt": "hello",
                                                         "extraJson": extra_json}}
        self.assertEqual(sent_body(speech('{"duration":120}'), tts)["duration"], 120)
        long = priced(speech('{"duration":120}'), tts)
        self.assertIsNone(long["strict"]["usd"])
        self.near(long["loose"]["usd"], 1.20)
        self.assertEqual(priced(speech(""), tts)["strict"]["basis"], "catalog")

    def test_a_price_flat_over_short_lengths_still_follows_the_length_where_the_default_bills_differently(self):
        # A minimum charge covers the first 500 s; the stated 600 s default costs more.
        minimum = {"per_second": 0.001, "minimum": 0.5, "default_duration": 600}
        # One 600 s billing interval covers a short clip; the stated 1000 s default bills two.
        interval = {"per_billing_interval": 0.5, "billing_interval_seconds": 600, "default_duration": 1000}
        for name, pricing, dearer in (("minimum", minimum, 0.6), ("interval", interval, 1.0)):
            cats = {"audio": [{"id": "x/flat-start", "pricing": pricing}]}
            # No supported_parameters: the length goes out, and the provider may bill it or its own default.
            for ntype in ("music", "remix"):
                inp = {"audio": WAV_DATA_URL} if ntype == "remix" else {}
                node = {"id": "a", "type": ntype, "fields": {"model": "x/flat-start", "prompt": "a song", "duration": "30"}}
                what = "%s %s" % (name, ntype)
                self.assertEqual(sent_body(node, cats, inp)["duration"], 30, what)
                p = priced(node, cats)
                self.assertIsNone(p["strict"]["usd"], what)
                self.assertEqual(p["loose"]["basis"], "guess", what)
                self.near(p["loose"]["usd"], dearer, what)
            speech = {"id": "s", "type": "tts", "fields": {"model": "x/flat-start", "prompt": "hello",
                                                           "extraJson": '{"duration":30}'}}
            self.assertEqual(sent_body(speech, cats)["duration"], 30, name)
            sp = priced(speech, cats)
            self.assertIsNone(sp["strict"]["usd"], name)
            self.near(sp["loose"]["usd"], dearer, name)
        # With a range listed, an extraJson length in place of the step's own (none
        # here, so the stated default) is a guess at the dearer of the two.
        ranged = {"audio": [{"id": "x/ranged-min", "supported_parameters": {"min_duration": 5, "max_duration": 120},
                             "pricing": minimum}]}

        def music(**fields):
            return {"id": "a", "type": "music", "fields": dict({"model": "x/ranged-min", "prompt": "a song"}, **fields)}
        self.assertEqual(sent_body(music(extraJson='{"duration":30}'), ranged)["duration"], 30)
        extra = priced(music(extraJson='{"duration":30}'), ranged)
        self.assertIsNone(extra["strict"]["usd"])
        self.near(extra["loose"]["usd"], 0.6)
        # Another name for the length goes out beside the step's own.
        self.assertEqual(sent_body(music(duration="30", extraJson='{"seconds":200}'), ranged)["seconds"], 200)
        self.assertIsNone(priced(music(duration="30", extraJson='{"seconds":200}'), ranged)["strict"]["usd"])
        # The step's own length within the range is the catalog's price.
        own = priced(music(duration="30"), ranged)
        self.assertEqual(own["strict"]["basis"], "catalog")
        self.near(own["strict"]["usd"], 0.5)

    def test_a_model_named_in_model_opts_or_extra_json_goes_out_in_place_of_the_steps(self):
        audio = {"audio": [{"id": "x/cheap", "pricing": {"per_generation": 0.01}},
                           {"id": "x/dear", "pricing": {"per_generation": 1}}]}
        music = {"id": "a", "type": "music", "fields": {"model": "x/cheap", "prompt": "x", "extraJson": '{"model":"x/dear"}'}}
        self.assertEqual(sent_body(music, audio)["model"], "x/dear")
        self.assertIsNone(priced(music, audio)["strict"]["usd"])
        self.assertTrue(has(priced(music, audio), "model extraJson names"))
        video = {"video": [{"id": "v/cheap", "pricing": {"per_video": 0.1}}, {"id": "v/dear", "pricing": {"per_video": 5}}]}
        tv = {"id": "v", "type": "tvideo", "fields": {"model": "v/cheap", "prompt": "x", "modelOpts": {"model": "v/dear"}}}
        self.assertEqual(sent_body(tv, video)["model"], "v/dear")
        self.assertIsNone(priced(tv, video)["strict"]["usd"])
        mesh = {"model3d": [{"id": "m/cheap", "pricing": {"per_run": 0.1}}, {"id": "m/dear", "pricing": {"per_run": 5}}]}
        m3 = {"id": "m", "type": "model3d", "fields": {"model": "m/cheap", "prompt": "a chair", "modelOpts": {"model": "m/dear"}}}
        self.assertEqual(sent_body(m3, mesh)["model"], "m/dear")
        self.assertIsNone(priced(m3, mesh)["strict"]["usd"])
        # 3D shares the video endpoint, but its model options are independent of video model renames.
        for name in ("wavespeed-ai/magixx", "magixx"):
            override = node_with(m3, modelOpts={"model": name})
            self.assertEqual(sent_body(override, mesh)["model"], name)
            self.assertIsNone(priced(override, mesh)["strict"]["usd"])
        # The same id is the same request, and an image step's modelOpts never carries a model (_image_model_opts).
        self.loose_only(priced(node_with(tv, modelOpts={"model": "v/cheap"}), video), 0.1)
        images = {"image": [{"id": "i/cheap", "supported_parameters": {"max_output_images": 1},
                             "pricing": {"per_image": {"1024x1024": 0.01}}}]}
        im = {"id": "i", "type": "image", "fields": {"model": "i/cheap", "prompt": "x", "modelOpts": {"model": "i/dear"}}}
        self.assertEqual(sent_body(im, images)["model"], "i/cheap")
        self.loose_only(priced(im, images), 0.01)

    def test_a_count_of_outputs_in_model_opts_or_extra_json_goes_out_and_is_a_guess(self):
        video = {"video": [{"id": "v/clip", "pricing": {"per_video": 0.5}}]}

        def tv(opts):
            return {"id": "v", "type": "tvideo", "fields": {"model": "v/clip", "prompt": "x", "modelOpts": opts}}
        self.assertEqual(sent_body(tv({"num_videos": 2}), video)["num_videos"], 2)
        self.assertIsNone(priced(tv({"num_videos": 2}), video)["strict"]["usd"])
        self.loose_only(priced(tv({"num_videos": 1}), video), 0.5)
        images = {"image": [{"id": "i/one", "supported_parameters": {"max_output_images": 1},
                             "pricing": {"per_image": {"1024x1024": 0.04}}}]}
        im = {"id": "i", "type": "image", "fields": {"model": "i/one", "prompt": "x", "modelOpts": {"num_images": 4}}}
        self.assertEqual(sent_body(im, images)["num_images"], 4)
        self.assertIsNone(priced(im, images)["strict"]["usd"])
        # A model that makes a set bills each image it makes, up to the cap the request sends.
        sets = {"image": [{"id": "i/set", "supported_parameters": {"max_images": 15, "max_output_images": 15},
                           "pricing": {"per_image": {"2560x1440": 0.04, "1920x1920": 0.04, "auto": 0.04}}}]}

        def a_set(opts):
            return {"id": "i", "type": "image", "fields": {"model": "i/set", "prompt": "x", "modelOpts": opts}}
        self.assertEqual(sent_body(a_set({"max_images": 4}), sets)["max_images"], 4)
        self.assertIsNone(priced(a_set({"max_images": 4}), sets)["strict"]["usd"])
        self.loose_only(priced(a_set({"max_images": 1}), sets), 0.04)
        for key in ("copies", "batch_count", "max_videos"):
            self.assertEqual(sent_body(tv({key: 2}), video)[key], 2, key)
            self.assertIsNone(priced(tv({key: 2}), video)["strict"]["usd"], key)
        # A Speech step keeps every extraJson key; Music drops the song counts, so they price as before.
        audio = {"audio": [{"id": "x/song", "pricing": {"per_generation": 0.07}}]}
        tts = {"id": "s", "type": "tts", "fields": {"model": "x/song", "prompt": "x", "extraJson": '{"n":3}'}}
        self.assertEqual(sent_body(tts, audio)["n"], 3)
        self.assertIsNone(priced(tts, audio)["strict"]["usd"])
        music = {"id": "a", "type": "music", "fields": {"model": "x/song", "prompt": "x", "extraJson": '{"n":3}'}}
        self.assertNotIn("n", sent_body(music, audio))
        self.loose_only(priced(music, audio), 0.07)

    def test_media_in_model_opts_goes_out_and_is_a_guess_unless_a_wire_replaces_it(self):
        video = {"video": [{"id": "v/refs", "supported_parameters": {"parameters": {"reference_images": {"type": "array"}}},
                            "pricing": {"per_video": 0.5, "reference_image_price": 0.05}}]}
        authored = {"id": "v", "type": "tvideo", "fields": {"model": "v/refs", "prompt": "x",
                                                            "modelOpts": {"reference_images": ["https://example.test/a.png"]}}}
        self.assertEqual(sent_body(authored, video)["reference_images"], ["https://example.test/a.png"])
        self.assertIsNone(priced(authored, video)["strict"]["usd"])
        # A wired reference replaces the copy under the model's own key, and is priced.
        src = {"id": "r", "type": "upload", "fields": {"image": PNG_DATA_URL}}
        links = [{"from": {"node": "r", "port": "image"}, "to": {"node": "v", "port": "ref1"}}]
        self.assertEqual(sent_body(authored, video, {"ref1": PNG_DATA_URL})["reference_images"], [PNG_DATA_URL])
        self.loose_only(priced(authored, video, links, [src]), 0.55)
        # An edit's extra image list in modelOpts goes out beside its sources.
        images = {"image": [{"id": "i/edit", "supported_parameters": {"max_input_images": 4},
                             "pricing": {"per_image": {"1024x1024": 0.04}, "per_image_with_references": 0.08}}]}
        edit = {"id": "e", "type": "edit", "fields": {"model": "i/edit", "prompt": "x",
                                                      "modelOpts": {"image_urls": ["https://example.test/b.png"]}}}
        self.assertEqual(sent_body(edit, images, {"image": PNG_DATA_URL})["image_urls"], ["https://example.test/b.png"])
        self.assertIsNone(priced(edit, images)["strict"]["usd"])
        # A video edit drops keyframes its entry does not take, so a stale copy costs nothing.
        keyframes = [{"time": 0, "image_url": "https://example.test/k.png"}]

        def ve(model, **opts):
            return {"id": "e", "type": "vedit", "fields": {"model": model, "prompt": "x",
                                                           "modelOpts": dict({"keyframes": keyframes}, **opts)}}
        edits = {"video": [
            {"id": "v/plain", "supported_parameters": {"parameters": {}}, "pricing": {"per_video": 0.4}},
            {"id": "v/keys", "supported_parameters": {"parameters": {"keyframes": {"type": "array"}}},
             "pricing": {"per_video": 0.4}},
            {"id": "v/motion", "architecture": {"input_modalities": ["image", "video"]},
             "supported_parameters": {"parameters": {"keyframes": {"type": "array"}}}, "pricing": {"per_video": 0.4}},
        ]}
        clip = {"video": "https://example.test/v.mp4"}
        self.assertNotIn("keyframes", sent_body(ve("v/plain"), edits, clip))
        self.loose_only(priced(ve("v/plain"), edits), 0.4)
        self.assertEqual(len(sent_body(ve("v/keys"), edits, clip)["keyframes"]), 1)
        self.assertIsNone(priced(ve("v/keys"), edits)["strict"]["usd"])
        # A wired character image goes out after modelOpts on a model that takes one, so a saved copy is no media.
        still = {"id": "s", "type": "upload", "fields": {"image": PNG_DATA_URL}}
        face = [{"from": {"node": "s", "port": "image"}, "to": {"node": "e", "port": "image"}}]
        saved = ve("v/motion", imageDataUrl="https://example.test/old.png")
        saved = node_with(saved, modelOpts={"imageDataUrl": "https://example.test/old.png"})
        self.assertEqual(sent_body(saved, edits, dict(clip, image=PNG_DATA_URL))["imageDataUrl"], PNG_DATA_URL)
        self.loose_only(priced(saved, edits, face, [still]), 0.4)
        self.assertIsNone(priced(saved, edits)["strict"]["usd"])
        self.assertEqual(priced(saved, edits)["loose"]["basis"], "guess")
        # The step's aspect goes out over a modelOpts copy, so a link saved there is no media.
        asp = {"video": [{"id": "v/asp", "pricing": {"per_second": 0.1}, "supported_parameters": {"parameters": {
            "duration": {"options": [5, 10], "default": 5},
            "aspect_ratio": {"options": ["16:9", "9:16"], "default": "16:9"}}}}]}
        av = {"id": "v", "type": "tvideo", "fields": {"model": "v/asp", "prompt": "x", "duration": "5",
                                                      "modelOpts": {"aspect_ratio": "https://example.test/a.png"}}}
        self.assertEqual(sent_body(av, asp)["aspect_ratio"], "16:9")
        self.loose_only(priced(av, asp), 0.5)

    def test_a_lora_the_run_sends_is_priced_or_a_guess(self):
        lora = "https://huggingface.co/acme/style/resolve/main/style.safetensors"
        # An image model that takes LoRA rows (engine._lora_params): the catalog's LoRA price applies.
        images = {"image": [{"id": "x/flux-lora", "supported_parameters": {"max_output_images": 1},
                             "pricing": {"per_image": {"1024x1024": 0.04}, "lora": 0.01}}]}
        im = {"id": "i", "type": "image", "fields": {"model": "x/flux-lora", "prompt": "x", "loras": [{"url": lora}]}}
        self.assertEqual(sent_body(im, images)["lora_url"], lora)
        p = priced(im, images)
        self.assertIsNone(p["strict"]["usd"])
        self.assertTrue(has(p, "lora"), "; ".join(p["loose"]["guesses"]))
        # Without a LoRA row the catalog's own price stands.
        self.assertEqual(priced(node_with(im, loras=[]), images)["strict"]["basis"], "catalog")
        # A model this runner sends no LoRA rows to: the rows cost nothing.
        edit = {"id": "e", "type": "edit", "fields": {"model": "flux-2-flex", "prompt": "x", "size": "1k",
                                                      "loras": [{"url": lora}]}}
        self.assertNotIn("lora_url_1", sent_body(edit, FIXTURE, {"image": PNG_DATA_URL}))
        self.assertEqual(priced(edit, FIXTURE)["strict"]["basis"], "catalog")
        # A video model priced per LoRA tier, given its LoRA through modelOpts.
        pricing = {"output_per_second": 0.13, "lora": {"text_or_image_per_second": {"480p": 0.05}, "min_duration": 5}}
        video = {"video": [{"id": "v/h3", "pricing": pricing,
                            "supported_parameters": {"parameters": {"duration": {}, "resolution": {}}}}]}
        tv = {"id": "v", "type": "tvideo", "fields": {"model": "v/h3", "prompt": "x", "duration": "5",
                                                      "resolution": "480p", "modelOpts": {"lora_url": lora}}}
        self.assertEqual(sent_body(tv, video)["lora_url"], lora)
        self.assertIsNone(priced(tv, video)["strict"]["usd"])
        self.assertTrue(has(priced(tv, video), "LoRA"))

    def test_a_3d_model_priced_by_input_is_priced_for_the_input_the_runner_sends(self):
        by = {"text:standard": 0.48, "image:standard": 0.6, "multiview:standard": 0.9}
        src = {"id": "u", "type": "upload", "fields": {"image": PNG_DATA_URL}}

        def wire(*ports):
            return [{"from": {"node": "u", "port": "image"}, "to": {"node": "n", "port": p}} for p in ports]
        # A model whose entry takes text only: the run refuses the wired image, so nothing is sent.
        text_only = {"model3d": [{"id": "m/text", "modalities": ["text"],
                                  "pricing": {"per_run": 0.48, "per_run_by_variant": by, "default_variant": "text:standard"}}]}
        t = {"id": "n", "type": "model3d", "fields": {"model": "m/text", "prompt": "a chair"}}
        tb = sent_body(t, text_only, {"image": PNG_DATA_URL})
        self.assertIsNone(tb)
        tp = priced(t, text_only, wire("image"), [src])
        self.assertIsNone(tp["strict"]["usd"])
        self.near(tp["loose"]["usd"], 0.6)   # never below what was quoted for the wired image
        # A model that takes images gets the wired one: the catalog's price.
        both = {"model3d": [{"id": "m/both", "modalities": ["text", "image"],
                             "pricing": {"per_run": 0.6, "per_run_by_variant": by, "default_variant": "image:standard"}}]}
        b = {"id": "n", "type": "model3d", "fields": {"model": "m/both", "prompt": "a chair"}}
        self.assertEqual(sent_body(b, both, {"image": PNG_DATA_URL})["imageDataUrl"], PNG_DATA_URL)
        one = priced(b, both, wire("image"), [src])
        self.assertEqual(one["strict"]["basis"], "catalog")
        self.near(one["strict"]["usd"], 0.6)
        # Two views to a model whose entry asks for at least three: a run refuses them.
        three = {"model3d": [{"id": "m/views", "supported_parameters": {"parameters": {
            "images": {"type": "array", "minItems": 3, "maxItems": 4}}},
            "pricing": {"per_run": 0.6, "per_run_by_variant": by, "default_variant": "image:standard"}}]}
        v = {"id": "n", "type": "model3d", "fields": {"model": "m/views", "prompt": "a chair"}}
        self.assertIsNone(sent_body(v, three, {"image": PNG_DATA_URL, "image2": PNG_DATA_URL}))
        views = priced(v, three, wire("image", "image2"), [src])
        self.assertIsNone(views["strict"]["usd"])
        self.near(views["loose"]["usd"], 0.9)

    def test_media_saved_in_a_3d_steps_model_opts_goes_out_unless_the_mesh_the_runner_sends_replaces_it(self):
        by = {"text:standard": 0.48, "image:standard": 0.6, "multiview:standard": 0.5}
        three = {"model3d": [{"id": "m/views", "supported_parameters": {"parameters": {
            "images": {"type": "array", "minItems": 3, "maxItems": 4}}},
            "pricing": {"per_run": 0.6, "per_run_by_variant": by, "default_variant": "image:standard"}}]}
        saved = ["https://example.test/a.png", "https://example.test/b.png", "https://example.test/c.png"]
        src = {"id": "u", "type": "upload", "fields": {"image": PNG_DATA_URL}}
        n = {"id": "n", "type": "model3d", "fields": {"model": "m/views", "prompt": "a chair", "modelOpts": {"images": saved}}}

        def wire(*ports):
            return [{"from": {"node": "u", "port": "image"}, "to": {"node": "n", "port": port}} for port in ports]
        # A single picture goes out, and the saved list with it.
        body = sent_body(n, three, {"image": PNG_DATA_URL})
        self.assertEqual(body["imageDataUrl"], PNG_DATA_URL)
        self.assertEqual(body["images"], saved)
        wired = priced(n, three, wire("image"), [src])
        self.assertIsNone(wired["strict"]["usd"])
        self.assertEqual(wired["loose"]["basis"], "guess")
        # Two views fall short of the minimum: a run refuses them. Three replace the saved list.
        self.assertIsNone(sent_body(n, three, {"image": PNG_DATA_URL, "image2": PNG_DATA_URL}))
        self.assertIsNone(priced(n, three, wire("image", "image2"), [src])["strict"]["usd"])
        body = sent_body(n, three, {port: PNG_DATA_URL for port in ("image", "image2", "image3")})
        self.assertEqual(body["images"], [PNG_DATA_URL] * 3)
        views = priced(n, three, wire("image", "image2", "image3"), [src])
        self.assertIsNone(views["strict"]["usd"], "there are model options")
        self.near(views["loose"]["usd"], 0.5)
        # A wired mesh replaces a saved model_url. A model that is known to take none is not asked.
        mesh_by = {"text:standard": 0.3, "image:standard": 0.6}
        cats = {"model3d": [
            {"id": "m/gen", "modalities": ["image", "text"],
             "pricing": {"per_run": 0.6, "per_run_by_variant": mesh_by, "default_variant": "image:standard"}},
            {"id": "m/rig", "modalities": ["3d"],
             "pricing": {"per_run": 0.6, "per_run_by_variant": mesh_by, "default_variant": "image:standard"}},
            {"id": "m/unsaid",
             "pricing": {"per_run": 0.6, "per_run_by_variant": mesh_by, "default_variant": "image:standard"}},
            {"id": "m/flat", "pricing": {"per_run": 0.6}},
        ]}
        mesh = {"id": "u", "type": "mupload", "fields": {}}
        mesh_link = [{"from": {"node": "u", "port": "model"}, "to": {"node": "n", "port": "model"}}]
        stale, wired_mesh = "https://example.test/old.glb", "https://example.test/new.glb"

        def m3(model):
            return {"id": "n", "type": "model3d", "fields": {"model": model, "prompt": "a chair",
                                                             "modelOpts": {"model_url": stale}}}
        self.assertIsNone(sent_body(m3("m/gen"), cats, {"model": wired_mesh}))
        self.assertIsNone(priced(m3("m/gen"), cats, mesh_link, [mesh])["strict"]["usd"])
        self.assertEqual(priced(m3("m/gen"), cats, mesh_link, [mesh])["loose"]["basis"], "guess")
        self.assertEqual(sent_body(m3("m/rig"), cats, {"model": wired_mesh})["model_url"], wired_mesh)
        self.loose_only(priced(m3("m/rig"), cats, mesh_link, [mesh]), 0.3)

        # Without a word about meshes in the catalog it goes out too. Its price is
        # known only when every input costs the same.
        def bare(model):
            return {"id": "n", "type": "model3d", "fields": {"model": model, "prompt": "a chair"}}
        self.assertEqual(sent_body(bare("m/unsaid"), cats, {"model": wired_mesh})["model_url"], wired_mesh)
        self.assertIsNone(priced(bare("m/unsaid"), cats, mesh_link, [mesh])["strict"]["usd"])
        self.near(priced(bare("m/unsaid"), cats)["strict"]["usd"], 0.3)
        self.near(priced(bare("m/flat"), cats, mesh_link, [mesh])["strict"]["usd"], 0.6)

    def test_a_wire_into_a_priced_setting_can_bring_another_value_at_run_time(self):
        any_length = {"parameters": {"duration": {"type": "integer"}}}
        video = {"video": [{"id": "v/secs", "supported_parameters": any_length, "pricing": {"per_second": 0.1}},
                           {"id": "v/flat", "supported_parameters": any_length, "pricing": {"per_video": 0.3}}]}
        text = {"id": "t", "type": "text", "fields": {"text": "20"}}
        tv = {"id": "v", "type": "tvideo", "fields": {"model": "v/secs", "prompt": "x", "duration": "5"}}
        # The length that the text sets is 10, the nearest one, and the model is the one that the text names.
        for port, words, usd in (("duration", "20", 1), ("model", "v/flat", 0.3), ("modelOpts", "20", 0.5)):
            p = priced(tv, video, [{"from": {"node": "t", "port": "text"}, "to": {"node": "v", "port": port}}],
                       [dict(text, fields={"text": words})])
            self.assertIsNone(p["strict"]["usd"], port)
            self.assertTrue(has(p, "wire sets"), "%s: %s" % (port, "; ".join(p["loose"]["guesses"])))
            self.near(p["loose"]["usd"], usd, port)
        # A wired prompt is the step's input, not one of its priced settings.
        prompt = priced(tv, video, [{"from": {"node": "t", "port": "text"}, "to": {"node": "v", "port": "prompt"}}], [text])
        self.assertEqual(prompt["strict"]["basis"], "catalog")
        # A text wired into a 3D step's model port names the model; a 3D output wired there is the mesh.
        mesh = {"model3d": [{"id": "m/one", "pricing": {"per_run": 0.2}}]}
        m3 = {"id": "m", "type": "model3d", "fields": {"model": "m/one", "prompt": "a chair"}}
        self.assertIsNone(priced(m3, mesh, [{"from": {"node": "t", "port": "text"}, "to": {"node": "m", "port": "model"}}],
                                 [text])["strict"]["usd"])
        up = {"id": "u", "type": "mupload", "fields": {}}
        self.assertEqual(priced(m3, mesh, [{"from": {"node": "u", "port": "model"}, "to": {"node": "m", "port": "model"}}],
                                [up])["strict"]["basis"], "catalog")
        by_input = {"model3d": [{"id": "m/one", "pricing": {"per_run_by_variant": {"text:default": 0.1, "image:default": 0.2}}}]}
        split = {"id": "s", "type": "split", "fields": {"names": "model"}}      # its output is text, whatever it is called
        for node, port, is_mesh in ((text, "text", False), (up, "model", True), (split, "model", False)):
            wire = {"from": {"node": node["id"], "port": port}, "to": {"node": "m", "port": "model"}}
            self.assertEqual(has(priced(m3, by_input, [wire], [node]), "takes the mesh"), is_mesh)

    def test_another_name_for_a_length_or_size_in_a_free_form_setting_is_a_guess_where_the_price_follows_it(self):
        video = {"video": [
            {"id": "v/secs", "supported_parameters": {"parameters": {"duration": {"type": "integer"}}},
             "pricing": {"per_second": 0.1}},
            {"id": "v/flat", "supported_parameters": {"parameters": {"duration": {"type": "integer"}}},
             "pricing": {"per_video": 0.3}},
        ]}

        def tv(model, opts=None):
            return {"id": "v", "type": "tvideo", "fields": {"model": model, "prompt": "x", "duration": "5",
                                                            "modelOpts": {"num_frames": 241} if opts is None else opts}}
        self.assertEqual(sent_body(tv("v/secs"), video)["num_frames"], 241)
        self.assertIsNone(priced(tv("v/secs"), video)["strict"]["usd"])
        self.loose_only(priced(tv("v/flat"), video), 0.3)   # a flat price does not follow the length
        frames = tv("v/secs", {"frame_count": 241})
        self.assertEqual(sent_body(frames, video)["frame_count"], 241)
        self.assertIsNone(priced(frames, video)["strict"]["usd"])
        # A minimum billable length bills a short and a long clip alike; a length past it, under another name, does not.
        floor = {"video": [{"id": "v/floor", "supported_parameters": {"parameters": {"duration": {"type": "integer"}}},
                            "pricing": {"per_second": 0.1, "minimum_billable_seconds": 400}}]}
        total = {"id": "v", "type": "tvideo", "fields": {"model": "v/floor", "prompt": "x", "duration": "5",
                                                         "modelOpts": {"seconds_total": 1000}}}
        self.assertEqual(sent_body(total, floor)["seconds_total"], 1000)
        self.assertIsNone(priced(total, floor)["strict"]["usd"])
        self.assertEqual(priced(node_with(total, modelOpts={}), floor)["strict"]["basis"], "catalog")
        # A Speech step billed by the second: short names and a bound on the length go out as written.
        secs = {"audio": [{"id": "x/tts-secs", "pricing": {"per_second": 0.01, "default_duration": 20}}]}

        def said(extra_json):
            return {"id": "s", "type": "tts", "fields": {"model": "x/tts-secs", "prompt": "hello", "extraJson": extra_json}}
        for extra in ('{"time":200}', '{"len":200}', '{"max_duration":200}', '{"min_duration":200}'):
            self.assertIn(200, list(sent_body(said(extra), secs).values()), extra)
            self.assertIsNone(priced(said(extra), secs)["strict"]["usd"], extra)
        self.loose_only(priced(said('{"seed":7}'), secs), 0.2)
        images = {"image": [{"id": "i/tiers", "supported_parameters": {"max_output_images": 1},
                             "pricing": {"per_image": {"1k": 0.03, "2k": 0.09}}}]}
        im = {"id": "i", "type": "image", "fields": {"model": "i/tiers", "prompt": "x", "size": "1k",
                                                     "modelOpts": {"resolution": "2k"}}}
        self.assertEqual(sent_body(im, images)["resolution"], "2k")
        self.assertIsNone(priced(im, images)["strict"]["usd"])
        self.assertEqual(priced(node_with(im, modelOpts={}), images)["strict"]["basis"], "catalog")
        # Text in extraJson replaces a char-priced Speech step's prompt.
        audio = {"audio": [{"id": "x/chars", "pricing": {"per_thousand_chars": 0.03}}]}
        tts = {"id": "s", "type": "tts", "fields": {"model": "x/chars", "prompt": "hi",
                                                    "extraJson": json.dumps({"input": "x" * 5000})}}
        self.assertEqual(len(sent_body(tts, audio)["input"]), 5000)
        self.assertIsNone(priced(tts, audio)["strict"]["usd"])
        self.assertEqual(priced(node_with(tts, extraJson=""), audio)["strict"]["basis"], "catalog")

    def test_a_length_that_is_not_a_number_goes_out_as_written_and_is_a_guess_where_a_reading_bills_differently(self):
        # Billed per started 600 s, or per second above a 400 s minimum: flat up to 300 s, dearer past it.
        interval = {"audio": [{"id": "x/iv", "pricing": {"per_billing_interval": 0.5, "billing_interval_seconds": 600,
                                                         "default_duration": 45}}]}
        floor = {"audio": [{"id": "x/floor", "pricing": {"per_second": 0.001, "minimum_billable_seconds": 400,
                                                         "default_duration": 45}}]}
        remix = {"id": "a", "type": "remix", "fields": {"model": "x/iv", "prompt": "x", "extraJson": '{"duration":"1000s"}'}}
        self.assertEqual(sent_body(remix, interval, {"audio": WAV_DATA_URL})["duration"], "1000s")
        r = priced(remix, interval)
        self.assertIsNone(r["strict"]["usd"])
        self.assertEqual(r["loose"]["basis"], "guess")
        self.near(r["loose"]["usd"], 1.0)   # read as its leading number, 1000 s bills two intervals

        def music(extra_json):
            return {"id": "a", "type": "music", "fields": {"model": "x/floor", "prompt": "x", "extraJson": extra_json}}
        for extra in ('{"duration":"1000s"}', '{"duration":"20 min"}', '{"duration":true}', '{"duration":[30]}',
                      '{"seconds":"1000s"}'):
            body = sent_body(music(extra), floor)
            key, value = next(iter(json.loads(extra).items()))
            self.assertEqual(body[key], value, extra)
            p = priced(music(extra), floor)
            self.assertIsNone(p["strict"]["usd"], extra)
            self.assertEqual(p["loose"]["basis"], "guess", extra)
        # A price that no length changes stays the catalog's.
        flat = {"audio": [{"id": "x/flat", "pricing": {"per_generation": 0.2}}]}
        self.loose_only(priced({"id": "a", "type": "music", "fields": {"model": "x/flat", "prompt": "x",
                                                                       "extraJson": '{"duration":"1000s"}'}}, flat), 0.2)
        # A video step's other length names, and a length under the name the model does not list.
        video = {"video": [
            {"id": "v/floor", "pricing": {"per_second": 0.1, "minimum_billable_seconds": 400, "default_duration": 5}},
            {"id": "v/secs", "supported_parameters": {"parameters": {"seconds": {"min": 1, "max": 20}}},
             "pricing": {"per_second": 0.1, "minimum_billable_seconds": 400, "default_duration": 5}},
        ]}

        def tv(model, opts):
            return {"id": "v", "type": "tvideo", "fields": {"model": model, "prompt": "x", "modelOpts": opts}}
        for model, opts in (("v/floor", {"seconds_total": "1000s"}), ("v/secs", {"duration": "1000s"})):
            key = next(iter(opts))
            self.assertEqual(sent_body(tv(model, opts), video)[key], "1000s", model)
            p = priced(tv(model, opts), video)
            self.assertIsNone(p["strict"]["usd"], model)
            self.assertTrue(has(p, "under another name"), "%s: %s" % (model, "; ".join(p["loose"]["guesses"])))
        self.assertEqual(priced(tv("v/floor", {}), video)["strict"]["basis"], "catalog")

    def test_a_quality_or_an_upscale_in_a_video_steps_model_opts_is_a_guess_where_the_price_follows_the_resolution(self):
        by_res = {"per_second_by_resolution": {"480p": 0.05, "720p": 0.1, "1080p": 0.2}, "default_resolution": "720p",
                  "default_duration": 5}
        res_opts = {"type": "select", "default": "720p", "options": [{"value": "480p"}, {"value": "720p"}, {"value": "1080p"}]}
        video = {"video": [
            # The entry names its resolution setting "quality": the run sends the step's value under it, not a resolution.
            {"id": "v/q", "supported_parameters": {"parameters": {"duration": {"min": 1, "max": 20}, "quality": res_opts}},
             "pricing": by_res},
            {"id": "v/bare", "pricing": by_res},
            {"id": "v/flat", "supported_parameters": {"parameters": {"duration": {"min": 1, "max": 20}}},
             "pricing": {"per_second": 0.1, "default_duration": 5}},
            {"id": "v/tiers", "supported_parameters": {"parameters": {"duration": {"min": 1, "max": 20}, "quality": {
                "default": "quality", "options": [{"value": "quality"}, {"value": "fast"}]}}},
             "pricing": {"rates_per_second": {"quality": {"720p": 0.2}, "fast": {"720p": 0.1}}, "default_resolution": "720p",
                         "default_duration": 5}},
        ]}

        def tv(model, opts):
            return {"id": "v", "type": "tvideo", "fields": {"model": model, "prompt": "x", "duration": "5", "modelOpts": opts}}
        q = sent_body(tv("v/q", {"quality": "1080p"}), video)
        self.assertEqual(q["quality"], "1080p")
        self.assertNotIn("resolution", q)
        p = priced(tv("v/q", {"quality": "1080p"}), video)
        self.assertIsNone(p["strict"]["usd"])
        self.near(p["loose"]["usd"], 1.0)   # the dearer reading: 1080p for 5 s

        # With no supported_parameters and no length of its own, only the quality or upscale is unknown.
        def bare(opts):
            return {"id": "v", "type": "tvideo", "fields": {"model": "v/bare", "prompt": "x", "modelOpts": opts}}
        for opts in ({"quality": "1080p"}, {"video_quality": "high"}, {"upscale_factor": 2}):
            key = next(iter(opts))
            self.assertEqual(sent_body(bare(opts), video)[key], opts[key], key)
            self.assertIsNone(priced(bare(opts), video)["strict"]["usd"], key)
        self.assertEqual(priced(bare({}), video)["strict"]["basis"], "catalog")
        # A price that does not follow the resolution, or a quality the catalog prices as a tier, is the catalog's.
        self.loose_only(priced(tv("v/flat", {"quality": "1080p"}), video), 0.5)
        self.loose_only(priced(tv("v/tiers", {"quality": "fast"}), video), 0.5)
        self.assertEqual(priced(tv("v/q", {}), video)["strict"]["basis"], "catalog")

    def test_other_names_for_a_count_a_model_a_length_a_size_a_prompt_or_an_audio_switch_are_priced_or_a_guess(self):
        images = {"image": [
            {"id": "i/sizes", "supported_parameters": {"max_output_images": 4},
             "pricing": {"per_image": {"1024x1024": 0.04, "1536x1024": 0.06, "1024x1536": 0.06}}},
            {"id": "i/flat", "supported_parameters": {"max_output_images": 4}, "pricing": {"per_image": {"1024x1024": 0.03}}},
        ]}

        def im(model, opts):
            return {"id": "i", "type": "image", "fields": {"model": model, "prompt": "x", "modelOpts": opts}}
        for opts in ({"candidate_count": 2}, {"quantity": 2}, {"num_images_per_prompt": 2}, {"model_version": "v2"},
                     {"output_resolution": "4k"}, {"image_width": 2048}):
            key = next(iter(opts))
            self.assertEqual(sent_body(im("i/flat", opts), images)[key], opts[key], key)
            self.assertIsNone(priced(im("i/flat", opts), images)["strict"]["usd"], key)
            self.assertEqual(priced(im("i/flat", opts), images)["loose"]["basis"], "guess", key)
        # An aspect ratio or a scale changes the price only where sizes bill differently.
        for opts in ({"aspect_ratio": "16:9"}, {"aspectRatio": "21:9"}, {"scale": 2}, {"upscale_factor": 4}):
            key = next(iter(opts))
            self.assertEqual(sent_body(im("i/sizes", opts), images)[key], opts[key], key)
            self.assertIsNone(priced(im("i/sizes", opts), images)["strict"]["usd"], key)
            self.assertEqual(priced(im("i/sizes", opts), images)["loose"]["basis"], "guess", key)
            self.loose_only(priced(im("i/flat", opts), images), 0.03, key)
        video = {"video": [{"id": "v/secs", "supported_parameters": {"parameters": {"duration": {"type": "integer"}}},
                            "pricing": {"per_second": 0.1}}]}

        def tv(opts):
            return {"id": "v", "type": "tvideo", "fields": {"model": "v/secs", "prompt": "x", "duration": "5", "modelOpts": opts}}
        for opts in ({"end_time": 30}, {"model_version": "v2"}, {"quantity": 2}):
            p = priced(tv(opts), video)
            self.assertIsNone(p["strict"]["usd"], json.dumps(opts))
            self.assertEqual(p["loose"]["basis"], "guess", json.dumps(opts))
        secs = {"audio": [{"id": "x/secs", "pricing": {"per_second": 0.01, "default_duration": 20}}]}

        def said(extra_json):
            return {"id": "s", "type": "tts", "fields": {"model": "x/secs", "prompt": "hello", "extraJson": extra_json}}
        for extra in ('{"end_time":200}', '{"max_new_tokens":1500}', '{"model_version":"v2"}', '{"candidate_count":2}'):
            self.assertIn(next(iter(json.loads(extra))), sent_body(said(extra), secs), extra)
            p = priced(said(extra), secs)
            self.assertIsNone(p["strict"]["usd"], extra)
            self.assertEqual(p["loose"]["basis"], "guess", extra)
        chars = {"audio": [{"id": "x/chars", "pricing": {"per_thousand_chars": 0.03}}]}
        script = {"id": "s", "type": "tts", "fields": {"model": "x/chars", "prompt": "hi",
                                                       "extraJson": json.dumps({"script": "x" * 5000})}}
        self.assertEqual(len(sent_body(script, chars)["script"]), 5000)
        self.assertIsNone(priced(script, chars)["strict"]["usd"])
        # An audio switch under another name turns audio on: priced with audio.
        sound = {"video": [{"id": "v/sound", "supported_parameters": {"parameters": {
            "duration": {"min": 1, "max": 20}, "generate_audio": {"type": "switch", "default": False}}},
            "pricing": {"per_second": 0.1, "audio_multiplier": 2, "default_duration": 5}}]}
        for key in ("generate_sound", "with_sound", "generateSound"):
            node = {"id": "v", "type": "tvideo", "fields": {"model": "v/sound", "prompt": "x", "duration": "5",
                                                            "modelOpts": {key: True}}}
            self.assertIs(sent_body(node, sound)[key], True, key)
            self.near(priced(node, sound)["loose"]["usd"], 1.0, key)

    def test_a_tier_the_catalog_does_not_list_or_a_length_past_a_per_length_table_is_a_guess(self):
        tiers = {"video": [{"id": "v/tiers", "supported_parameters": {"parameters": {
            "duration": {"min": 1, "max": 20}, "mode": {"options": ["standard", "pro"], "default": "standard"}}},
            "pricing": {"standard_per_second": 0.1, "pro_per_second": 0.3, "default_duration": 5}}]}

        def tv(model, opts, duration="5"):
            return {"id": "v", "type": "tvideo", "fields": {"model": model, "prompt": "x", "duration": duration,
                                                            "modelOpts": opts}}
        self.assertEqual(sent_body(tv("v/tiers", {"mode": "turbo"}), tiers)["mode"], "turbo")
        turbo = priced(tv("v/tiers", {"mode": "turbo"}), tiers)
        self.assertIsNone(turbo["strict"]["usd"])
        self.assertTrue(has(turbo, '"turbo"'), "; ".join(turbo["loose"]["guesses"]))
        self.loose_only(priced(tv("v/tiers", {"mode": "pro"}), tiers), 1.5)
        # The step picks the longest listed clip; another length name asks for more than the table lists.
        table = {"video": [{"id": "v/clips", "supported_parameters": {"parameters": {"duration": {"options": [5, 10], "default": 5}}},
                            "pricing": {"per_duration": {"5": 0.5, "10": 1.0}}}]}
        self.assertEqual(sent_body(tv("v/clips", {"seconds": 300}, "10"), table)["seconds"], 300)
        self.assertIsNone(priced(tv("v/clips", {"seconds": 300}, "10"), table)["strict"]["usd"])
        listed = priced(tv("v/clips", {}, "10"), table)
        self.assertEqual(listed["strict"]["basis"], "catalog")
        self.near(listed["strict"]["usd"], 1.0)

    def test_a_3d_input_with_no_price_of_its_own_is_still_priced_at_least_at_the_run_price(self):
        # A text row only: the run refuses a wired image for a model that takes text only,
        # and the image has no row, so the run price stands where it is dearer.
        pricing = {"per_run": 0.8, "per_run_by_variant": {"text:standard": 0.4}, "default_variant": "text:standard"}
        src = {"id": "u", "type": "upload", "fields": {"image": PNG_DATA_URL}}
        link = [{"from": {"node": "u", "port": "image"}, "to": {"node": "n", "port": "image"}}]
        n = {"id": "n", "type": "model3d", "fields": {"model": "m/rows", "prompt": "a chair"}}
        text_only = {"model3d": [{"id": "m/rows", "modalities": ["text"], "pricing": pricing}]}
        body = sent_body(n, text_only, {"image": PNG_DATA_URL})
        self.assertIsNone(body)
        text = priced(n, text_only, link, [src])
        self.assertIsNone(text["strict"]["usd"])
        self.assertEqual(text["loose"]["basis"], "guess")
        self.near(text["loose"]["usd"], 0.8)
        # Where the run price is the sent row's own price, that is the catalog's price.
        same = {"model3d": [{"id": "m/rows", "modalities": ["text"], "pricing": dict(pricing, per_run=0.4)}]}
        p = priced(n, same, link, [src])
        self.assertEqual(p["strict"]["basis"], "catalog")
        self.near(p["strict"]["usd"], 0.4)

    def test_generate_sound_with_sound_and_enable_sound_never_price_below_reading_them_as_no_audio_switch(self):
        cheap = {"with_audio": 0.3, "without_audio": 0.5}
        dear = {"per_second": 0.1, "audio_multiplier": 2}
        duration = {"options": [5, 10], "default": 5}

        def entry(pricing, listed):
            params = {"duration": duration}
            if listed:
                params["generate_sound"] = {"type": "switch", "default": False}
            return {"video": [{"id": "v/s", "pricing": pricing, "supported_parameters": {"parameters": params}}]}

        def tv(opts):
            return {"id": "v", "type": "tvideo", "fields": {"model": "v/s", "prompt": "x", "duration": "10", "modelOpts": opts}}
        # An entry that does not list the key: the provider may ignore it, so the dearer reading is a guess.
        for opts in ({"generate_sound": True}, {"with_sound": "on"}, {"enableSound": 1}):
            key = next(iter(opts))
            self.assertEqual(sent_body(tv(opts), entry(cheap, False))[key], opts[key], key)
            p = priced(tv(opts), entry(cheap, False))
            self.assertIsNone(p["strict"]["usd"], key)
            self.near(p["loose"]["usd"], 0.5, key)
            up = priced(tv(opts), entry(dear, False))
            self.assertIsNone(up["strict"]["usd"], key)
            self.near(up["loose"]["usd"], 2.0, key)
        # An entry priced only with audio: read as no switch, the request has no price the catalog states.
        only_with = priced(tv({"generate_sound": True}), entry({"per_second_with_audio": 0.2}, False))
        self.assertIsNone(only_with["strict"]["usd"])
        self.assertEqual(only_with["loose"]["basis"], "guess")
        # A price field for the audio-off reading still applies, and so does a reason that reading gives.
        off_field = priced(tv({"generate_sound": True}), entry({"per_second": 0.1, "without_audio": 1}, False))
        self.assertIsNone(off_field["strict"]["usd"])
        self.assertTrue(any("without_audio" in g for g in off_field["strict"]["guesses"]),
                        "; ".join(off_field["strict"]["guesses"]))
        listed_switch = {"video": [{"id": "v/s", "pricing": {"per_second": 0.1}, "supported_parameters": {"parameters": {
            "duration": duration, "generate_audio": {"type": "switch", "default": False}}}}]}
        maybe = tv({"generate_sound": True, "generate_audio": "maybe"})
        self.assertEqual(sent_body(maybe, listed_switch)["generate_audio"], "maybe")
        self.assertIsNone(priced(maybe, listed_switch)["strict"]["usd"])
        # An entry that lists it: its own reading stands where it bills more, else the dearer is a guess.
        self.loose_only(priced(tv({"generate_sound": True}), entry(dear, True)), 2.0)
        listed_cheap = priced(tv({"generate_sound": True}), entry(cheap, True))
        self.assertIsNone(listed_cheap["strict"]["usd"])
        self.near(listed_cheap["loose"]["usd"], 0.5)
        # Set off, or absent, the key changes nothing.
        self.loose_only(priced(tv({"generate_sound": False}), entry(cheap, False)), 0.5)
        self.near(priced(tv({}), entry(cheap, False))["strict"]["usd"], 0.5)

    def test_a_per_minute_music_speech_or_remix_price_bills_the_whole_minutes_of_the_length_the_run_sends(self):
        def cats(sp):
            entry = {"id": "x/min", "pricing": {"per_minute": 0.1, "default_duration": 30}}
            if sp is not _ABSENT:
                entry["supported_parameters"] = sp
            return {"audio": [entry]}
        wide = cats({"min_duration": 5, "max_duration": 1200})

        def music(**fields):
            return {"id": "a", "type": "music", "fields": dict({"model": "x/min", "prompt": "a song"}, **fields)}
        # A negative length of its own, replaced by an extraJson length.
        replaced = music(duration="-5", extraJson='{"duration":1000}')
        self.assertEqual(sent_body(replaced, wide)["duration"], 1000)
        p = priced(replaced, wide)
        self.assertIsNone(p["strict"]["usd"])
        self.near(p["loose"]["usd"], 1.7)   # 1000 s is 17 started minutes
        # The step's own length within the range is the catalog's price, by the started minute.
        for duration, usd in (("600", 1.0), ("90", 0.2), ("60", 0.1), ("30", 0.1)):
            self.assertEqual(sent_body(music(duration=duration), wide)["duration"], int(duration), duration)
            own = priced(music(duration=duration), wide)
            self.assertEqual(own["strict"]["basis"], "catalog", duration)
            self.near(own["strict"]["usd"], usd, duration)
        # Within a shorter range the sent length is billed at most at the range's top, still as a guess.
        short = priced(replaced, cats({"min_duration": 5, "max_duration": 300}))
        self.assertIsNone(short["strict"]["usd"])
        self.near(short["loose"]["usd"], 0.5)
        # A transcript's input is measured by the provider: one minute, as a guess.
        stt = priced({"id": "t", "type": "transcribe", "fields": {"model": "x/min"}}, cats(_ABSENT))
        self.assertIsNone(stt["strict"]["usd"])
        self.near(stt["loose"]["usd"], 0.1)

    def test_a_remix_steps_length_check_does_not_count_the_models_per_second_rate_as_priced(self):
        entry = {"id": "x/gen", "supported_parameters": {"min_duration": 5, "max_duration": 300},
                 "pricing": {"per_generation": 0.1, "per_second": 0.01}}
        cats = {"audio": [entry]}

        def node(ntype, **fields):
            return {"id": "a", "type": ntype, "fields": dict({"model": "x/gen", "prompt": "a song"}, **fields)}
        # A negative length of its own, replaced by an extraJson length: the run sends 30 s.
        replaced = node("remix", duration="-5", extraJson='{"duration":30}')
        self.assertEqual(sent_body(replaced, cats, {"audio": WAV_DATA_URL})["duration"], 30)
        # Remix bills that entry as Music does: per_second is a price the estimate does not use.
        for n in (replaced, node("remix", duration="30"), node("music", duration="30")):
            p = priced(n, cats)
            self.assertIsNone(p["strict"]["usd"], n["type"])
            self.assertTrue(any("per_second" in g for g in p["strict"]["guesses"]),
                            "%s: %s" % (n["type"], "; ".join(p["strict"]["guesses"])))
            self.assertEqual(p["loose"]["basis"], "guess", n["type"])
            self.near(p["loose"]["usd"], 0.1, n["type"])
        # A Remix model priced by the second alone is priced at that rate.
        own = priced(node("remix", duration="30"), {"audio": [dict(entry, pricing={"per_second": 0.01})]})
        self.assertEqual(own["strict"]["basis"], "catalog")
        self.near(own["strict"]["usd"], 0.3)

    def test_the_number_of_samples_a_music_step_holds_is_sent_and_priced(self):
        row = next(m for m in FIXTURE["audio"] if m["id"] == "mirelo-ai/sfx2.0")
        cats, per_second = {"audio": [row]}, row["pricing"]["per_second"]

        def node(**fields):
            return {"id": "a", "type": "music", "fields": dict({"model": row["id"], "prompt": "rain", "duration": "10"}, **fields)}
        # Stored as text or as a number, the default, out of range (held to it), and replaced by extraJson.
        for fields, sent, billed in (({"num_samples": "1"}, 1, 1), ({"num_samples": 4}, 4, 4), ({"num_samples": "2"}, None, 2),
                                     ({}, None, 2), ({"num_samples": "9"}, 4, 4),
                                     ({"num_samples": "1", "extraJson": '{"num_samples":3}'}, 3, 3)):
            line = priced(node(**fields), cats)
            self.assertEqual(sent_body(node(**fields), cats).get("num_samples"), sent, fields)
            self.near(line["loose"]["usd"], per_second * 10 * billed, fields)
            if "extraJson" not in fields:
                self.near(line["strict"]["usd"], per_second * 10 * billed, fields)
        # A key that orders songs is never sent, whatever the catalog calls it, so it is not priced either.
        songs = {"audio": [{"id": "x/songs", "supported_parameters": {}, "pricing": {
            "per_generation": 0.1, "multiplier_parameter": "number_of_songs", "multiplier_default": 1, "multiplier_max": 4}}]}
        song = {"id": "a", "type": "music", "fields": {"model": "x/songs", "prompt": "x", "number_of_songs": 4}}
        self.assertNotIn("number_of_songs", sent_body(song, songs))
        self.near(priced(song, songs)["strict"]["usd"], 0.1)

    def test_a_length_outside_the_catalogs_range_is_priced_as_the_length_the_run_sends(self):
        cats = {"audio": [{"id": "x/ranged", "supported_parameters": {"min_duration": 5, "max_duration": 60},
                           "pricing": {"per_second": 0.01}}],
                "video": [{"id": "v/avatar", "supported_parameters": {"parameters": {}}, "pricing": {"per_second": 0.1}},
                          {"id": "v/clip", "supported_parameters": {"parameters": {"duration": {
                              "default": "5", "options": [{"value": "5"}, {"value": "10"}]}}}, "pricing": {"per_second": 0.1}},
                          {"id": "v/edit", "supported_parameters": {"parameters": {}}, "pricing": {
                              "unit": "input_video_second", "per_second_by_output_resolution": {"720p": 0.1},
                              "default_resolution": "720p"}}]}
        for ntype in ("music", "remix"):
            for asked, sent in (("500", 60), (2, 5), ("-3", 5), ("7.5", 7.5)):
                node = {"id": "a", "type": ntype, "fields": {"model": "x/ranged", "prompt": "x", "duration": asked}}
                body = sent_body(node, cats, {"audio": WAV_DATA_URL} if ntype == "remix" else {})
                self.assertEqual(body["duration"], sent, "%s %s" % (ntype, asked))
                self.near(priced(node, cats)["strict"]["usd"], sent * 0.01, "%s %s" % (ntype, asked))
        # The step after it gets a clip of that length.
        for ntype, model, port, source, ask_and_made in (
                ("lipsync", "v/avatar", "audio", ("music", "x/ranged"), (("2", 5), ("20", 20), ("500", 60))),
                # The same for a video whose length the model does not offer: it makes the default one.
                ("vedit", "v/edit", "video", ("tvideo", "v/clip"), (("7", 5), ("10", 10)))):
            step = {"id": "l", "type": ntype, "fields": {"model": model, "prompt": "x"}}
            link = [{"from": {"node": "a", "port": port}, "to": {"node": "l", "port": port}}]
            for asked, made in ask_and_made:
                before = {"id": "a", "type": source[0], "fields": {"model": source[1], "prompt": "x", "duration": asked}}
                self.near(priced(step, cats, link, [before])["strict"]["usd"], made * 0.1, "%s after %s" % (ntype, asked))

    def test_a_saved_length_that_the_step_before_may_not_make_is_no_certain_length(self):
        listed = {"parameters": {"duration": {"default": "5", "options": [{"value": "5"}, {"value": "10"}]}}}
        cats = {"audio": [{"id": "a/flat", "supported_parameters": {}, "pricing": {"per_generation": 0.05}},
                          {"id": "a/ranged", "supported_parameters": {"min_duration": 5, "max_duration": 60},
                           "pricing": {"per_second": 0.01}},
                          {"id": "a/scored", "supported_parameters": {"min_duration": 5, "max_duration": 60, "video_url": {}},
                           "pricing": {"per_second": 0.01}},
                          {"id": "a/silent", "pricing": {"per_generation": 0.05}},
                          {"id": "a/clean", "pricing": {"per_second": 0.1}}],
                "video": [{"id": "v/plain", "supported_parameters": {"parameters": {}}, "pricing": {"per_second": 0.1}},
                          {"id": "v/makes5", "supported_parameters": {"parameters": {}},
                           "pricing": {"per_video": 0.4, "supported_durations": [5]}},
                          {"id": "v/makes8", "supported_parameters": {"parameters": {}},
                           "pricing": {"per_video": 0.4, "supported_durations": [8]}},
                          {"id": "v/listed", "supported_parameters": listed, "pricing": {"per_second": 0.1}},
                          {"id": "v/source", "supported_parameters": {"parameters": {}}, "pricing": {
                              "unit": "input_video_second", "per_second_by_output_resolution": {"720p": 0.1},
                              "default_resolution": "720p"}}]}
        text = {"id": "t", "type": "llm", "fields": {"model": "c", "prompt": "How long?"}}

        def after(step, port, source, wired=None):
            links = [{"from": {"node": "s", "port": port}, "to": {"node": "n", "port": port}}]
            if wired:
                links.append({"from": {"node": "t", "port": "text"}, "to": {"node": "s", "port": wired}})
            ntype, model = step
            return priced({"id": "n", "type": ntype, "fields": {"model": model, "prompt": "x"}}, cats, links,
                          [dict(source, id="s"), text])

        def step(ntype, model=None, **fields):
            return {"type": ntype, "fields": dict({"model": model, "duration": "5"}, **fields)}
        avatar, edit, by_source = ("lipsync", "v/plain"), ("vedit", "v/plain"), ("vedit", "v/source")
        for args in (
                (avatar, "audio", step("music", "a/flat")),                     # the model takes no length
                (avatar, "audio", step("music", "a/ranged"), "duration"),       # a wire replaces it
                (avatar, "audio", step("music", "a/ranged", extraJson='{"duration":60}')),
                (avatar, "audio", step("music", "a/scored"), "video"),          # it ends with the video
                (avatar, "audio", step("music", "a/unlisted")),
                (avatar, "audio", step("music", "a/silent")),                   # nothing says whether it does
                (edit, "video", step("tvideo", "v/plain")),                     # may be ignored
                (edit, "video", step("ivideo", "v/makes8")),
                (edit, "video", step("vedit", "v/makes5")),                     # not sent
                (edit, "video", step("tvideo", "v/listed"), "model"),
                (edit, "video", step("tvideo", "v/listed", modelOpts={"seconds": 60})),
                (edit, "video", step("lipsync", "v/listed")),                   # may follow its voice
                (edit, "video", step("render3d"), "duration"),
                (by_source, "video", step("render3d"), "duration"),
                (("cleanvoice", "a/clean"), "audio", step("music", "a/flat"))):
            line = after(*args)
            self.near(line["loose"]["usd"], 0.5, args)
            self.assertIn("which is not known", " ".join(line["loose"]["guesses"]), args)
            self.assertIsNone(line["strict"]["usd"], args)
        for args in ((avatar, "audio", step("music", "a/ranged")), (edit, "video", step("tvideo", "v/listed", modelOpts={"generate_audio": True})),
                     (edit, "video", step("ivideo", "v/makes5")), (by_source, "video", step("tvideo", "v/listed", duration="7")),
                     (edit, "video", step("render3d")), (by_source, "video", step("vupload"))):
            self.near(after(*args)["strict"]["usd"], 0.5, args)
        # The sound goes out where both are wired, so the length of the clip says nothing.
        both = [{"from": {"node": s, "port": p}, "to": {"node": "n", "port": p}} for s, p in (("a", "audio"), ("v", "video"))]
        before = [{"id": "a", "type": "aupload", "fields": {}}, {"id": "v", "type": "vupload", "fields": {"duration": 5}}]
        line = priced({"id": "n", "type": "cleanvoice", "fields": {"model": "a/clean"}}, cats, both, before)
        self.assertIsNone(line["strict"]["usd"])
        self.near(line["loose"]["usd"], 3, "30 s are assumed")
        # An avatar can last as long as its voice, also where the seconds of the clip are billed.
        line = priced({"id": "n", "type": "lipsync", "fields": {"model": "v/source"}}, cats, both, before)
        self.assertIsNone(line["strict"]["usd"])
        self.near(line["loose"]["usd"], 0.5)

    def test_a_price_that_follows_a_clip_or_a_voice_is_sure_only_when_the_catalog_says_how_its_length_is_billed(self):
        params = {"parameters": {}}
        lips = {"architecture": {"input_modalities": ["video", "audio"]},
                "supported_parameters": {"parameters": {"audio": {"required": True}}}}
        video = [
            {"id": "v/ceil", "supported_parameters": params,
             "pricing": {"price_per_second": {"720p": 0.2}, "minimum_seconds": 5, "rounding": "ceil_whole_seconds"}},
            {"id": "v/lengths", "supported_parameters": params,
             "pricing": {"per_second": 0.1, "supported_durations": [5, 10]}},
            {"id": "v/clip", "supported_parameters": params,
             "pricing": {"per_video": 0.4, "supported_durations": [5, 10]}},
            {"id": "v/frames", "supported_parameters": params, "pricing": {"per_frame_unit": 0.03, "frames_per_unit": 30}},
            {"id": "v/lips", **lips, "pricing": {"per_second": 0.1}},
            {"id": "v/lips-flat", **lips, "pricing": {"per_video": 0.4}},
        ]
        for ntype, model, clip, voice, usd, sure in (
                ("vedit", "v/ceil", 2.5, None, 1, True),
                ("vedit", "v/ceil", 6.5, None, 1.4, True),
                ("vedit", "v/lengths", 10, None, 1, True),
                ("vedit", "v/lengths", 7, None, 0.7, False),
                ("lipsync", "v/lengths", None, 7, 0.7, True),       # an avatar is as long as its voice
                ("vedit", "v/clip", 7, None, 0.4, True),
                ("vedit", "v/frames", 7, None, 0.21, False),        # at 30 frames a second. A clip can have more
                ("vedit", "v/lips", 3, 9, 0.9, False),              # nothing says which of the two decides
                ("vedit", "v/lips", 9, 3, 0.9, False),
                ("vedit", "v/lips", 4, 4, 0.4, True),
                ("vedit", "v/lips", 2.5, 2.5, 0.3, True),
                ("vedit", "v/lips", 3, "-", 0.3, False),
                ("vedit", "v/lips-flat", 3, 9, 0.4, True)):
            what = "%s %s %s/%s" % (ntype, model, clip, voice)
            links = [{"from": {"node": source, "port": port}, "to": {"node": "n", "port": port}}
                     for source, port, length in (("c", "video", clip), ("u", "audio", voice)) if length]
            line = priced({"id": "n", "type": ntype, "fields": {"model": model, "prompt": "x"}}, {"video": video}, links,
                          [{"id": "c", "type": "vupload", "fields": {"duration": clip}},
                           {"id": "u", "type": "aupload", "fields": {"duration": voice}}])
            self.near(line["loose"]["usd"], usd, what)
            self.assertEqual(line["strict"]["usd"] is not None, sure, "%s: %s" % (what, line["loose"]["guesses"]))

    def test_two_voices_are_priced_by_the_order_they_speak_in_which_is_a_guess(self):
        cats = {"video": [{
            "id": "v/two", "supported_parameters": {"parameters": {"left_audio": {"type": "string"},
                                                                   "right_audio": {"type": "string"}}},
            "pricing": {"per_second_by_resolution": {"480p": 0.04}, "default_resolution": "480p",
                        "minimum_billable_duration": 3, "maximum_billable_duration": 64}}]}

        def avatar(order=None):
            opts = {"modelOpts": {"order": order}} if order else {}
            return {"id": "n", "type": "lipsync", "fields": {"model": "v/two", "prompt": "x", **opts}}
        voices = [{"id": "a", "type": "aupload", "fields": {"duration": 5}},
                  {"id": "b", "type": "aupload", "fields": {"duration": 8}}]
        both = [{"from": {"node": source, "port": "audio"}, "to": {"node": "n", "port": port}}
                for source, port in (("a", "audio"), ("b", "audio2"))]
        for order, seconds in ((None, 8), ("meanwhile", 8), ("left_right", 13), ("right_left", 13)):
            with self.subTest(order=order):
                line = priced(avatar(order), cats, both, voices)
                self.near(line["loose"]["usd"], seconds * 0.04)
                self.assertIsNone(line["strict"]["usd"])
        self.near(priced(avatar(), cats, both[:1], voices[:1])["strict"]["usd"], 5 * 0.04)

    def test_a_decide_mode_in_another_case_is_priced_as_the_mode_it_is_read_as(self):
        rows = [{"id": "d", "pricing": {"prompt": 1, "completion": 0, "unit": "per_million_tokens"}}]

        def usd(mode):
            step = {"id": "a", "type": "decide", "fields": {"model": "d", "mode": mode, "question": "ok?"}}
            return priced(step, {"chat": rows, "decision": rows})["loose"]["usd"]
        self.near(usd("YesNo"), usd("yesno"))
        self.near(usd("Pick"), 2 * usd("yesno"))    # a pick asks twice

    def test_the_estimate_reads_any_stored_value(self):
        cats = {"audio": [{"id": "x", "supported_parameters": {"min_duration": 5, "max_duration": 60},
                           "pricing": {"per_second": 0.01}}]}
        for ntype in ("music", "tts", "remix"):
            for value in ({"toString": 1}, [], [1], None, True, float("nan")):
                fields = dict.fromkeys(("lyrics", "duration", "num_samples", "language", "voice", "speed", "response_format",
                                        "instrumental", "seed"), value)
                step = {"id": "a", "type": ntype, "fields": dict(fields, model="x", prompt="p")}
                self.assertEqual(len(estimate_graph_cost({"nodes": [step], "links": [["b", "a"], None]}, cats).items), 1)

    def test_text_keys_a_music_model_never_receives_are_not_priced_as_its_text(self):
        def chars(model):
            return {"audio": [{"id": model, "pricing": {"per_thousand_chars": 0.1}}]}

        def song(model, extra):
            return {"id": "a", "type": "music", "fields": {"model": model, "prompt": "a fox", "lyrics": "la",
                                                           "extraJson": json.dumps(extra)}}
        long = "z" * 3000
        # A model that takes its text as prompt gets no input (engine._gen_audio).
        self.assertNotIn("input", sent_body(song("x/prompt-to-song", {"input": long}), chars("x/prompt-to-song")))
        self.loose_only(priced(song("x/prompt-to-song", {"input": long}), chars("x/prompt-to-song")), 0.0005)
        # Text such a model does send in place of the step's prompt stays a guess, and
        # so does any text key sent to another model.
        # Yue2 takes its text as style, and gets neither of the other two.
        yue = "m/yue2-3b/text-to-music"
        for key in ("input", "prompt"):
            self.assertNotIn(key, sent_body(song(yue, {key: long}), chars(yue)))
            self.loose_only(priced(song(yue, {key: long}), chars(yue)), 0.0005)
        for model, key in (("x/prompt-to-song", "prompt"), (yue, "style")):
            what = "%s %s" % (model, key)
            self.assertEqual(len(sent_body(song(model, {key: long}), chars(model))[key]), len(long), what)
            p = priced(song(model, {key: long}), chars(model))
            self.assertIsNone(p["strict"]["usd"], what)
            self.assertEqual(p["loose"]["basis"], "guess", what)

    def test_the_frame_rate_of_a_video_step_is_priced_as_it_is_sent(self):
        def cats(key):
            rate = {key: {"options": ["24", "60"], "default": "24"}} if key else {}
            return {"video": [{"id": "x/fps", "pricing": {"per_second": 0.02, "high_fps_threshold": 30, "high_fps_multiplier": 2},
                               "supported_parameters": {"parameters": {"duration": {"options": [5, 10], "default": 5}, **rate}}}]}

        def step(fps, options=None):
            return {"id": "v", "type": "tvideo", "fields": {"model": "x/fps", "prompt": "a fox", "duration": "5", "fps": fps,
                                                            **({"modelOpts": options} if options else {})}}

        def usd(key, node):
            return priced(node, cats(key))["loose"]["usd"]
        for key, fps, options in (("fps", "60", None), ("frames_per_second", "60", None), ("fps", "60", {"fps": "24"}),
                                  ("fps", "24", {"fps": "60"}), ("fps", "", {"fps": "60"}), ("fps", "", None),
                                  (None, "60", None)):
            what = "%s %s %s" % (key, fps, options)
            body = sent_body(step(fps, options), cats(key))
            rate = body.get("fps", body.get("frames_per_second"))
            self.assertEqual(rate, (fps or (options or {}).get("fps") or "24") if key else None, what)
            self.near(usd(key, step(fps, options)), usd(key, step("", {key: rate} if rate else None)), what)
        self.assertGreater(usd("fps", step("", {"fps": "60"})), usd("fps", step("24")), "this price depends on the rate")
        # It is a setting of the step, so strict mode prices it too.
        self.assertIsNotNone(priced(step("60"), cats("fps"))["strict"]["usd"])


# One step of every billable type, each the catalog's price with no free-form settings.
EVERY_CATS = {
    "chat": [{"id": "c/chat", "pricing": {"prompt": 1, "completion": 2}}],
    "image": [{"id": "i/one", "supported_parameters": {"max_output_images": 1, "max_input_images": 1},
               "pricing": {"per_image": {"1024x1024": 0.04}}}],
    "video": [{"id": "v/clip", "supported_parameters": {"parameters": {}}, "pricing": {"per_video": 0.5}}],
    "audio": [{"id": "x/gen", "pricing": {"per_generation": 0.07}}, {"id": "x/stt", "pricing": {"per_generation": 0.1}}],
    "model3d": [{"id": "m/one", "pricing": {"per_run": 0.2}}],
}
EVERY_MODELS = {
    "llm": "c/chat", "vision": "c/chat", "motiondirector": "c/chat", "decide": "c/chat", "decide-branch": "c/chat",
    "image": "i/one", "edit": "i/one", "inpaint": "i/one",
    "tvideo": "v/clip", "ivideo": "v/clip", "vedit": "v/clip", "lipsync": "v/clip", "music": "x/gen", "remix": "x/gen",
    "tts": "x/gen", "transcribe": "x/stt", "cleanvoice": "x/gen", "model3d": "m/one",
}


class StrictFreeFormTest(unittest.TestCase):
    def near(self, actual, expected, msg=""):
        self.assertIsNotNone(actual, msg)
        self.assertLess(abs(actual - expected), 1e-9, "%s %r != %r" % (msg, actual, expected))

    def test_every_billable_type_is_listed(self):
        from nanoodle.graph import CHAT_MAKERS      # always a guess, see test_makers
        by_length = ("splitsong", "videosound")     # a guess until the length is known, see conformance/estimates/audio.json
        self.assertEqual(sorted(MODEL_KINDS), sorted([*EVERY_MODELS, *CHAT_MAKERS, *by_length]))

    def test_strict_mode_prices_no_step_that_sends_free_form_settings_whatever_the_keys_and_the_node_type(self):
        # Not empty: a dict with a key (one holding None too), a list with an item,
        # text that is not blank and is not JSON for {}, and any other value that is
        # not None or False. The JavaScript library sends modelOpts text one
        # character per key, so any modelOpts text but "" is not empty in either library.
        not_empty = [{"seed": 7}, {"a": None}, ["x"], "x", '{"seed":7}', "[]", "null", True, 0, 5]
        as_text = {"modelOpts": [" ", "{}"], "extraJson": []}
        checked = 0
        for ntype, model in EVERY_MODELS.items():
            def node(**fields):
                return {"id": "n", "type": ntype, "fields": dict({"model": model, "prompt": "x"}, **fields)}
            bare = priced(node(), EVERY_CATS)
            self.assertEqual(bare["strict"]["basis"], "catalog", "%s: %s" % (ntype, "; ".join(bare["strict"]["guesses"])))
            for field in ("modelOpts", "extraJson"):
                for v in not_empty + as_text[field]:
                    what = "%s %s=%s" % (ntype, field, label(v))
                    p = priced(node(**{field: v}), EVERY_CATS)
                    self.assertIsNone(p["strict"]["usd"], what)
                    self.assertTrue(any(FREE_FORM in g for g in p["strict"]["guesses"]),
                                    "%s: %s" % (what, "; ".join(p["strict"]["guesses"])))
                    # Loose mode prices these as before: no key or value here moves a price rule.
                    self.assertEqual(p["loose"]["basis"], bare["loose"]["basis"], what)
                    self.near(p["loose"]["usd"], bare["loose"]["usd"], what)
                    checked += 1
        self.assertEqual(checked, len(EVERY_MODELS) * (2 * len(not_empty) + 2))

    def test_an_empty_model_opts_or_extra_json_leaves_the_strict_price_standing_on_every_node_type(self):
        # Empty: None, False, "", a dict with no key or a list with no item; extraJson text that is blank or {} too.
        empty = {"modelOpts": [None, False, "", {}, []],
                 "extraJson": [None, False, "", " ", "{}", " { }\n", {}, []]}
        checked = 0
        for ntype, model in EVERY_MODELS.items():
            def node(**fields):
                return {"id": "n", "type": ntype, "fields": dict({"model": model, "prompt": "x"}, **fields)}
            bare = priced(node(), EVERY_CATS)
            for field in ("modelOpts", "extraJson"):
                for v in empty[field]:
                    what = "%s %s=%s" % (ntype, field, label(v))
                    p = priced(node(**{field: v}), EVERY_CATS)
                    self.assertEqual(p["strict"]["basis"], "catalog", "%s: %s" % (what, "; ".join(p["strict"]["guesses"])))
                    self.near(p["strict"]["usd"], bare["strict"]["usd"], what)
                    checked += 1
        self.assertEqual(checked, len(EVERY_MODELS) * 13)

    def test_strict_mode_leaves_unpriced_a_video_step_whose_model_opts_empties_its_own_lora(self):
        # MiniMax H3 with a LoRA row: an empty lora_url_1 in modelOpts goes out as written.
        h3 = {"video": [next(m for m in FIXTURE["video"] if m["id"] == "minimax-h3")]}
        lora = "https://example.test/style.safetensors"

        def tv(resolution, opts=_ABSENT):
            fields = {"model": "minimax-h3", "prompt": "a fox", "duration": "5", "resolution": resolution,
                      "loras": [{"url": lora, "strength": 1}]}
            if opts is not _ABSENT:
                fields["modelOpts"] = opts
            return {"id": "v", "type": "tvideo", "fields": fields}
        for resolution, usd in (("480p", 0.25), ("768p", 0.5)):
            own = priced(tv(resolution), h3)
            self.assertEqual(own["strict"]["basis"], "catalog", resolution)
            self.near(own["strict"]["usd"], usd, resolution)
            for v in ("", None, " ", False):
                what = "%s lora_url_1=%s" % (resolution, label(v))
                self.assertEqual(sent_body(tv(resolution, {"lora_url_1": v}), h3)["lora_url_1"], v, what)
                p = priced(tv(resolution, {"lora_url_1": v}), h3)
                self.assertIsNone(p["strict"]["usd"], what)
                self.assertTrue(any(FREE_FORM in g for g in p["strict"]["guesses"]), what)

    def test_strict_mode_leaves_unpriced_an_avatar_step_whose_model_opts_holds_an_empty_sound(self):
        # The wired sound goes out, not the empty one. A name the catalog does not list still leaves the price open.
        v2 = {"id": "x/v2", "pricing": {"per_second_by_resolution": {"480p": 0.05, "720p": 0.1, "1080p": 0.2}},
              "supported_parameters": {"parameters": {"duration": {"options": [5, 10], "default": 5},
                                                      "resolution": {"default": "720p", "options": ["480p", "720p", "1080p"]},
                                                      "aspect_ratio": {"default": "16:9"}}}}
        interview = next(m for m in FIXTURE["video"] if m["id"] == "copycat/interview")
        sources = [{"id": "sa", "type": "aupload", "fields": {"audio": WAV_DATA_URL, "duration": 16}},
                   {"id": "sp", "type": "upload", "fields": {"image": PNG_DATA_URL}}]
        wires = [{"from": {"node": "sa", "port": "audio"}, "to": {"node": "n", "port": "audio"}},
                 {"from": {"node": "sp", "port": "image"}, "to": {"node": "n", "port": "image"}}]
        for entry, usd in ((v2, 1.6), (interview, 2.3)):
            def avatar(opts=_ABSENT):
                fields = {"model": entry["id"], "prompt": "talk"}
                if opts is not _ABSENT:
                    fields["modelOpts"] = opts
                return {"id": "n", "type": "lipsync", "fields": fields}
            own = priced(avatar(), {"video": [entry]}, wires, sources)
            self.assertEqual(own["strict"]["basis"], "catalog", entry["id"])
            self.near(own["strict"]["usd"], usd, entry["id"])
            for v in ("", None):
                what = "%s audioDataUrl=%s" % (entry["id"], label(v))
                body = sent_body(avatar({"audioDataUrl": v}), {"video": [entry]}, {"audio": WAV_DATA_URL, "image": PNG_DATA_URL})
                self.assertEqual(body["audioDataUrl"], WAV_DATA_URL, what)
                p = priced(avatar({"audioDataUrl": v}), {"video": [entry]}, wires, sources)
                self.assertIsNone(p["strict"]["usd"], what)
                self.assertTrue(any(FREE_FORM in g for g in p["strict"]["guesses"]), what)

    def test_a_saved_file_that_a_wire_replaces_is_no_reason_for_a_guess(self):
        for ntype, takes, port, source, names in (("ivideo", "image", "image", "upload", ("imageDataUrl",)),
                                                  ("vedit", "video", "video", "vupload", ("videoUrl", "videoDataUrl")),
                                                  ("lipsync", "audio", "audio", "aupload", ("audioUrl", "audioDataUrl"))):
            row = {"id": "m", "architecture": {"input_modalities": ["text", "image", takes]}, "pricing": {"per_second": 0.1},
                   "supported_parameters": {"parameters": {"duration": {"type": "number", "default": 5}}}}
            given = [{"id": "s", "type": source, "fields": {"optional": True}}]
            wire = {"from": {"node": "s", "port": port}, "to": {"node": "n", "port": port}}
            for name in names:
                node = {"id": "n", "type": ntype, "fields": {
                    "model": "m", "prompt": "p", "modelOpts": {name: "https://cdn.example/old"}}}
                for wires in ([], [wire]):
                    guessed = has(priced(node, {"video": [row]}, wires, given), "sends media from modelOpts")
                    self.assertEqual(guessed, not wires, name)


if __name__ == "__main__":
    unittest.main()
