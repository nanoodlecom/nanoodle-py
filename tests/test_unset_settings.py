"""A setting the run leaves out of its request is priced exactly as an empty one.

A duration of 0 was priced as the shortest listed length while the runner
dropped it and the provider billed its own default length. These tests drive
the real runner (an http transport that records the request body and refuses
it: no network, nothing billed) and the estimate over the same empty-looking
values, and check they agree. All compared values are small request bodies
and price lines. Twin of nanoodle-js tests/unset-settings.test.mjs.
"""

import json
import math
import unittest

from tests import fixture
from nanoodle import estimate_graph_cost
from nanoodle.engine import Engine
from nanoodle.errors import NanoodleError
from nanoodle.estimate import node_unit_usd
from nanoodle.graph import Node
from nanoodle.transport import HttpResponse
from nanoodle.unset import is_unset, js_string
from nanoodle.video_reference import check_video_ports, video_entry

# Public catalog snapshot, not a payment receipt.
with open(fixture("audit-1214-catalog.json"), encoding="utf-8") as _fh:
    FIXTURE = json.load(_fh)

PNG_DATA_URL = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
                "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
WAV_DATA_URL = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA="

NAN, INF = float("nan"), float("inf")
# Values that mean "nothing chosen". -0 arrives from JSON ("-0"); NaN and False from code or a form.
EMPTY = [None, "", " ", False, NAN, 0, -0.0, "0", " 0 ", "00", "0.0", "-0"]
# Values that are not text or a number, and numbers a JSON request cannot
# carry. None is a length, size or cap the run can send, so they are empty too.
NOT_TEXT_OR_NUMBER = [[0], ["0"], [" 0 "], [[0]], ["00"], [], [""], ["5"], [5], {}, {"value": 5}, True, INF, -INF]
UNSET = EMPTY + NOT_TEXT_OR_NUMBER

_ABSENT = object()


def label(v):
    if isinstance(v, float) and v == 0 and math.copysign(1, v) < 0:
        return "-0"
    if isinstance(v, (str, list, dict)):
        return json.dumps(v)
    return str(v)


# Shapes the fixture does not cover: a length list with no default under the
# "seconds" wire name, a pricing-block default only, and a music model whose
# duration the runner sends (min/max_duration) at a per-second price.
EXTRA = {
    "video": [
        {"id": "test/seconds-no-default",
         "supported_parameters": {"parameters": {"seconds": {"type": "select", "options": ["4", "8", "12"]}}},
         "pricing": {"per_second": 0.1}},
        {"id": "test/pricing-default",
         "supported_parameters": {"parameters": {"duration": {"type": "integer", "min": 2, "max": 20}}},
         "pricing": {"per_second": 0.05, "default_duration": 6}},
        {"id": "test/no-length-param",
         "supported_parameters": {"parameters": {"resolution": {"type": "select", "default": "720p",
                                                                "options": ["720p"]}}},
         "pricing": {"per_second": 0.1}},
        {"id": "test/flat-no-length-param", "supported_parameters": {"parameters": {}},
         "pricing": {"per_video": 0.3}},
        {"id": "test/resolution-no-default",
         "supported_parameters": {"parameters": {"resolution": {"type": "select", "options": ["720p", "1080p"]}}},
         "pricing": {"per_second": 0.1}},
        # Lengths spelt as text by the catalog itself (Luma Ray 3.2 and Veo 2 list "5s").
        {"id": "test/spelt-lengths",
         "supported_parameters": {"parameters": {"duration": {"type": "select", "default": "5s",
                                                              "options": [{"value": "5s"}, {"value": "10s"}]}}},
         "pricing": {"per_second": 0.1}},
    ],
    "audio": [
        {"id": "test/music-per-second", "supported_parameters": {"min_duration": 5, "max_duration": 300},
         "pricing": {"per_second": 0.01, "minimum": 0}},
        {"id": "test/remix-per-second", "supported_parameters": {"min_duration": 5, "max_duration": 120},
         "pricing": {"per_second": 0.02, "minimum": 0}},
        {"id": "test/remix-per-interval", "supported_parameters": {"min_duration": 3, "max_duration": 600},
         "pricing": {"per_billing_interval": 0.75, "billing_interval_seconds": 60, "minimum": 0.75}},
        {"id": "test/music-stated-default", "supported_parameters": {"min_duration": 5, "max_duration": 300},
         "pricing": {"per_second": 0.01, "minimum": 0, "default_duration": 45}},
    ],
}
CATS = dict(FIXTURE, video=FIXTURE["video"] + EXTRA["video"], audio=FIXTURE["audio"] + EXTRA["audio"])


VOICE = {"audio": "https://media.invalid/voice.mp3"}


def edit_inputs(model):
    """A lip-sync model refuses a clip without the sound for the lips, and other models refuse the sound."""
    clip = {"video": "https://media.invalid/in.mp4"}
    try:
        check_video_ports("vedit", video_entry(CATS, model), {}, ["audio"])
    except NanoodleError:
        return clip
    return {**clip, **VOICE}


def sent_body(node, inp=None, cats=CATS, numbers_as_text=False):
    """The JSON body the runner POSTs for one node, or None when it sent nothing.
    ``numbers_as_text`` keeps each number as the body spells it."""
    bodies = []

    def http(method, url, headers=None, body=None, timeout=None):
        if method == "POST":
            bodies.append(json.loads(body, parse_int=str, parse_float=str) if numbers_as_text else json.loads(body))
        return HttpResponse(400, {"content-type": "application/json"}, b'{"error":"test stops here"}')

    engine = Engine("test-key", "https://api.invalid", http)
    engine.catalog = cats
    try:
        engine.run_node(Node(node["id"], node["type"], dict(node["fields"])), dict(inp or {}),
                        lambda *a, **k: None)
    except NanoodleError:
        pass   # the refused request; any other error is a runner bug and fails the test
    return bodies[0] if bodies else None


def priced(node, cats=CATS):
    """One node's price line, normal and strict."""
    def line(strict):
        it = estimate_graph_cost({"nodes": [node], "links": []}, cats, strict=strict).items[0]
        return {"usd": it["usd"], "basis": it["basis"], "guesses": it.get("guesses") or []}
    return {"loose": line(False), "strict": line(True)}


