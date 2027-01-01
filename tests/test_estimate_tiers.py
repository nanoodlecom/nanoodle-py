"""The estimate prices the tier, duration, size and count the run actually
sends, marks every figure it had to guess, and can refuse guesses (strict).

Twin of nanoodle-js tests/estimate-tiers.test.mjs. The catalog fixture is a
public catalog snapshot, not a payment receipt; nothing here touches the
network or pays for anything.
"""

import copy
import json
import unittest

from tests import fixture
from nanoodle import estimate_graph_cost
from nanoodle.estimate import avatar_audio_est_seconds

with open(fixture("audit-1214-catalog.json"), encoding="utf-8") as _fh:
    CATALOG = json.load(_fh)


def without_default(model):
    """The catalog with this row alone, without a default length: one in modelOpts goes out as written then."""
    row = copy.deepcopy(next(m for m in CATALOG["video"] if m["id"] == model))
    del row["supported_parameters"]["parameters"]["duration"]["default"]
    row["pricing"].pop("default_duration", None)
    return {"video": [row]}


def wire(port, src=None):
    return {"from": {"node": src or "src_" + port, "port": "image"}, "to": {"node": "n", "port": port}}


def sources(links):
    return [{"id": l["from"]["node"], "type": "iupload", "fields": {}} for l in links]


class _Result(object):
    pass


# Estimate has __slots__; tests hang the node's item on a plain copy.
def _wrap(est):
    out = _Result()
    for k in ("usd", "exact", "priced", "unpriced", "guessed", "items"):
        setattr(out, k, getattr(est, k))
    return out


def one(ntype, model, fields=None, links=(), extra_nodes=(), cats=None, strict=False):
    """Estimate a graph whose node "n" is the one under test; ``item`` is its line."""
    node_fields = {"model": model}
    node_fields.update(fields or {})
    graph = {"nodes": [{"id": "n", "type": ntype, "fields": node_fields}] + list(extra_nodes),
             "links": list(links)}
    r = _wrap(estimate_graph_cost(graph, CATALOG if cats is None else cats, strict=strict))
    r.item = next((i for i in r.items if i["node_id"] == "n"), None)
    return r


class TiersTest(unittest.TestCase):
    def moss_without_sizes(self):
        row = next(m for m in CATALOG["image"] if m["id"] == "moss-image")
        return {"image": [{"id": row["id"], "pricing": row["pricing"]}]}

    def near(self, actual, expected, msg=None):
        self.assertIsNotNone(actual, msg)
        self.assertLess(abs(actual - expected), 1e-9, "%s %r != %r" % (msg or "", actual, expected))

    def test_bare_video_priced_at_default_tier(self):
        # A bare video node is priced at the provider's default tier, not the cheapest number.
        for model, usd in (
            ("google/gemini-omni-flash/v1.1", 1.04),     # 0.13/s × 8 s at 720p
            ("skywork-ai/skyreels-v4", 1.75),            # standard 1080p 0.35/s × 5 s
            ("heygen/heygen-video-1", 0.18),
            ("pruna-ai/p-video-2/text-to-video", 0.125),
            ("blackforestlabs/flux-3.1-video", 0.60),
            ("kling-4.0", 1.2925),
            ("wan-26-flash", 0.25),                      # audio on by default: 0.05/s × 5 s
            ("bytedance-seedance-2-0-mini", 0.60),
        ):
            r = one("tvideo", model, {"prompt": "a fox"})
            self.near(r.usd, usd, model)
            self.assertEqual(r.item["basis"], "catalog", model)
            self.assertEqual(r.guessed, 0, model)

    def test_requested_resolution_and_duration_are_priced(self):
        self.near(one("tvideo", "google/gemini-omni-flash/v1.1", {"resolution": "4k", "duration": "10"}).usd, 3.90)
        self.near(one("tvideo", "skywork-ai/skyreels-v4", {"resolution": "1080p", "duration": "15"}).usd, 5.25)
        # Image-to-video uses its own rate when the catalog lists one.
        i2v = one("ivideo", "google/gemini-omni-flash/v1.1", {})
        self.assertEqual(i2v.item["basis"], "catalog")
        self.assertGreaterEqual(i2v.usd, 1.04)

    def test_unlisted_tier_is_the_dearest_entry_and_a_guess(self):
        cats = {"video": [{"id": "toy", "pricing": {"per_second_by_resolution": {"480p": 0.01, "720p": 0.05, "1080p": 0.2}},
                           "supported_parameters": {"parameters": {"resolution": {"default": "720p"},
                                                                   "duration": {"default": "5"}}}}]}
        r = one("tvideo", "toy", {"resolution": "8k", "duration": "5"}, cats=cats)
        self.near(r.usd, 1.0)   # 0.2 × 5, never the first (cheapest) entry
        self.assertEqual(r.item["basis"], "guess")
        self.assertIs(r.exact, False)
        self.assertRegex(" ".join(r.item["guesses"]), "8k")
        listed = one("tvideo", "toy", {"resolution": "720p", "duration": "5"}, cats=cats)
        self.near(listed.usd, 0.25)
        self.assertEqual(listed.item["basis"], "catalog")

    def test_unrecognised_shape_is_a_guess_and_strict_refuses_it(self):
        loose = one("tvideo", "minimax/h3-highspeed", {"prompt": "x"})
        self.assertEqual(loose.item["basis"], "guess")
        self.assertIs(loose.exact, False)
        self.assertEqual(loose.priced, 1)
        self.assertEqual(loose.guessed, 1)
        strict = one("tvideo", "minimax/h3-highspeed", {"prompt": "x"}, strict=True)
        self.assertEqual(strict.usd, 0)
        self.assertEqual(strict.priced, 0)
        self.assertEqual(strict.unpriced, 1)
        self.assertEqual(strict.guessed, 1)
        self.assertIsNone(strict.item["usd"])
        self.assertEqual(strict.item["basis"], "guess")
        # The generic scan never takes the smallest number, and nested resolution maps are not flat prices.
        cats = {"video": [{"id": "odd", "pricing": {"weird_rates": {"720p": {"per_second": 0.02},
                                                                    "1080p": {"per_second": 0.3}},
                                                    "supported_durations": [5, 10]}}]}
        odd = one("tvideo", "odd", {"resolution": "720p", "duration": "10"}, cats=cats)
        self.near(odd.usd, 0.2)   # the requested 720p entry × 10 s; never 0.02 flat, never the duration list
        self.assertEqual(odd.item["basis"], "guess")

    def test_catalog_minimums_hold_on_every_shape(self):
        for pricing in ({"per_second_by_resolution": {"720p": 0.01}, "minimum": 0.5},
                        {"per_second": 0.01, "minimum_price": 0.5},
                        {"per_video": 0.1, "minimum_price_by_resolution": {"720p": 0.5}}):
            cats = {"video": [{"id": "floor", "pricing": pricing,
                               "supported_parameters": {"parameters": {"resolution": {"default": "720p"}}}}]}
            self.near(one("tvideo", "floor", {"duration": "5"}, cats=cats).usd, 0.5, json.dumps(pricing))

    def test_duration_under_the_minimum_is_priced_at_the_default_the_run_sends(self):
        self.near(one("tvideo", "sand-ai/magi-2", {"duration": "1"}).usd, 0.40)                       # 5 s × 0.08
        self.near(one("tvideo", "pruna-ai/p-video-2-pro/text-to-video", {"duration": "1"}).usd, 0.175)  # 5 s × 0.035
        self.near(one("tvideo", "copycat/interview", {"duration": "1"}).usd, 2.20)                    # $0.70 + 15 s × $0.10

    def test_model_opts_length_under_the_minimum_is_priced_at_the_minimum(self):
        # A length in modelOpts goes out as written when the step has none and the catalog no default.
        for model, usd in (("sand-ai/magi-2", 0.32), ("copycat/interview", 1.50)):    # 4 s × 0.08; $0.70 + 8 s × $0.10
            self.near(one("tvideo", model, {"modelOpts": {"duration": "1"}}, cats=without_default(model)).usd, usd, model)

    def test_image_without_size_is_priced_at_1024(self):
        r = one("image", "flux-realism", {"prompt": "x", "variations": 4})
        self.near(r.usd, 0.3604)
        self.assertEqual(r.item["basis"], "catalog")
        self.near(one("image", "ernie-image", {"prompt": "x"}).usd, 0.010486)
        # A catalog that does not list that size cannot price it: dearest entry, a guess.
        cats = {"image": [{"id": "tiers", "pricing": {"per_image": {"1k": 0.02, "2k": 0.06}}}]}
        blank = one("image", "tiers", {"prompt": "x"}, cats=cats)
        self.near(blank.usd, 0.06)
        self.assertEqual(blank.item["basis"], "guess")
        sized = one("image", "tiers", {"prompt": "x", "size": "1k"}, cats=cats)
        self.near(sized.usd, 0.02)
        self.assertEqual(sized.item["basis"], "catalog")
        self.assertIs(sized.exact, True)

    def test_usage_billed_models_are_never_exact(self):
        r = one("image", "gpt-image-2.6-flare", {"prompt": "x", "size": "1k"})
        self.assertEqual(r.item["basis"], "catalog")
        self.assertIs(r.item["exact"], False)
        self.assertIs(r.exact, False)

    def test_edit_reference_surcharges_are_priced(self):
        l1 = [wire("image")]
        self.near(one("edit", "flux-2-flex", {"prompt": "x"}, links=l1, extra_nodes=sources(l1)).usd, 0.12)
        l9 = [wire(p) for p in ("image", "image2", "image3", "image4", "image5", "image6", "image7", "image8", "image9")]
        self.near(one("edit", "minimax-h3/image-edit", {"prompt": "x", "size": "1k"},
                      links=l9, extra_nodes=sources(l9)).usd, 0.07)    # 0.03 + 8 × 0.005
        l4 = l9[:4]
        self.near(one("edit", "minimax-h3-image", {"prompt": "x"}, links=l4, extra_nodes=sources(l4)).usd, 0.064)
        # Sources past max_input_images are not sent, so they cost nothing.
        cats = {"image": [{"id": "cap", "pricing": {"per_image": {"1024x1024": 0.01}, "extra_reference_image_per_output": 1,
                                                    "included_reference_images": 1},
                           "supported_parameters": {"max_input_images": 2}}]}
        self.near(one("edit", "cap", {"prompt": "x"}, links=l9, extra_nodes=sources(l9), cats=cats).usd, 1.01)
        # A usage-billed edit cannot price what its references add.
        self.assertEqual(one("edit", "gpt-image-2.6-flare", {"prompt": "x", "size": "1k"},
                             links=l1, extra_nodes=sources(l1)).item["basis"], "guess")

    def test_an_edit_asks_for_its_variations_as_an_image_does(self):
        l1 = [wire("image")]
        self.near(one("edit", "flux-2-flex", {"prompt": "x", "variations": 3}, links=l1, extra_nodes=sources(l1)).usd, 0.36)
        self.near(one("image", "flux-realism", {"prompt": "x", "variations": 2}).usd, 0.1802)

    def test_fees_samples_long_context_and_3d_input_variants(self):
        self.near(one("tvideo", "copycat/interview", {"duration": "8"}).usd, 1.50)          # $0.70 fixed + 8 × $0.10
        self.near(one("music", "mirelo-ai/sfx2.0", {"prompt": "rain"}).usd, 0.99)          # 0.0165 × 30 s × 2 samples
        self.near(one("music", "mirelo-ai/sfx2.0", {"prompt": "rain", "extraJson": '{"num_samples":1}'}).usd, 0.495)
        many = one("music", "mirelo-ai/sfx2.0", {"prompt": "rain", "extraJson": '{"num_samples":9}'})
        self.near(many.usd, 1.98)   # at most 4 samples
        self.assertEqual(many.item["basis"], "guess")
        # out of range: the most it can bill
        self.near(one("music", "mirelo-ai/sfx2.0", {"prompt": "rain", "extraJson": '{"num_samples":-4}'}).usd, 1.98)
        # 45 200 prompt tokens is past the 32k threshold: the whole request moves to the dearer rates.
        long = one("llm", "bytedance/doubao-seed-character", {"prompt": "a" * 180000, "maxTokens": 4000})
        self.near(long.usd, (0.22 * 45200 + 1.1 * 4000) / 1e6)
        self.near(one("llm", "bytedance/doubao-seed-character", {"prompt": "hi", "maxTokens": 4000}).usd,
                  (0.15 * 201 + 0.37 * 4000) / 1e6)
        self.near(one("llm", "fastgpt", {"prompt": "hi"}).usd, 0.015)
        # muriel_request is not modelled
        self.assertEqual(one("llm", "universal-summarizer", {"prompt": "hi"}).item["basis"], "guess")
        # Tripo P1 bills image input at its own variant.
        img = [wire("image")]
        self.near(one("model3d", "tripo3d/p1", {}, links=img, extra_nodes=sources(img)).usd, 0.60)
        self.near(one("model3d", "tripo3d/p1", {"image": "https://example.test/a.png"}).usd, 0.60)
        self.near(one("model3d", "tripo3d/p1", {"prompt": "a chair"}).usd, 0.48)
        # per_started_input_megapixel
        self.assertEqual(one("model3d", "microsoft/moge-2", {}).item["basis"], "guess")
        # The audio switch's multiplier applies when sound is on.
        self.near(one("tvideo", "kling-v30-std", {"modelOpts": {"sound": True}}).usd, 0.42 * 1.5)
        self.near(one("tvideo", "kling-v30-std", {}).usd, 0.42)
        # Veo 3.1 text-to-video bills its own rate, not the image-to-video one.
        self.near(one("tvideo", "veo3-1-video", {"resolution": "1080p"}).usd, 0.65 * 8)

    def test_summarizer_caps_billable_prompt_tokens(self):
        for tokens, price in ((9999, 0.29997), (10000, 0.30), (10001, 0.30), (20000, 0.30)):
            fields = {"prompt": "a" * (4 * (tokens - 200))}
            quote = one("llm", "universal-summarizer", fields)
            self.near(quote.usd, price, tokens)
            self.assertEqual(quote.item["basis"], "guess")  # muriel_request remains unpriced
        self.assertIsNone(one("llm", "universal-summarizer", fields, strict=True).item["usd"])

    def test_chat_uses_the_full_context_for_both_rates_before_capping_input(self):
        pricing = {"prompt": 10, "completion": 20, "request": 0.05, "max_billable_prompt_tokens": 100,
                   "firstContextThresholdTokens": 500, "inputPer1kTokensAboveFirstThreshold": 0.02,
                   "outputPer1kTokensAboveFirstThreshold": 0.03, "highContextThresholdTokens": 1000,
                   "inputPer1kTokensAbove200k": 0.04, "outputPer1kTokensAbove200k": 0.05}
        cats = {"chat": [{"id": "tiered", "pricing": pricing}]}
        for tokens, pin, pout in ((500, 10, 20), (501, 20, 30), (1000, 20, 30), (1001, 40, 50)):
            fields = {"prompt": "a" * (4 * (tokens - 200)), "maxTokens": 600}
            quote = one("llm", "tiered", fields, cats=cats)
            self.near(quote.usd, 0.05 + (pin * 100 + pout * 600) / 1e6, tokens)
            self.assertEqual(quote.item["basis"], "catalog")

    def test_only_nonnegative_whole_token_limits_cap_chat_input(self):
        def price(limit):
            pricing = {"promptUsd1M": 10, "completionUsd1M": 20, "max_billable_prompt_tokens": limit}
            cats = {"chat": [{"id": "m", "pricing": pricing}]}
            return one("llm", "m", {"prompt": "a" * 3200, "maxTokens": 500}, cats=cats).usd

        for limit in (0, "0"):
            self.near(price(limit), 0.01, limit)
        for limit in (100.0, " 00100 "):
            self.near(price(limit), 0.011, limit)
        for limit in (None, "", " ", -1, 1.5, float("nan"), float("inf"), False, True, [], [1], {},
                      "0x10", "1e2", "1.0", "１", "invalid"):
            self.near(price(limit), 0.02, limit)

    def test_negative_figure_never_lowers_the_total(self):
        r = estimate_graph_cost({"nodes": [
            {"id": "a", "type": "image", "fields": {"model": "flux-realism", "prompt": "x"}},
            {"id": "b", "type": "llm", "fields": {"model": "bytedance/doubao-seed-character", "prompt": "hi",
                                                  "maxTokens": "-5000"}},
        ], "links": []}, CATALOG)
        self.near(r.usd, 0.0901)
        self.assertEqual(r.unpriced, 1)
        self.assertIsNone(r.items[1]["usd"])

    def test_one_item_per_billable_node(self):
        graph = {"nodes": [
            {"id": "t", "type": "text", "fields": {"text": "hi"}},
            {"id": "a", "type": "image", "fields": {"model": "flux-realism", "prompt": "x"}},
            {"id": "b", "type": "tvideo", "fields": {"model": "minimax/h3-highspeed", "prompt": "x"}},
            {"id": "c", "type": "tvideo", "fields": {"model": "not-in-catalog", "prompt": "x"}},
        ], "links": []}
        r = estimate_graph_cost(graph, CATALOG)
        self.assertEqual(sorted(type(r).__slots__), ["exact", "guessed", "items", "priced", "unpriced", "usd"])
        self.assertEqual([[i["node_id"], i["basis"]] for i in r.items], [["a", "catalog"], ["b", "guess"], ["c", None]])
        self.assertEqual(r.priced, 2)
        self.assertEqual(r.unpriced, 1)
        self.assertEqual(r.guessed, 1)
        self.assertIsNone(r.items[2]["usd"])
        self.near(r.usd, r.items[0]["usd"] + r.items[1]["usd"])
        strict = estimate_graph_cost(graph, CATALOG, strict=True)
        self.near(strict.usd, r.items[0]["usd"])
        self.assertEqual(strict.priced, 1)
        self.assertEqual(strict.unpriced, 2)

    # ---- What a first pass still priced as "catalog" when the catalog did not
    # say how long the run is, and guesses raised for fields that do not apply
    # to the request (strict mode refused honest callers).

    def test_unstated_clip_length_is_a_guess_at_the_longest_listed(self):
        # Kling motion control lists 3-30 s and follows the motion video; the run sends no duration.
        motion = one("tvideo", "kling-v30-std-motion-control", {"prompt": "x"})
        self.near(motion.usd, 0.126 * 30)
        self.assertEqual(motion.item["basis"], "guess")
        self.assertRegex(" ".join(motion.item["guesses"]), "how long")
        # One listed length is a stated length.
        hailuo = one("tvideo", "minimax-hailuo-23-pro", {"prompt": "x"})
        self.near(hailuo.usd, 0.098 * 5)
        self.assertEqual(hailuo.item["basis"], "catalog")
        # A duration the request sends is not assumed, even when the catalog lists others.
        sent = one("tvideo", "kling-v30-std-motion-control", {"prompt": "x", "duration": "4"})
        self.near(sent.usd, 0.126 * 4)
        self.assertEqual(sent.item["basis"], "catalog")
        # With no node duration and no parameter default, a modelOpts duration goes out on the wire.
        via_opts = one("tvideo", "kling-v30-std-motion-control", {"prompt": "x", "modelOpts": {"duration": 6}})
        self.near(via_opts.usd, 0.126 * 6)
        self.assertEqual(via_opts.item["basis"], "catalog")
        # A per-clip table with no default: the dearest clip, not the first key.
        cats = {"video": [{"id": "clips", "pricing": {"per_duration": {"5": 0.5, "10": 1.0}}},
                          {"id": "flat", "pricing": {"per_video": 0.3}},
                          {"id": "persec", "pricing": {"per_second": 0.1}}]}
        clips = one("tvideo", "clips", {"prompt": "x"}, cats=cats)
        self.near(clips.usd, 1.0)
        self.assertEqual(clips.item["basis"], "guess")
        # A flat price does not depend on the length, so nothing is assumed.
        self.assertEqual(one("tvideo", "flat", {"prompt": "x"}, cats=cats).item["basis"], "catalog")
        persec = one("tvideo", "persec", {"prompt": "x"}, cats=cats)
        self.near(persec.usd, 0.5)
        self.assertEqual(persec.item["basis"], "guess")
        self.assertEqual(one("tvideo", "persec", {"prompt": "x"}, cats=cats, strict=True).unpriced, 1)

    def test_price_that_follows_an_input_length_is_a_guess(self):
        for model in ("latentsync", "mirelo-ai/sfx1.6/video-to-video", "bytedance/dreamactor-v2"):
            r = one("tvideo", model, {"prompt": "x", "duration": "5"})
            self.assertEqual(r.item["basis"], "guess", model)
            self.assertRegex(" ".join(r.item["guesses"]), "length of an input", model)
            self.assertEqual(one("tvideo", model, {"prompt": "x", "duration": "5"}, strict=True).unpriced, 1, model)
        # Bare: the input could be as long as the catalog bills (Dreamactor: up to 30 s).
        self.near(one("tvideo", "bytedance/dreamactor-v2", {"prompt": "x"}).usd, 0.05 * 30)

    def test_start_and_end_frame_priced_at_transition_rates(self):
        img = {"id": "s", "type": "iupload", "fields": {}}
        frames = [{"from": {"node": "s", "port": "image"}, "to": {"node": "n", "port": "image"}},
                  {"from": {"node": "s", "port": "image"}, "to": {"node": "n", "port": "endframe"}}]
        transition = one("ivideo", "pixverse-c1", {"prompt": "x"}, links=frames, extra_nodes=[img])
        self.near(transition.usd, 0.1 * 2 * 5)   # base × 720p multiplier × 5 s
        self.assertEqual(transition.item["basis"], "catalog")
        self.near(one("ivideo", "pixverse-c1", {"prompt": "x", "resolution": "1080p", "duration": "10"},
                      links=frames, extra_nodes=[img]).usd, 0.1 * 4 * 10)
        sound = one("ivideo", "pixverse-c1", {"prompt": "x", "modelOpts": {"generateAudio": True}},
                    links=frames, extra_nodes=[img])
        self.near(sound.usd, 0.1 * 2 * 5 + 0.1)   # plus the flat audio fee
        self.assertEqual(sound.item["basis"], "catalog")
        # A start frame alone is an ordinary image-to-video request.
        start = one("ivideo", "pixverse-c1", {"prompt": "x"}, links=frames[:1], extra_nodes=[img])
        self.near(start.usd, 0.05 * 5)
        self.assertEqual(start.item["basis"], "catalog")

    def test_song_count_left_to_the_provider_is_a_guess_at_the_most(self):
        # Mureka bills per number_of_songs (up to max_generations: 3) and names no default. The
        # runner drops the count from a Music request, so the provider's own default applies.
        song = one("music", "mureka-ai/mureka-v8/generate-song", {"prompt": "x"})
        self.near(song.usd, 0.07 * 3)
        self.assertEqual(song.item["basis"], "guess")
        self.assertRegex(" ".join(song.item["guesses"]), "number_of_songs but names no default")
        self.assertEqual(one("music", "mureka-ai/mureka-v8/generate-song", {"prompt": "x"}, strict=True).unpriced, 1)
        # A count in extraJson does not reach the provider either, so it does not price one song.
        asked = one("music", "mureka-ai/mureka-v8/generate-song", {"prompt": "x", "extraJson": '{"number_of_songs":1}'})
        self.near(asked.usd, 0.07 * 3)
        self.assertEqual(asked.item["basis"], "guess")
        # A Speech step keeps the key: the count it sends is priced.
        speech = one("tts", "mureka-ai/mureka-v8/generate-song", {"prompt": "x", "extraJson": '{"number_of_songs":2}'})
        self.near(speech.usd, 0.07 * 2)
        self.assertEqual(speech.item["basis"], "catalog")

    def test_a_count_sent_as_true_or_false_is_one_or_zero(self):
        # The request carries the JSON true or false as written. The estimate
        # reads them as 1 and 0, as the JavaScript estimate does: false asks for
        # no samples, which is outside the catalog's range, so it is a guess at
        # the most the provider can bill, and strict mode refuses it.
        none = one("music", "mirelo-ai/sfx2.0", {"prompt": "rain", "extraJson": '{"num_samples":false}'})
        self.near(none.usd, 0.0165 * 30 * 4)
        self.assertEqual(none.item["basis"], "guess")
        self.assertIn("num_samples 0 is outside the catalog's range", none.item["guesses"])
        strict = one("music", "mirelo-ai/sfx2.0", {"prompt": "rain", "extraJson": '{"num_samples":false}'},
                     strict=True)
        self.assertEqual((strict.usd, strict.unpriced), (0, 1))
        once = one("music", "mirelo-ai/sfx2.0", {"prompt": "rain", "extraJson": '{"num_samples":true}'})
        self.near(once.usd, 0.0165 * 30)      # one sample, not the default two
        self.assertEqual(once.item["basis"], "catalog")
        # A video step reads the count from its modelOpts the same way.
        clip = one("tvideo", "mirelo-ai/sfx1.6/video-to-video", {"prompt": "x", "modelOpts": {"num_samples": False}})
        self.near(clip.usd, 0.01 * 60 * 4)
        self.assertIn("num_samples 0 is outside the catalog's range", clip.item["guesses"])
        # And a Speech step's song count.
        songs = one("tts", "mureka-ai/mureka-v8/generate-song", {"prompt": "x", "extraJson": '{"number_of_songs":true}'})
        self.near(songs.usd, 0.07)
        self.assertEqual(songs.item["basis"], "catalog")
        no_song = one("tts", "mureka-ai/mureka-v8/generate-song", {"prompt": "x", "extraJson": '{"number_of_songs":false}'})
        self.near(no_song.usd, 0.07 * 3)
        self.assertIn("number_of_songs 0 is outside the catalog's range", no_song.item["guesses"])
        self.assertEqual(one("tts", "mureka-ai/mureka-v8/generate-song",
                             {"prompt": "x", "extraJson": '{"number_of_songs":false}'}, strict=True).unpriced, 1)

    def test_tables_a_request_does_not_use_are_not_guesses(self):
        img = {"id": "s", "type": "iupload", "fields": {}}
        start = {"from": {"node": "s", "port": "image"}, "to": {"node": "n", "port": "image"}}
        end = {"from": {"node": "s", "port": "image"}, "to": {"node": "n", "port": "endframe"}}
        # MiniMax H3 Hyper: an end frame bills the first/last-frame table, not the image-to-video one.
        hyper = one("ivideo", "minimax/h3-hyper", {"prompt": "x"}, links=[start, end], extra_nodes=[img])
        self.near(hyper.usd, 0.18)
        self.assertEqual(hyper.item["basis"], "catalog")
        # Wan 3.0 Prime keys its task tables with hyphens; each request uses its own.
        for ntype, links in (("tvideo", []), ("ivideo", [start])):
            wan = one(ntype, "alibaba/wan-3.0-prime", {"prompt": "x"}, links=links, extra_nodes=[img] if links else [])
            self.near(wan.usd, 0.15 * 5, ntype)
            self.assertEqual(wan.item["basis"], "catalog", ntype)
        # Image variants (FLUX 3.1 fast, Recraft pro, MAI flash) apply only when modelOpts selects them.
        flux = one("image", "blackforestlabs/flux-3.1/image", {"prompt": "x", "size": "1k"})
        self.near(flux.usd, 0.03)
        self.assertEqual(flux.item["basis"], "catalog")
        fast = one("image", "blackforestlabs/flux-3.1/image", {"prompt": "x", "size": "1k",
                                                               "modelOpts": {"flux31_speed": "fast"}})
        self.near(fast.usd, 0.015)
        self.assertEqual(fast.item["basis"], "catalog")
        vector = one("image", "recraft-ai/recraft-vectorize/image-to-vector", {"prompt": "x"})
        self.near(vector.usd, 0.015)
        self.assertEqual(vector.item["basis"], "catalog")
        self.near(one("image", "recraft-ai/recraft-vectorize/image-to-vector",
                      {"prompt": "x", "modelOpts": {"vectorize_tier": "pro"}}).usd, 0.04)
        self.assertEqual(one("image", "microsoft/mai-image-2.7", {"prompt": "x", "size": "1K"}).item["basis"], "catalog")
        # The flash variant bills tokens, which this estimate does not model.
        self.assertEqual(one("image", "microsoft/mai-image-2.7", {"prompt": "x", "size": "1K",
                                                                  "modelOpts": {"mai_speed": "flash"}}).item["basis"],
                         "guess")
        # MOSS lists common sizes and a per-megapixel rate for the rest.
        moss = one("image", "moss-image", {"prompt": "x"})
        self.near(moss.usd, 0.052429)
        self.assertEqual(moss.item["basis"], "catalog")
        # The run sends the first listed size for one that the row does not list, and any size when it lists none.
        self.near(one("image", "moss-image", {"prompt": "x", "size": "800x600"}).usd, 0.052429)
        odd = one("image", "moss-image", {"prompt": "x", "size": "800x600"}, cats=self.moss_without_sizes())
        self.near(odd.usd, 0.05 * 0.48)
        self.assertEqual(odd.item["basis"], "catalog")
        # Hyper3D restates per_run as per_generation or per_request.
        for model in ("hyper3d/lowpoly", "hyper3d/rigging"):
            r = one("model3d", model, {"prompt": "x"})
            self.near(r.usd, 0.2, model)
            self.assertEqual(r.item["basis"], "catalog", model)
        cats = {"model3d": [{"id": "two", "pricing": {"per_run": 0.2, "per_generation": 0.3}}]}
        two = one("model3d", "two", {"prompt": "x"}, cats=cats)
        self.near(two.usd, 0.3)
        self.assertEqual(two.item["basis"], "guess")

    # Wan 2.7 lists no reference_images parameter and no reference price, but
    # its mode select offers reference-to-video, so the runner sends a wired
    # reference image. Its catalog bills that mode "5 reference seconds plus
    # generated output seconds" in a text table: 2 s at 720p was quoted $0.20
    # and billed $0.70.
    def test_reference_image_priced_with_its_reference_seconds(self):
        ref = {"links": [wire("ref1")], "extra_nodes": sources([wire("ref1")])}
        for res, usd in (("720p", 0.7), ("1080p", 1.05)):
            fields = {"prompt": "the cat surfs", "duration": "2", "resolution": res}
            r = one("tvideo", "wan-2.7-video", fields, **ref)
            self.near(r.usd, usd, res)                          # (2 + 5) s × the resolution's rate
            self.assertEqual(r.item["basis"], "catalog", res)
            self.near(one("tvideo", "wan-2.7-video", fields, strict=True, **ref).usd, usd, "strict " + res)
        # Without a reference the request bills its output seconds only.
        plain = one("tvideo", "wan-2.7-video", {"prompt": "x", "duration": "2", "resolution": "720p"})
        self.near(plain.usd, 0.2)
        self.assertEqual(plain.item["basis"], "catalog")
        # HappyHorse bills an image-only reference request its output seconds.
        hh = one("tvideo", "happyhorse-1.0", {"prompt": "x"}, **ref)
        self.near(hh.usd, 0.14 * 5)
        self.assertEqual(hh.item["basis"], "catalog")

        # A dearer reference rate counts whenever the runner sends references,
        # including for a model that says so only through its mode select.
        def toy(pricing):
            return {"video": [{"id": "toy", "pricing": pricing, "supported_parameters": {"parameters": {
                "mode": {"type": "select", "options": [{"value": "auto"}, {"value": "reference-to-video"}],
                         "default": "auto"},
                "duration": {"type": "select", "options": [{"value": "5"}], "default": "5"}}}}]}
        by_mode = toy({"per_second_by_mode": {"text_to_video": 0.1, "reference_to_video_image": 0.3}})
        self.near(one("tvideo", "toy", {"prompt": "x"}, cats=by_mode, **ref).usd, 1.5)
        self.near(one("tvideo", "toy", {"prompt": "x"}, cats=by_mode).usd, 0.5)
        # Billing text the estimator cannot read is a guess; strict mode leaves it unpriced.
        odd = toy({"per_second": 0.1, "mode_billing": {
            "text_to_video": "generated output seconds",
            "reference_to_video_image_only": "reference length times two plus generated output seconds"}})
        g = one("tvideo", "toy", {"prompt": "x"}, cats=odd, **ref)
        self.assertEqual(g.item["basis"], "guess")
        self.assertRegex(" ".join(g.item["guesses"]), "reference length times two")
        self.assertEqual(one("tvideo", "toy", {"prompt": "x"}, cats=odd, strict=True, **ref).unpriced, 1)
        self.assertEqual(one("tvideo", "toy", {"prompt": "x"}, cats=odd).item["basis"], "catalog")
        # A mode the table does not mention is not known to bill output seconds only.
        missing = toy({"per_second": 0.1, "mode_billing": {"text_to_video": "generated output seconds"}})
        self.assertEqual(one("tvideo", "toy", {"prompt": "x"}, cats=missing, **ref).item["basis"], "guess")

    # A catalog entry whose only figure is a minimum charge ("Output duration and
    # resolution determine pricing") cannot bound the run. Without strict mode it
    # is priced at that minimum, which is a floor, so the guess must say so;
    # strict mode leaves it unpriced. The JS twin uses grok-imagine-video-1.5-lite,
    # which this SDK prices from its 402-quote rates (VIDEO_QUOTE_PER_SECOND), so
    # the same catalog row is used here under another id.
    def test_minimum_only_catalog_is_a_guess_that_says_it_can_cost_more(self):
        row = next(r for r in CATALOG["video"] if r.get("id") == "grok-imagine-video-1.5-lite")
        floor = {"video": [dict(row, id="toy/minimum-only")]}
        fields = {"prompt": "x", "duration": "15", "resolution": "1080p"}
        r = one("tvideo", "toy/minimum-only", fields, cats=floor)
        self.near(r.usd, 0.02)
        self.assertEqual(r.item["basis"], "guess")
        self.assertIs(r.exact, False)
        self.assertRegex(" ".join(r.item["guesses"]), "only a minimum charge")
        strict = one("tvideo", "toy/minimum-only", fields, cats=floor, strict=True)
        self.assertEqual(strict.usd, 0)
        self.assertEqual(strict.unpriced, 1)
        # A shape with a rate as well as a minimum is not reported as a floor.
        cats = {"video": [{"id": "odd", "pricing": {"minimum": 0.1, "weird_rates": {"per_second": 0.05}}}]}
        with_rate = one("tvideo", "odd", {"duration": "10"}, cats=cats)
        self.near(with_rate.usd, 0.5)
        self.assertNotRegex(" ".join(with_rate.item.get("guesses", [])), "only a minimum charge")

    # Kling O1's mode select offers reference-to-video too, so its references
    # count; an edit that sends them must still be billed the edit rate, not the
    # cheaper image-reference rate. Its catalog bills an edit by the source
    # video's length, in text.
    def test_edit_with_references_keeps_its_edit_rate(self):
        clip = {"id": "clip", "type": "input", "fields": {}}
        video = {"from": {"node": "clip", "port": "video"}, "to": {"node": "n", "port": "video"}}
        ref = wire("ref1")
        for links in ([video], [video, ref]):
            label = "%d wires" % len(links)
            extra = [clip] + sources([ref])
            r = one("vedit", "kling-video-o1", {"prompt": "x"}, links=links, extra_nodes=extra)
            self.near(r.usd, 0.168 * 5, label)          # video_edit rate × the requested 5 s
            self.assertEqual(r.item["basis"], "guess", label)
            self.assertRegex(" ".join(r.item["guesses"]), "verified source-video seconds")
            self.assertEqual(one("vedit", "kling-video-o1", {"prompt": "x"}, links=links, extra_nodes=extra,
                                 strict=True).unpriced, 1)
        # A text request with a reference is billed the image-reference rate.
        t = one("tvideo", "kling-video-o1", {"prompt": "x"}, links=[ref], extra_nodes=sources([ref]))
        self.near(t.usd, 0.112 * 5)
        self.assertEqual(t.item["basis"], "catalog")

    # A length the model's duration select does not offer. Kling O1 offers 5 and
    # 10 s and bills "the larger of the requested duration and the output
    # seconds submitted upstream", so 1 s was quoted $0.112 and runs (and
    # bills) 5 s.
    def test_unlisted_clip_length_is_priced_at_the_default_or_in_model_opts_at_the_next_listed_length(self):
        for dur in ("1", "7", "4.5", "12"):
            r = one("tvideo", "kling-video-o1", {"prompt": "x", "duration": dur}, strict=True)
            self.near(r.usd, 0.112 * 5, dur)
            self.assertEqual(r.item["basis"], "catalog", dur)
        cats = without_default("kling-video-o1")
        for dur, secs in (("1", 5), ("7", 10), ("4.5", 5)):
            sent = {"prompt": "x", "modelOpts": {"duration": dur}}
            r = one("tvideo", "kling-video-o1", sent, cats=cats)
            self.near(r.usd, 0.112 * secs, dur)
            self.assertEqual(r.item["basis"], "guess", dur)
            self.assertRegex(" ".join(r.item["guesses"]), "does not list a")
            self.assertEqual(one("tvideo", "kling-video-o1", sent, cats=cats, strict=True).unpriced, 1, dur)
        # Above the longest listed length the requested length is priced.
        self.near(one("tvideo", "kling-video-o1", {"prompt": "x", "modelOpts": {"duration": "12"}}, cats=cats).usd, 0.112 * 12)
        # Listed lengths, and the default, are unchanged.
        for dur, secs in (("5", 5), ("10", 10), (10, 10), ("", 5)):
            r = one("tvideo", "kling-video-o1", {"prompt": "x", "duration": dur})
            self.near(r.usd, 0.112 * secs, str(dur))
            self.assertEqual(r.item["basis"], "catalog", str(dur))

    # The lengths and minimum a catalog states only in its pricing block (MiniMax
    # Hailuo 2.3 Pro makes 5 s clips and has no duration parameter; MiniMax H3
    # bills at least 5 s without a LoRA) bound the price too.
    def test_length_list_or_minimum_in_the_pricing_block_is_honoured(self):
        image = {"extra_nodes": [{"id": "src_image", "type": "iupload", "fields": {}}], "links": [wire("image")]}
        for ntype, ctx in (("tvideo", {}), ("ivideo", image)):
            for dur in ("1", "2", "4.5"):
                label = "%s %s" % (ntype, dur)
                r = one(ntype, "minimax-hailuo-23-pro", {"prompt": "x", "duration": dur}, **ctx)
                self.near(r.usd, 0.49, label)
                self.assertEqual(r.item["basis"], "guess", label)
                self.assertRegex(" ".join(r.item["guesses"]), "does not list a")
                self.assertEqual(one(ntype, "minimax-hailuo-23-pro", {"prompt": "x", "duration": dur},
                                     strict=True, **ctx).unpriced, 1)
            # The listed length and the blank default are unchanged and exact.
            for dur in ("5", ""):
                label = "%s %s" % (ntype, dur)
                r = one(ntype, "minimax-hailuo-23-pro", {"prompt": "x", "duration": dur}, **ctx)
                self.near(r.usd, 0.49, label)
                self.assertEqual(r.item["basis"], "catalog", label)
        # Above the only listed length the requested length is priced, as a guess.
        long = one("tvideo", "minimax-hailuo-23-pro", {"prompt": "x", "duration": "10"})
        self.near(long.usd, 0.98)
        self.assertEqual(long.item["basis"], "guess")
        # A modelOpts length goes out when the node has none, and is held to the same list.
        opt = one("tvideo", "minimax-hailuo-23-pro", {"prompt": "x", "modelOpts": {"duration": "1"}})
        self.near(opt.usd, 0.49)
        self.assertEqual(opt.item["basis"], "guess")
        # MiniMax H3 without a LoRA bills at least its 5 s minimum.
        for dur, secs in (("3", 5), ("4", 5), ("5", 5), ("6", 6), ("", 5)):
            r = one("tvideo", "minimax-h3", {"prompt": "x", "duration": dur})
            self.near(r.usd, 0.14 * secs, "h3 " + dur)
            self.assertEqual(r.item["basis"], "catalog", "h3 " + dur)
        # With a LoRA the LoRA block's own 3 s minimum applies: 3 s at 480p.
        lora = one("tvideo", "minimax-h3", {"prompt": "x", "duration": "3",
                                            "loras": [{"url": "https://example.com/a.safetensors", "strength": "1"}]})
        self.near(lora.usd, 0.05 * 3)

    def test_fractional_model_opts_length_on_whole_second_parameter_is_the_next_second(self):
        for model, fields, dur, usd in (
            ("sand-ai/magi-2", {}, "4.01", 0.40),                          # integer 4–30, $0.08/s
            ("sand-ai/magi-2", {}, "4.5", 0.40),
            ("blackforestlabs/flux-3.1-video", {}, "5.01", 0.72),          # integer 5–20, $0.12/s at 1080p
            ("alibaba/wan-3.0-prime", {"resolution": "1080p"}, "2.01", 0.90),   # number, step 1, $0.30/s
        ):
            label = "%s %s" % (model, dur)
            f, cats = dict({"prompt": "x", "modelOpts": {"duration": dur}}, **fields), without_default(model)
            r = one("tvideo", model, f, cats=cats)
            self.near(r.usd, usd, label)
            self.assertEqual(r.item["basis"], "guess", label)
            self.assertRegex(" ".join(r.item["guesses"]), "whole seconds")
            self.assertEqual(one("tvideo", model, f, cats=cats, strict=True).unpriced, 1)
        # On the step it goes out as the default, 5 s.
        self.near(one("tvideo", "sand-ai/magi-2", {"prompt": "x", "duration": "4.5"}, strict=True).usd, 0.40)
        # Whole lengths are unchanged and exact.
        for model, fields, dur, usd in (
            ("sand-ai/magi-2", {}, "4", 0.32),
            ("sand-ai/magi-2", {}, "5", 0.40),
            ("blackforestlabs/flux-3.1-video", {}, "6", 0.72),
            ("alibaba/wan-3.0-prime", {"resolution": "1080p"}, "3", 0.90),
            ("alibaba/wan-3.0-prime", {"resolution": "1080p"}, "3.0", 0.90),
        ):
            label = "%s %s" % (model, dur)
            r = one("tvideo", model, dict({"prompt": "x", "duration": dur}, **fields))
            self.near(r.usd, usd, label)
            self.assertEqual(r.item["basis"], "catalog", label)
        # A parameter that takes tenths (Mirelo SFX 2.0, step 0.1) keeps the fraction.
        toy = {"video": [{"id": "toy/tenths", "pricing": {"currency": "USD", "per_second": 0.1},
                          "supported_parameters": {"parameters": {"duration": {
                              "type": "number", "min": 1, "max": 10, "step": 0.1, "default": 5}}}}]}
        r = one("tvideo", "toy/tenths", {"prompt": "x", "duration": "2.5"}, cats=toy)
        self.near(r.usd, 0.25)
        self.assertEqual(r.item["basis"], "catalog")

    def test_quote_overlay_still_prices_grok_lite(self):
        # This SDK keeps its 402-quote rate table for grok-imagine-video-1.5-lite,
        # whose catalog row gives only a minimum: 1080p is $0.14/s.
        r = one("tvideo", "grok-imagine-video-1.5-lite", {"prompt": "x", "duration": "15", "resolution": "1080p"})
        self.near(r.usd, 0.14 * 15)
        self.assertEqual(r.item["basis"], "catalog")

    def test_catalog_keys_are_read_in_javascript_order(self):
        # A JavaScript object lists whole-number keys first, from the smallest,
        # so its first per_duration key here is "6" (0.5), where this dict's
        # first key is "10" (0.1). Both are the catalog's price, so a strict
        # estimate quoted 0.1 where the JavaScript one quotes 0.5.
        lengths = {"video": [{"id": "m", "pricing": {"per_duration": {"10": 0.1, "15": 0.05, "6": 0.5}},
                              "supported_parameters": {"parameters": {"duration": {
                                  "type": "select", "options": [{"value": 6}, {"value": 10}], "default": "auto"}}}}]}
        for strict in (False, True):
            r = one("lipsync", "m", {"duration": None}, cats=lengths, strict=strict)
            self.near(r.usd, 0.5)
            self.assertEqual(r.item["basis"], "catalog")
        # Of two equally dear tables, the first in that order stands in for the missing 7 s one.
        tables = {"video": [{"id": "m", "pricing": {"per_duration_by_resolution": {
            "10": {"720p": 0.3, "1080p": 0.6}, "5": {"720p": 0.6, "1080p": 0.1}}},
            "supported_parameters": {"parameters": {"resolution": {"type": "select", "options": ["720p", "1080p"]},
                                                    "duration": {"type": "integer", "min": 1, "max": 20}}}}]}
        r = one("tvideo", "m", {"duration": "7", "resolution": "720p"}, cats=tables)
        self.near(r.usd, 0.6)
        self.assertEqual(r.item["basis"], "guess")
        # Price fields the estimate leaves out are named in the same order.
        fees = {"image": [{"id": "m", "pricing": {"per_image": {"1024x1024": 0.04}, "extra_fee": 0.01, "20": 0.02, "3": 0.03}}]}
        self.assertEqual(one("image", "m", {"size": "1024x1024"}, cats=fees).item["guesses"], [
            "the catalog's 3 is not part of this estimate", "the catalog's 20 is not part of this estimate",
            "the catalog's extra_fee is not part of this estimate"])

    def test_white_space_in_a_setting_is_read_as_javascript_reads_it(self):
        # Python's \s and str.split() take \x1c-\x1f and \x85 for white space
        # and miss \ufeff; JavaScript's \s is the other way round. An estimate
        # priced reference text made of \x1c as no references, and a
        # "4000\x1cx\x1c4000" size at the megapixel rate, where JavaScript's
        # estimate does neither.
        moss = self.moss_without_sizes()
        for ntype, usd in (("tvideo", 0.16), ("ivideo", 0.18)):
            for text in ("", " [ ] ", "\ufeff", "[\ufeff]"):
                fields = {"prompt": "x", "duration": "6", "modelOpts": {"reference_images": text}}
                r = one(ntype, "minimax/h3-hyper", fields)
                self.near(r.usd, usd, "%s %r" % (ntype, text))
                self.assertEqual(r.item["basis"], "catalog", "%s %r" % (ntype, text))
                # Strict mode prices no step that sends modelOpts.
                r = one(ntype, "minimax/h3-hyper", fields, strict=True)
                self.assertEqual((r.priced, r.unpriced), (0, 1), "%s %r" % (ntype, text))
            for text in ("\x1c", "\x1f", "\x85", "[\x85]"):
                fields = {"prompt": "x", "duration": "6", "modelOpts": {"reference_images": text}}
                self.near(one(ntype, "minimax/h3-hyper", fields).usd, 0.11, "%s %r" % (ntype, text))    # one reference
                r = one(ntype, "minimax/h3-hyper", fields, strict=True)
                self.assertEqual((r.priced, r.unpriced), (0, 1), "%s %r" % (ntype, text))
        for size in ("4000 x 4000", "4000\ufeffx\ufeff4000", "4000\u3000*4000"):
            r = one("image", "moss-image", {"prompt": "x", "size": size}, cats=moss, strict=True)
            self.near(r.usd, 0.8, repr(size))
            self.assertEqual(r.item["basis"], "catalog", repr(size))
        for size in ("4000\x1cx\x1c4000", "4000\x85x4000"):
            r = one("image", "moss-image", {"prompt": "x", "size": size}, cats=moss)
            self.assertEqual(r.item["guesses"], ['the catalog lists no price for "%s"' % size])
            self.assertEqual(one("image", "moss-image", {"prompt": "x", "size": size}, cats=moss, strict=True).unpriced, 1)
        # A Speech step's words, which an Avatar step it feeds is billed by, split the same way.
        for sep, secs in ((" ", 10), ("\ufeff", 10), ("\u3000", 10), ("\x1c", 1), ("\x85", 1)):
            src = {"id": "s", "type": "tts", "fields": {"prompt": sep.join(["word"] * 28)}}
            self.assertEqual(avatar_audio_est_seconds(src), secs, repr(sep))