def with_field(node, field, v):
    fields = dict(node["fields"])
    if v is _ABSENT:
        fields.pop(field, None)
    else:
        fields[field] = v
    return dict(node, fields=fields)


def with_opts(node, **opts):
    return dict(node, fields=dict(node["fields"], modelOpts=opts))


def close(a, b):
    return a is not None and abs(a - b) < 1e-9


class UnsetSettingsTest(unittest.TestCase):
    maxDiff = 2000

    def assert_empty_agrees(self, node, field, inp=None, values=UNSET):
        """For each empty value: the runner sends the same request as for the
        field left out, and the estimate prices it the same way (usd, basis,
        reasons)."""
        absent = with_field(node, field, _ABSENT)
        absent_body = sent_body(absent, inp)
        self.assertIsNotNone(absent_body, "%s %s: the runner sent a request" % (node["type"], node["fields"]["model"]))
        absent_price = priced(absent)
        checked = 0
        for v in values:
            n = with_field(node, field, v)
            what = "%s %s %s=%s" % (node["type"], node["fields"]["model"], field, label(v))
            self.assertEqual(sent_body(n, inp), absent_body, what + ": the runner sends what it sends for an empty field")
            self.assertEqual(priced(n), absent_price, what + ": priced as an empty field")
            checked += 1
        return checked

    def test_is_unset(self):
        # Empty, False, NaN, zero and anything not text or a number are unset; other values are settings.
        for v in [None] + UNSET + ["+0", ".0", "0x0", lambda: 5, object()]:
            self.assertIs(is_unset(v), True, label(v))
        for v in (1, "1", " 5 ", "5s", "auto", "720p", "1024x1024", "0.5", -1, "-1", "NaN", "abc"):
            self.assertIs(is_unset(v), False, label(v))

    def test_large_integers_are_written_as_javascript_writes_them(self):
        # Every JavaScript number is a double, so String(2**53 + 1) is
        # "9007199254740992". A guess quoting such a setting wrote the exact
        # integer instead, and its text differed from the JavaScript one.
        for v, text in ((2 ** 53, "9007199254740992"), (2 ** 53 + 1, "9007199254740992"),
                        (2 ** 53 + 3, "9007199254740996"), (-(2 ** 53 + 3), "-9007199254740996"),
                        (123456789012345678901, "123456789012345680000"), (10 ** 400, "Infinity"),
                        ([2 ** 53 + 1], "9007199254740992"), (-7, "-7"), (10 ** 20, "100000000000000000000"),
                        ([1, [None, [], ["a", [True]]], {}], "1,,,a,true,[object Object]"), ([], ""), ([[], []], ",")):
            self.assertEqual(js_string(v), text, repr(v)[:30])
        image = {"image": [{"id": "m", "pricing": {"per_image": {"1k": 0.02, "2k": 0.06}}}]}
        p = priced({"id": "i", "type": "image", "fields": {"model": "m", "prompt": "x", "size": 2 ** 53 + 1}}, image)
        self.assertIn('the catalog lists no price for "9007199254740992"', p["loose"]["guesses"])

    def test_empty_video_duration_resolution_and_aspect(self):
        checked = 0
        for m in CATS["video"]:
            for ntype in ("tvideo", "ivideo"):
                node = {"id": "v", "type": ntype, "fields": {"model": m["id"], "prompt": "a fox"}}
                inp = {"image": PNG_DATA_URL} if ntype == "ivideo" else {}
                for field in ("duration", "resolution", "aspect"):
                    checked += self.assert_empty_agrees(node, field, inp)
        self.assertEqual(checked, len(CATS["video"]) * 2 * 3 * len(UNSET))

    def test_empty_duration_of_a_video_edit_or_avatar_step(self):
        checked = 0
        for m in CATS["video"]:
            checked += self.assert_empty_agrees({"id": "v", "type": "vedit", "fields": {"model": m["id"], "prompt": "x"}},
                                                "duration", edit_inputs(m["id"]))
            checked += self.assert_empty_agrees({"id": "v", "type": "lipsync", "fields": {"model": m["id"], "prompt": "x"}},
                                                "duration", {"image": PNG_DATA_URL, **VOICE})
        self.assertEqual(checked, len(CATS["video"]) * 2 * len(UNSET))

    def test_unsent_edit_or_avatar_length_is_only_a_hint(self):
        # With no duration parameter the runner does not send the node's length
        # (model_settings.py). The estimate still follows it as a hint of the input's
        # length, but it is not the catalog's price for what is sent.
        checked = 0
        for m in CATS["video"]:
            pp = (m.get("supported_parameters") or {}).get("parameters") or {}
            if pp.get("duration") or pp.get("seconds") or (m.get("pricing") or {}).get("unit") == "input_video_second":
                continue
            for ntype, inp in (("vedit", edit_inputs(m["id"])), ("lipsync", {"image": PNG_DATA_URL, **VOICE})):
                node = {"id": "v", "type": ntype, "fields": {"model": m["id"], "prompt": "x"}}
                for d in ("1", "3", "10"):
                    what = "%s %s %s" % (ntype, m["id"], d)
                    body = sent_body(with_field(node, "duration", d), inp)
                    self.assertTrue(body is not None and "duration" not in body, what + ": no length is sent")
                    p = priced(with_field(node, "duration", d))
                    if p["loose"]["usd"] is not None:
                        self.assertEqual(p["loose"]["basis"], "guess", what)
                        self.assertTrue(any("does not send this length" in g for g in p["loose"]["guesses"]), what)
                    self.assertIsNone(p["strict"]["usd"], what + ": strict refuses it")
                    checked += 1
        self.assertGreaterEqual(checked, 6)

    def test_length_sent_to_a_model_with_no_duration_parameter(self):
        # Text/Image to Video sends the node's length anyway; the provider may ignore a parameter it does not list.
        for ntype in ("tvideo", "ivideo"):
            inp = {"image": PNG_DATA_URL} if ntype == "ivideo" else {}
            node = {"id": "v", "type": ntype, "fields": {"model": "test/no-length-param", "prompt": "x", "duration": "1"}}
            self.assertEqual(sent_body(node, inp)["duration"], "1")
            p = priced(node)
            self.assertTrue(close(p["loose"]["usd"], 0.1), p["loose"]["usd"])   # the estimate still follows the length it sends
            self.assertEqual(p["loose"]["basis"], "guess")
            self.assertTrue(any("lists no duration parameter" in g for g in p["loose"]["guesses"]), p["loose"]["guesses"])
            self.assertIsNone(p["strict"]["usd"])
            # A flat clip price does not depend on the length: still the catalog's price.
            flat = priced({"id": "v", "type": ntype, "fields": {"model": "test/flat-no-length-param", "prompt": "x",
                                                                "duration": "1"}})
            self.assertEqual(flat["strict"]["basis"], "catalog")
            # A model that lists its lengths in the pricing block (Hailuo 2.3 Pro, 5 s) keeps a listed length as "catalog".
            self.assertEqual(priced({"id": "v", "type": ntype, "fields": {"model": "minimax-hailuo-23-pro", "prompt": "x",
                                                                          "duration": "5"}})["strict"]["basis"], "catalog")

    def test_duration_of_zero_is_the_default_length_not_the_shortest(self):
        # Each was quoted at the shortest length while the provider billed its default.
        for model, wire, usd, was in (
            ("google/gemini-omni-flash/v1.1", "8", 1.04, 0.39),
            ("pruna-ai/p-video-2/text-to-video", "5", 0.125, 0.025),
            ("kling-4.0", "5", 1.2925, 0.7755),
            ("sand-ai/magi-2", "5", 0.40, 0.32),
            ("copycat/interview", "15", 2.2, 1.5),
        ):
            for v in (0, -0.0, "0", "00", " 0 ", False):
                what = "%s %s" % (model, label(v))
                node = {"id": "v", "type": "tvideo", "fields": {"model": model, "prompt": "a fox", "duration": v}}
                p = priced(node)
                self.assertTrue(close(p["loose"]["usd"], usd), "%s: %r != %r (was %r)" % (what, p["loose"]["usd"], usd, was))
                self.assertEqual(p["strict"]["basis"], "catalog", what)
                self.assertEqual(sent_body(node).get("duration"), wire, what + ": the runner sends the default length")
        # No default anywhere: an empty length is the unstated-length guess, not the shortest listed length.
        p = priced({"id": "v", "type": "tvideo", "fields": {"model": "test/seconds-no-default", "prompt": "x",
                                                            "seconds": 0, "duration": 0}})
        self.assertTrue(close(p["loose"]["usd"], 1.2), p["loose"]["usd"])   # 12 s, the longest listed
        self.assertEqual(p["loose"]["basis"], "guess")
        self.assertIsNone(p["strict"]["usd"])

    def test_zero_model_opts_duration_is_no_length_either(self):
        # A length list with no default: a modelOpts copy goes out when the node has no length.
        base = {"id": "v", "type": "tvideo", "fields": {"model": "test/seconds-no-default", "prompt": "x"}}
        absent = priced(base)
        for v in EMPTY + [INF, -INF]:
            p = priced(with_opts(base, seconds=v))
            self.assertEqual(p["loose"], absent["loose"], "modelOpts.seconds=" + label(v))
            # Strict mode prices no step that sends modelOpts.
            self.assertIsNone(p["strict"]["usd"], "modelOpts.seconds=" + label(v))
        # modelOpts goes out as written, so a list, an object or True there is
        # still sent. The catalog cannot say what the provider bills for it: a
        # guess, never the catalog's price, and unpriced in strict mode. (Where
        # the node's own length or the parameter's default goes out, it replaces
        # the modelOpts copy, so that copy does not matter.)
        listed = {"id": "v", "type": "tvideo", "fields": {"model": "test/resolution-no-default", "prompt": "x"}}
        for node, key in ((base, "seconds"), (listed, "resolution")):
            for v in ([0], ["0"], ["20"], [], {}, {"value": 5}, True):
                p = priced(with_opts(node, **{key: v}))
                what = "%s modelOpts.%s=%s" % (node["fields"]["model"], key, label(v))
                self.assertIsNone(p["strict"]["usd"], what)
                self.assertEqual(p["loose"]["basis"], "guess", what)
                self.assertTrue(any("not text or a number" in g for g in p["loose"]["guesses"]),
                                "%s: %s" % (what, "; ".join(p["loose"]["guesses"])))

    def test_length_in_a_list_is_not_sent_and_priced_as_none(self):
        # Music: [0] went out as duration 0 and was priced at the minimum, 0.0033,
        # against 0.99 for the stated 30 s default.
        for v in ([0], ["0"], [" 0 "], [[0]], ["00"], [], [""], ["30"], True):
            node = {"id": "a", "type": "music", "fields": {"model": "mirelo-ai/sfx2.0", "prompt": "a song", "duration": v}}
            self.assertNotIn("duration", sent_body(node), "music %s: no length is sent" % label(v))
            p = priced(node)
            self.assertTrue(close(p["strict"]["usd"], 0.99), "music %s: %r != 0.99" % (label(v), p["strict"]["usd"]))
            self.assertEqual(p["strict"]["basis"], "catalog", "music " + label(v))
        # Video: kling-4.0 [0] went out as [0] and was priced at the 3 s minimum,
        # 0.7755; kling-v30-std [] at 0.252. Both now send and price the default.
        for model, wire, usd in (("kling-4.0", "5", 1.2925), ("kling-v30-std", "5", 0.42)):
            for v in ([0], ["0"], ["4"], [], [""], True, {}):
                what = "%s %s" % (model, label(v))
                node = {"id": "v", "type": "tvideo", "fields": {"model": model, "prompt": "a fox", "duration": v}}
                self.assertEqual(sent_body(node).get("duration"), wire, what + ": the runner sends the default length")
                p = priced(node)
                self.assertTrue(close(p["strict"]["usd"], usd), "%s: %r != %r" % (what, p["strict"]["usd"], usd))
                self.assertEqual(p["strict"]["basis"], "catalog", what)

    def test_video_length_that_is_not_a_plain_number_is_a_guess(self):
        # The runner sends a video length as written to a model that lists none.
        # "5s", "-5" or "null" was read as a number and priced at the shortest or
        # first listed length as "catalog", below the default the provider may bill
        # instead. A model that lists its lengths gets its default instead.
        reason = "not a plain number of seconds"
        for ntype in ("tvideo", "ivideo"):
            inp = {"image": PNG_DATA_URL} if ntype == "ivideo" else {}
            # "auto" is a choice kling-4.0 lists, but it names no length.
            for v in ("5s", "0s", "-5", -5, "0:0", "1e-9", "0x5", "null", "NaN", "off", "Infinity", "５", "auto"):
                what = "%s %s" % (ntype, label(v))
                node = {"id": "v", "type": ntype, "fields": {"model": "kling-4.0", "prompt": "a fox", "duration": v}}
                if v != "auto":
                    self.assertEqual(sent_body(node, inp).get("duration"), "5", what + ": the default is sent")
                    node = with_field(node, "model", "test/no-length-param")
                self.assertEqual(sent_body(node, inp).get("duration"), v, what + ": sent as written")
                p = priced(node)
                self.assertIsNone(p["strict"]["usd"], what)
                self.assertEqual(p["loose"]["basis"], "guess", what)
                self.assertTrue(any(reason in g for g in p["loose"]["guesses"]),
                                "%s: %s" % (what, "; ".join(p["loose"]["guesses"])))
            for v in ("5", " 5 ", "10", 5, 10):
                p = priced({"id": "v", "type": ntype, "fields": {"model": "kling-4.0", "prompt": "a fox", "duration": v}})
                self.assertEqual(p["strict"]["basis"], "catalog", "%s %s" % (ntype, label(v)))
            # Plain digits too long for a number were read as no length and priced at the default.
            huge = priced({"id": "v", "type": ntype, "fields": {"model": "test/no-length-param", "prompt": "a fox",
                                                                "duration": "9" * 400}})
            self.assertIsNone(huge["strict"]["usd"], ntype + " 400 digits")
            self.assertTrue(any(reason in g for g in huge["loose"]["guesses"]), ntype + " 400 digits")
            # The catalog's own spelling of a length is the catalog's price; one it does not list goes out as the default.
            for v, usd in (("5s", 0.5), ("10s", 1)):
                p = priced({"id": "v", "type": ntype, "fields": {"model": "test/spelt-lengths", "prompt": "a fox",
                                                                 "duration": v}})
                self.assertEqual(p["strict"]["basis"], "catalog", "%s spelt %s" % (ntype, v))
                self.assertTrue(close(p["strict"]["usd"], usd), "%s spelt %s: %r" % (ntype, v, p["strict"]["usd"]))
            seven = priced({"id": "v", "type": ntype, "fields": {"model": "test/spelt-lengths", "prompt": "a fox",
                                                                 "duration": "7s"}})
            self.assertTrue(close(seven["strict"]["usd"], 0.5), ntype + " spelt 7s goes out as 5s")
        # A modelOpts copy goes out as written too.
        base = {"id": "v", "type": "tvideo", "fields": {"model": "test/seconds-no-default", "prompt": "x"}}
        opts = priced(with_opts(base, seconds="8s"))
        self.assertIsNone(opts["strict"]["usd"])
        self.assertTrue(any(reason in g for g in opts["loose"]["guesses"]), "; ".join(opts["loose"]["guesses"]))
        eight = priced(with_opts(base, seconds="8"))
        self.assertEqual(eight["loose"]["basis"], "catalog")
        self.assertTrue(close(eight["loose"]["usd"], 0.8), eight["loose"]["usd"])
        self.assertIsNone(eight["strict"]["usd"])   # strict mode prices no step that sends modelOpts
        # A Music length goes out as a number, held to the model's range, so a negative one is the shortest it makes.
        for v in ("-5", -5, "-0.5"):
            node = {"id": "a", "type": "music", "fields": {"model": "test/music-per-second", "prompt": "x", "duration": v}}
            self.assertEqual(sent_body(node)["duration"], 5, label(v))
            self.assertTrue(close(priced(node)["strict"]["usd"], 0.05), label(v))

    def test_unsent_source_length_is_no_hint_for_the_step_it_feeds(self):
        # An Avatar step's length follows its audio source, and a video edit billed by
        # the input's seconds follows its source clip. A source length that is not text
        # or a number is not sent, so the source makes its default length: the step it
        # feeds is priced exactly as with the source's length left empty.
        def lines(graph, cats=CATS):
            return " ".join("%s:%s/%s" % (x["node_id"], x["usd"], x["basis"])
                            for x in estimate_graph_cost(graph, cats).items)

        def avatar(v):
            src = {"id": "a", "type": "music", "fields": {"model": "mirelo-ai/sfx2.0", "prompt": "x"}}
            return {"nodes": [with_field(src, "duration", v),
                              {"id": "l", "type": "lipsync", "fields": {"model": "heygen/heygen-video-1", "prompt": "x"}}],
                    "links": [{"id": "k", "from": {"node": "a", "port": "audio"}, "to": {"node": "l", "port": "audio"}}]}
        upscale = {"id": "test/input-seconds", "supported_parameters": {"parameters": {}},
                   "pricing": {"unit": "input_video_second", "per_second_by_output_resolution": {"1080p": 0.08},
                               "default_resolution": "1080p"}}
        cat2 = dict(CATS, video=CATS["video"] + [upscale])

        def edit(v):
            src = {"id": "s", "type": "tvideo", "fields": {"model": "kling-4.0", "prompt": "x"}}
            return {"nodes": [with_field(src, "duration", v),
                              {"id": "e", "type": "vedit", "fields": {"model": upscale["id"], "prompt": "x"}}],
                    "links": [{"id": "k", "from": {"node": "s", "port": "video"}, "to": {"node": "e", "port": "video"}}]}
        for v in (["30"], [30], ["5"], True, {"value": 30}):
            self.assertEqual(lines(avatar(v)), lines(avatar(_ABSENT)), "avatar audio " + label(v))
            self.assertEqual(lines(edit(v), cat2), lines(edit(_ABSENT), cat2), "edit source " + label(v))
        # A length that is sent still is the hint.
        self.assertNotEqual(lines(avatar("30")), lines(avatar(_ABSENT)))
        self.assertNotEqual(lines(edit("10"), cat2), lines(edit(_ABSENT), cat2))
        # Clean voice is priced by its source's length knob, else 30 s.
        clean = {"audio": [{"id": "test/clean", "pricing": {"per_second": 0.002}}]}

        def cleaned(v):
            graph = {"nodes": [{"id": "s", "type": "aupload", "fields": {"duration": v}},
                               {"id": "n", "type": "cleanvoice", "fields": {"model": "test/clean"}}],
                     "links": [{"id": "k", "from": {"node": "s", "port": "audio"}, "to": {"node": "n", "port": "audio"}}]}
            return estimate_graph_cost(graph, clean).usd
        for v in (["20"], [20], True, {"value": 20}, 0, "0"):
            self.assertAlmostEqual(cleaned(v), 0.06, msg=label(v))
        self.assertAlmostEqual(cleaned("20"), 0.04)
        # The knob's leading number, as the JavaScript estimate reads it.
        for v, secs in (("720p", 720), ("1_000", 1), (" 12.5s", 12.5), ("\uff15", 30), ("\u0665", 30),
                        ("0x10", 30), ("-5", 30), (45, 45)):
            self.assertAlmostEqual(cleaned(v), secs * 0.002, msg=repr(v))

    def test_empty_image_size_or_variation_count(self):
        checked = 0
        for m in CATS["image"]:
            node = {"id": "i", "type": "image", "fields": {"model": m["id"], "prompt": "a fox"}}
            checked += self.assert_empty_agrees(node, "size")
            # This runner reads the variation count with float(), so a list
            # (even one holding 5) asks for one image, and is priced as one.
            checked += self.assert_empty_agrees(node, "variations")
            checked += self.assert_empty_agrees({"id": "i", "type": "edit", "fields": {"model": m["id"], "prompt": "a fox"}},
                                                "size", {"image": PNG_DATA_URL})
        self.assertEqual(checked, len(CATS["image"]) * 3 * len(UNSET))
        # A seed goes out as given (0 is a seed) and never changes the price.
        for m in CATS["image"]:
            node = {"id": "i", "type": "image", "fields": {"model": m["id"], "prompt": "a fox"}}
            absent = priced(node)
            for v in UNSET + [7, "42"]:
                self.assertEqual(priced(with_field(node, "seed", v)), absent, "%s seed=%s" % (m["id"], label(v)))

    def test_more_images_than_the_catalog_lists_are_neither_sent_nor_priced(self):
        # n is cut to the catalog's max_output_images (1 when it lists none).
        cats = {"image": [
            {"id": "test/four-at-most", "pricing": {"per_image": {"1024x1024": 0.06}},
             "supported_parameters": {"max_output_images": 4}},
            {"id": "test/count-not-listed", "pricing": {"per_image": {"1024x1024": 0.06}}},
            {"id": "test/free", "pricing": {"per_image": {"1024x1024": 0}}},
        ]}
        for model, v, n in (("test/four-at-most", 5, 4), ("test/four-at-most", "10", 4),
                            ("test/count-not-listed", 4, 1), ("test/count-not-listed", "2.5", 1)):
            node = {"id": "i", "type": "image", "fields": {"model": model, "prompt": "a fox", "variations": v}}
            what = "%s variations=%s" % (model, label(v))
            self.assertEqual(sent_body(node, cats=cats)["n"], n, what)
            line = priced(node, cats)
            self.assertTrue(close(line["strict"]["usd"], 0.06 * n), what)
            self.assertEqual((line["strict"]["basis"], line["strict"]["guesses"]), ("catalog", []), what)
        for model, v, n, usd in (("test/four-at-most", 4, 4, 0.24), ("test/four-at-most", "1", 1, 0.06),
                                 ("test/count-not-listed", None, 1, 0.06), ("test/free", 3, 1, 0)):
            node = {"id": "i", "type": "image", "fields": {"model": model, "prompt": "a fox", "variations": v}}
            what = "%s variations=%s" % (model, label(v))
            self.assertEqual(sent_body(node, cats=cats)["n"], n, what)
            line = priced(node, cats)
            self.assertTrue(close(line["strict"]["usd"], usd), what)
            self.assertEqual((line["strict"]["basis"], line["strict"]["guesses"]), ("catalog", []), what)

    def test_empty_music_or_remix_length(self):
        checked = 0
        for m in CATS["audio"]:
            checked += self.assert_empty_agrees({"id": "a", "type": "music", "fields": {"model": m["id"], "prompt": "a song",
                                                                                     "lyrics": "la"}}, "duration")
            checked += self.assert_empty_agrees({"id": "a", "type": "remix", "fields": {"model": m["id"], "prompt": "a cover",
                                                                                     "lyrics": "la"}}, "duration", {"audio": WAV_DATA_URL})
        self.assertEqual(checked, len(CATS["audio"]) * 2 * len(UNSET))
        # A length the runner cannot read as a number ("30s") is not sent, so it is not priced either.
        for ntype in ("music", "remix"):
            node = {"id": "a", "type": ntype, "fields": {"model": "test/music-per-second", "prompt": "x"}}
            inp = {"audio": WAV_DATA_URL} if ntype == "remix" else {}
            self.assertNotIn("duration", sent_body(with_field(node, "duration", "30s"), inp))
            self.assertEqual(priced(with_field(node, "duration", "30s")), priced(node), '%s "30s"' % ntype)
        # A remix whose catalog bills no per-second rate does not send its length: priced as an empty one.
        remix = {"id": "a", "type": "remix", "fields": {"model": "test/remix-per-interval", "prompt": "x", "duration": "300"}}
        self.assertNotIn("duration", sent_body(remix, {"audio": WAV_DATA_URL}))
        self.assertEqual(priced(remix), priced(with_field(remix, "duration", _ABSENT)))
        # With no length sent the provider makes its default length. The catalog does not state it here,
        # so the assumed 30 s is a guess (strict: unpriced); where it does state one, that is the price.
        blank = priced({"id": "a", "type": "music", "fields": {"model": "test/music-per-second", "prompt": "x", "duration": 0}})
        self.assertTrue(close(blank["loose"]["usd"], 0.30), blank["loose"]["usd"])
        self.assertEqual(blank["loose"]["basis"], "guess")
        self.assertIsNone(blank["strict"]["usd"])
        stated = priced({"id": "a", "type": "music", "fields": {"model": "test/music-stated-default", "prompt": "x",
                                                                "duration": "0"}})
        self.assertTrue(close(stated["loose"]["usd"], 0.45), stated["loose"]["usd"])
        self.assertEqual(stated["strict"]["basis"], "catalog")
        # A sent length stays the catalog's price.
        sent = priced({"id": "a", "type": "music", "fields": {"model": "test/music-per-second", "prompt": "x",
                                                              "duration": "60"}})
        self.assertTrue(close(sent["strict"]["usd"], 0.60), sent["strict"]["usd"])
        self.assertEqual(sent["strict"]["basis"], "catalog")

    def test_length_for_a_model_with_no_duration_range_is_not_sent(self):
        # A Music length goes only to a model whose catalog entry lists a
        # duration range, and a Remix length only when it also bills per
        # second. This runner used to send it to every model while the
        # estimate priced the provider's default length; it now leaves it out
        # where the JavaScript runner does, so the request and the price agree.
        cats = dict(CATS, audio=CATS["audio"] + [
            {"id": "test/no-range-stated", "supported_parameters": {"voices": ["a"]},
             "pricing": {"per_second": 0.01, "default_duration": 45}},
            {"id": "test/no-range", "supported_parameters": {}, "pricing": {"per_second": 0.01}},
            {"id": "test/no-params", "pricing": {"per_second": 0.01, "default_duration": 45}},
        ])
        for ntype in ("music", "remix"):
            inp = {"audio": WAV_DATA_URL} if ntype == "remix" else {}

            def node(model, d=_ABSENT):
                return with_field({"id": "a", "type": ntype, "fields": {"model": model, "prompt": "x"}}, "duration", d)
            models = ["test/no-range-stated", "test/no-range"] + (["test/remix-per-interval"] if ntype == "remix" else [])
            for model in models:
                empty = priced(node(model), cats)
                for d in ("300", 300, "45", 45, "5", 12.5, "0x10", "-5", "1e3"):
                    what = "%s %s %s" % (ntype, model, label(d))
                    self.assertNotIn("duration", sent_body(node(model, d), inp, cats), what)
                    self.assertEqual(priced(node(model, d), cats), empty, what + ": priced as an empty length")
            # The default length the provider makes is priced: stated, else 30 s as a guess.
            stated = priced(node("test/no-range-stated", "300"), cats)
            self.assertTrue(close(stated["strict"]["usd"], 0.45), stated["strict"]["usd"])
            self.assertEqual(stated["strict"]["basis"], "catalog")
            bare = priced(node("test/no-range", "300"), cats)
            self.assertTrue(close(bare["loose"]["usd"], 0.30), bare["loose"]["usd"])
            self.assertIsNone(bare["strict"]["usd"])
            self.assertTrue(any("sends no length" in g for g in bare["loose"]["guesses"]), bare["loose"]["guesses"])
            # A model with a range (and, for Remix, a per-second rate) is sent its length, priced as sent.
            ranged = node("test/remix-per-second" if ntype == "remix" else "test/music-per-second", "60")
            self.assertEqual(sent_body(ranged, inp, cats)["duration"], 60)
            rate = 0.02 if ntype == "remix" else 0.01
            self.assertTrue(close(priced(ranged, cats)["strict"]["usd"], rate * 60), priced(ranged, cats)["strict"]["usd"])
            # With no catalog, for a model the catalog does not list, or for an
            # entry with no parameters, the length goes out as set.
            for model, c in (("test/no-range", None), ("test/not-listed", cats), ("test/no-params", cats)):
                self.assertEqual(sent_body(node(model, "300"), inp, c).get("duration"), 300, "%s %s" % (ntype, model))
        # Music needs only the range: a model billed per interval is sent its length.
        music = {"id": "a", "type": "music", "fields": {"model": "test/remix-per-interval", "prompt": "x", "duration": "300"}}
        self.assertEqual(sent_body(music, None, cats)["duration"], 300)
        self.assertTrue(close(priced(music, cats)["strict"]["usd"], 0.75 * 5), priced(music, cats)["strict"]["usd"])

    def test_a_duration_range_from_zero_is_a_range(self):
        # A range is listed when min_duration and max_duration are there at all,
        # 0 included, as JavaScript reads them (!= null), not when they are truthy.
        cats = dict(CATS, audio=[
            {"id": "test/from-zero", "supported_parameters": {"min_duration": 0, "max_duration": 300},
             "pricing": {"per_second": 0.01}},
            {"id": "test/zero-to-zero", "supported_parameters": {"min_duration": 0, "max_duration": 0},
             "pricing": {"per_second": 0.01}},
        ])
        for ntype, inp in (("music", None), ("remix", {"audio": WAV_DATA_URL})):
            node = {"id": "a", "type": ntype, "fields": {"model": "test/from-zero", "prompt": "x", "duration": "60"}}
            self.assertEqual(sent_body(node, inp, cats).get("duration"), 60, ntype)
            p = priced(node, cats)
            self.assertTrue(close(p["strict"]["usd"], 0.60), "%s: %r" % (ntype, p["strict"]["usd"]))
            self.assertEqual((p["strict"]["basis"], p["strict"]["guesses"]), ("catalog", []), ntype)
            zero = with_field(node, "model", "test/zero-to-zero")
            self.assertEqual(sent_body(zero, inp, cats).get("duration"), 0, ntype + ": held to the range")

    def test_a_length_past_the_largest_number_is_no_length(self):
        # A stored number must be finite, so "1e400" and "Infinity" count as not
        # set: nothing goes out and the estimate prices no length. A length is held to the
        # model's range. Without one a whole number from 1e21 up is written in exponent form.
        for ntype, inp, model, absent_usd, longest in (
                ("music", None, "test/music-per-second", 0.30, "300"),
                ("remix", {"audio": WAV_DATA_URL}, "test/remix-per-second", 0.60, "120")):
            for m, cats in ((model, CATS), ("test/not-listed", None)):
                node = {"id": "a", "type": ntype, "fields": {"model": m, "prompt": "x"}}
                for d in ("Infinity", "-Infinity", "1e400", "-1e400"):
                    what = "%s %s %s" % (ntype, m, d)
                    body = sent_body(with_field(node, "duration", d), inp, cats)
                    self.assertNotIn("duration", body, what)
                    if cats is not None:
                        self.assertEqual(priced(with_field(node, "duration", d)), priced(node), what)
                        self.assertTrue(close(priced(node)["loose"]["usd"], absent_usd), what)
                for d, text in (("1e21", "1e+21"), (1e21, "1e+21"), ("123e20", "1.23e+22"),
                                ("1e20", "100000000000000000000"), ("60", "60")):
                    what = "%s %s %s" % (ntype, m, label(d))
                    body = sent_body(with_field(node, "duration", d), inp, cats, numbers_as_text=True)
                    self.assertEqual(body["duration"], text if cats is None or text == "60" else longest, what)

    def test_a_catalog_kind_that_is_not_a_list_is_not_read(self):
        # The runner reads a kind's catalog entries from a list alone, as
        # JavaScript does, so for a kind given as a dict keyed by id, or as one
        # entry, it sends a Music length the catalog would have kept out. The
        # estimate read the entry and priced the length as left out, "catalog"
        # at a tenth of the bill. It now reads lists alone too: unpriced, as in
        # JavaScript.
        music = {"id": "test/music-no-range", "supported_parameters": {"voices": ["a"]},
                 "pricing": {"per_second": 0.015, "default_duration": 30}}
        video = {"id": "test/video-no-resolution",
                 "supported_parameters": {"parameters": {"duration": {"type": "integer", "min": 1, "max": 10, "default": 5}}},
                 "pricing": {"per_second_by_resolution": {"720p": 0.1, "1080p": 0.3}, "default_resolution": "720p"}}
        song = {"id": "a", "type": "music", "fields": {"model": music["id"], "prompt": "a song", "duration": 300}}
        clip = {"id": "v", "type": "tvideo", "fields": {"model": video["id"], "prompt": "a fox", "resolution": "1080p",
                                                        "duration": 10}}
        self.assertNotIn("duration", sent_body(song, cats={"audio": [music]}))
        for node, kind, entry, listed_usd in ((song, "audio", music, 0.45), (clip, "video", video, 1.0)):
            p = priced(node, {kind: [entry]})
            self.assertTrue(close(p["strict"]["usd"], listed_usd), "%s: %r" % (kind, p["strict"]["usd"]))
            self.assertEqual(p["strict"]["basis"], "catalog", kind)
            for shape, bucket in (("by id", {entry["id"]: entry}), ("one entry", entry)):
                cats = {kind: bucket}
                what = "%s %s" % (kind, shape)
                if kind == "audio":
                    self.assertEqual(sent_body(node, cats=cats)["duration"], 300, what)
                p = priced(node, cats)
                self.assertEqual(p["loose"], {"usd": None, "basis": None, "guesses": []}, what)
                self.assertEqual(p["strict"], p["loose"], what)
                self.assertIsNone(node_unit_usd(node, cats), what)

    def test_a_parameter_listed_as_null_is_not_listed(self):
        # The runner asked whether the catalog has a video parameter by its key,
        # so a resolution listed as None went out (1080p) while the estimate,
        # reading the catalog as the JavaScript library does, priced the
        # default 720p as the catalog's price. A None, False, 0 or blank entry
        # lists nothing; an empty dict does.
        dur = {"type": "integer", "min": 1, "max": 10, "default": 5}
        rates = {"per_second_by_resolution": {"720p": 0.1, "1080p": 0.2}, "default_resolution": "720p"}
        models = [{"id": "test/res-" + label(v), "supported_parameters": {"parameters": {"resolution": v, "duration": dur}},
                   "pricing": rates} for v in (None, False, 0, "", {})]
        models.append({"id": "test/seconds-beside-null",
                       "supported_parameters": {"parameters": {"duration": None, "seconds": {
                           "type": "select", "options": ["4", "8"], "default": "8"}}},
                       "pricing": {"per_second": 0.1}})
        cats = dict(CATS, video=CATS["video"] + models)
        for m in models[:4]:
            for ntype, inp in (("tvideo", None), ("vedit", {"video": "https://media.invalid/in.mp4"})):
                node = {"id": "v", "type": ntype, "fields": {"model": m["id"], "prompt": "a fox", "resolution": "1080p"}}
                what = "%s %s" % (m["id"], ntype)
                self.assertNotIn("resolution", sent_body(node, inp, cats), what)
                p = priced(node, cats)
                self.assertTrue(close(p["strict"]["usd"], 0.5), "%s: %r" % (what, p["strict"]["usd"]))
                self.assertEqual(p["strict"]["basis"], "catalog", what)
        listed = {"id": "v", "type": "tvideo", "fields": {"model": "test/res-{}", "prompt": "a fox", "resolution": "1080p"}}
        self.assertEqual(sent_body(listed, None, cats)["resolution"], "1080p")
        self.assertTrue(close(priced(listed, cats)["strict"]["usd"], 1.0), priced(listed, cats)["strict"]["usd"])
        # Beside a null duration entry, the length goes out under seconds, with its default.
        node = {"id": "v", "type": "tvideo", "fields": {"model": "test/seconds-beside-null", "prompt": "a fox"}}
        body = sent_body(node, None, cats)
        self.assertEqual(body.get("seconds"), "8", body)
        self.assertNotIn("duration", body)
        self.assertTrue(close(priced(node, cats)["strict"]["usd"], 0.8), priced(node, cats)["strict"]["usd"])

    def test_empty_llm_token_cap(self):
        checked = 0
        for m in CATS["chat"]:
            checked += self.assert_empty_agrees({"id": "c", "type": "llm", "fields": {"model": m["id"], "prompt": "hi"}},
                                                "maxTokens")
        self.assertEqual(checked, len(CATS["chat"]) * len(UNSET))
        # A cap below one token goes out as sent, but no provider bills it as a cap:
        # the node is unpriced in both modes (it was priced below its input at "-5").
        below = 0
        for m in CATS["chat"]:
            for v in ("0.5", "-5", -100000, "-0.9"):
                p = priced({"id": "c", "type": "llm", "fields": {"model": m["id"], "prompt": "hi", "maxTokens": v}})
                self.assertIsNone(p["loose"]["usd"], "%s %s" % (m["id"], label(v)))
                self.assertIsNone(p["strict"]["usd"], "%s %s" % (m["id"], label(v)))
                below += 1
        self.assertEqual(below, len(CATS["chat"]) * 4)

    def test_audio_switch_left_null_or_blank_is_the_catalog_default(self):
        # wan-26-flash bills audio by default (0.05/s × 5 s); an explicit False keeps the silent rate.
        def one(**opts):
            return priced({"id": "v", "type": "tvideo", "fields": {"model": "wan-26-flash", "prompt": "x",
                                                                   "modelOpts": opts}})["loose"]["usd"]
        on = one()
        self.assertTrue(close(on, 0.25), on)
        for v in (None, "", " "):
            self.assertEqual(one(generateAudio=v), on, label(v))
        # A key the catalog does not list as the switch (a reference voice URL, a note) is ignored by the provider.
        for opts in ({"reference_audios": "https://media.invalid/voice.mp3"}, {"audio_note": "quiet"}, {"audio": False}):
            self.assertEqual(one(**opts), on, json.dumps(opts))
        for off in (False, "false", 0, "0", "off", "no"):
            self.assertLess(one(generateAudio=off), on, label(off))
        self.assertEqual(one(generateAudio=True), on)
        # Any other value on the listed switch goes out as written, and the provider
        # may read it as on (a list or 2 is truthy): priced with audio, as a guess.
        for odd in ([False], [True], [], {}, 2, "maybe", "OFF"):
            p = priced({"id": "v", "type": "tvideo", "fields": {"model": "wan-26-flash", "prompt": "x",
                                                                "modelOpts": {"generateAudio": odd}}})
            self.assertEqual(p["loose"]["usd"], on, label(odd))
            self.assertEqual(p["loose"]["basis"], "guess", label(odd))
            self.assertTrue(any("audio switch generateAudio" in g for g in p["loose"]["guesses"]),
                            "%s: %s" % (label(odd), "; ".join(p["loose"]["guesses"])))
            self.assertIsNone(p["strict"]["usd"], label(odd))

    def test_keys_are_matched_as_javascript_matches_them(self):
        # JavaScript ignores case for ASCII letters only. Python also folded the
        # long s ("ſ") into "s" and the dotless i ("ı") into "i", so "ſound" read
        # as the audio switch, "dıſable_audio" as a key that turns audio off, and
        # "ſong_count" as a song count the runner dropped. Values from the
        # JavaScript library at the same catalog.
        rates = {"text_to_video_with_audio_per_second": 0.4, "text_to_video_without_audio_per_second": 0.1}
        cats = {"video": [{"id": "test/audio-off", "pricing": rates, "supported_parameters": {"parameters": {
                    "generate_audio": {"type": "switch", "default": False},
                    "duration": {"type": "integer", "min": 1, "max": 10, "default": 5}}}}],
                "image": [{"id": "test/search-priced", "pricing": {"per_image": {"1024x1024": 0.04}, "web_search_price": 0.01}}],
                "audio": [{"id": "test/per-song", "supported_parameters": {"min_duration": 5, "max_duration": 300},
                           "pricing": {"per_second": 0.01, "multiplier_parameter": "ſong_count",
                                       "multiplier_default": 1, "multiplier_max": 4}}]}
        for opts, usd in (({}, 0.5), ({"dıſable_audio": True}, 2.0), ({"disable_audio": True}, 0.5),
                          ({"wıthout_audio": True}, 2.0), ({"without_audio": True}, 0.5),
                          ({"ſound": True}, 0.5), ({"sound": True}, 2.0), ({"SOUND": True}, 2.0)):
            p = priced({"id": "v", "type": "tvideo", "fields": {"model": "test/audio-off", "prompt": "x", "modelOpts": opts}}, cats)
            self.assertTrue(close(p["loose"]["usd"], usd), "%s: %r" % (json.dumps(opts), p["loose"]["usd"]))
            self.assertEqual(p["loose"]["basis"], "catalog", json.dumps(opts))
            # Strict mode prices no step that sends modelOpts.
            self.assertEqual(p["strict"]["usd"] is None, bool(opts), json.dumps(opts))
        # A web search price applies only when modelOpts mentions search.
        for opts, guessed in (({}, False), ({"web_search": True}, True), ({"SEARCH": True}, True),
                              ({"web_ſearch": True}, False), ({"ſearch": True}, False)):
            p = priced({"id": "i", "type": "image", "fields": {"model": "test/search-priced", "prompt": "x",
                                                               "modelOpts": opts}}, cats)
            self.assertTrue(close(p["loose"]["usd"], 0.04), json.dumps(opts))
            self.assertEqual(p["loose"]["basis"] == "guess", guessed, json.dumps(opts))
        # The runner drops the song-count keys it knows and sends the rest; a key
        # spelt with "ſ", or with a final newline, is not one of them.
        for ntype, inp in (("music", None), ("remix", {"audio": WAV_DATA_URL})):
            node = {"id": "a", "type": ntype, "fields": {
                "model": "test/per-song", "prompt": "x", "duration": "60",
                "extraJson": json.dumps({"ſong_count": 3, "song_count": 2, "n\n": 2, "N": 2})}}
            body = sent_body(node, inp, cats)
            self.assertEqual((body.get("ſong_count"), body.get("n\n")), (3, 2), ntype)
            self.assertNotIn("song_count", body, ntype)
            self.assertNotIn("N", body, ntype)
            p = priced(node, cats)
            self.assertTrue(close(p["loose"]["usd"], 0.60 * 3), "%s: %r" % (ntype, p["loose"]["usd"]))
            counted = priced(with_field(node, "extraJson", json.dumps({"song_count": 3})), cats)
            self.assertTrue(close(counted["loose"]["usd"], 0.60), "%s: %r" % (ntype, counted["loose"]["usd"]))
            # Strict mode prices no step that sends extraJson.
            self.assertIsNone(p["strict"]["usd"], ntype)
            self.assertIsNone(counted["strict"]["usd"], ntype)


if __name__ == "__main__":
    unittest.main()