class MediaBillingTest(unittest.TestCase):
    """The two media-billing cases whose expectations moved with this change."""

    def near(self, actual, expected, msg=None):
        self.assertIsNotNone(actual, msg)
        self.assertLess(abs(actual - expected), 1e-12, "%s %r != %r" % (msg or "", actual, expected))

    def test_music_step_bills_the_samples_its_extra_json_asks_for(self):
        # A Music step sends its extraJson and never its modelOpts, so one sample
        # asked in modelOpts still bills the catalog's default of two.
        def music(**fields):
            return estimate_graph_cost({"nodes": [{"id": "n", "type": "music", "fields": dict(
                {"model": "mirelo-ai/sfx2.0", "duration": 1.2}, **fields)}], "links": []}, CATALOG)
        one_sample = music(extraJson='{"num_samples":1}')
        self.near(one_sample.usd, 0.0165 * 1.2)
        self.assertIs(one_sample.exact, False)
        self.near(music(modelOpts={"num_samples": 1}).usd, 0.0165 * 1.2 * 2)

    def test_minimax_rounding_text_and_its_duration_list(self):
        # The duration select lists whole seconds 3-15, and a length it does not
        # list goes out as its default, 5 s. The rounding text is checked on a
        # copy without a list, so 5.04 s still goes out.
        listed = next(r for r in CATALOG["video"] if r.get("id") == "minimax-h3")
        m = json.loads(json.dumps(listed))
        del m["supported_parameters"]["parameters"]["duration"]
        del m["pricing"]["supported_durations"]

        def estimate(fields, model=m):
            f = dict({"model": model["id"], "duration": 5.04, "resolution": "480p"}, **fields)
            return estimate_graph_cost({"nodes": [{"id": "n", "type": "tvideo", "fields": f}], "links": []},
                                       {"video": [model]})
        # No output rounding rule is invented from text about references.
        self.near(estimate({}).usd, 0.14 * 5.04)
        self.near(estimate({"loraUrl": "https://cdn.example/lora"}).usd, 0.05 * 5.04)
        off_list = estimate({}, listed)
        self.near(off_list.usd, 0.14 * 5)
        self.assertEqual(off_list.items[0]["basis"], "catalog")


if __name__ == "__main__":
    unittest.main()
