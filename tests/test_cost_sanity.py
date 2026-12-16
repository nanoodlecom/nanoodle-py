"""A provider-reported cost is money the run spent, so it can never be
negative, NaN or infinite.

A negative per-call figure used to be added to the run total, which a paid
server then charged as exact: a -0.005 chat call next to a 0.009 image
settled at 0.004. Any such figure is now unknown (None), and the run total is
marked inexact. Twin of nanoodle-js tests/cost-sanity.test.mjs. Nothing here
touches the network.
"""

import json
import time
import unittest

from tests._util import tripwire_http
from nanoodle import Workflow
from nanoodle.engine import Engine
from nanoodle.transport import HttpResponse

cost_from_json = Engine._cost_from_json
cost_from_headers = Engine._cost_from_headers


def res(headers=None):
    return HttpResponse(200, headers or {}, b"")


def usd_of_json(j):
    return cost_from_json(j)[0]


def usd_of_headers(headers):
    return cost_from_headers(res(headers))[0]


class CostSanityTest(unittest.TestCase):
    def test_negative_non_finite_and_blank_json_costs_are_unknown(self):
        self.assertIsNone(usd_of_json({"x_nanogpt_pricing": {"costUsd": -0.005}}))
        self.assertIsNone(usd_of_json({"x_nanogpt_pricing": {"cost": "-1"}}))
        self.assertIsNone(usd_of_json({"x_nanogpt_pricing": {"amount": ""}}))    # blank text is not a price
        self.assertIsNone(usd_of_json({"x_nanogpt_pricing": {"amount": "  "}}))
        self.assertIsNone(usd_of_json({"x_nanogpt_pricing": {"costUsd": "Infinity"}}))
        self.assertIsNone(usd_of_json({"metadata": {"cost": -2}}))
        self.assertIsNone(usd_of_json({"cost": -0.5}))
        self.assertIsNone(usd_of_json({"cost": float("nan")}))
        self.assertIsNone(usd_of_json({"cost": float("inf")}))
        self.assertIsNone(usd_of_json({"x_nanogpt_pricing": {"costUsd": True}}))
        self.assertIsNone(usd_of_json({"x_nanogpt_pricing": {"costUsd": [0.1]}}))

    def test_bad_json_figure_falls_through_to_the_next_source(self):
        self.assertEqual(usd_of_json({"x_nanogpt_pricing": {"costUsd": -0.005}, "metadata": {"cost": 0.002}}), 0.002)
        self.assertEqual(usd_of_json({"cost": -1, "x_nanogpt_pricing": {"amount": "0.004"}}), 0.004)
        # Honest figures are unchanged: zero is still known-free, strings still coerce.
        self.assertEqual(usd_of_json({"cost": 0}), 0)
        self.assertEqual(usd_of_json({"x_nanogpt_pricing": {"amount": "0.004"}}), 0.004)
        self.assertEqual(usd_of_json({"x_nanogpt_pricing": {"costUsd": 0}}), 0)

    def test_negative_or_infinite_header_cost_is_unknown(self):
        self.assertIsNone(usd_of_headers({"x-cost": "-0.01"}))
        self.assertIsNone(usd_of_headers({"x-cost": "Infinity"}))
        self.assertIsNone(usd_of_headers({"x-nano-cost": "-3"}))
        self.assertEqual(usd_of_headers({"x-cost": "0"}), 0)
        # A bad JSON figure no longer hides a good header figure.
        engine = Engine("test-key", "https://api.invalid", tripwire_http)
        usd, _balance = engine._cost_with_headers({"x_nanogpt_pricing": {"costUsd": -1}}, res({"x-cost": "0.02"}))
        self.assertEqual(usd, 0.02)

    def test_cost_not_written_as_a_plain_decimal_is_unknown(self):
        # float() reads "1_000" and "infinity"; a prefix parse reads "12abc" as 12
        # and "0x10" as 0 (an exact "free"). None of them is a figure the provider wrote.
        self.assertIsNone(usd_of_headers({"x-cost": "0x10"}))
        self.assertIsNone(usd_of_headers({"x-cost": "12abc"}))
        self.assertIsNone(usd_of_headers({"x-cost": "0.01,0.02"}))
        self.assertIsNone(usd_of_headers({"x-cost": "1_000"}))
        self.assertIsNone(usd_of_json({"x_nanogpt_pricing": {"costUsd": "0x10"}}))
        self.assertIsNone(usd_of_json({"metadata": {"cost": "1e3e"}}))
        # Honest spellings still read.
        self.assertEqual(usd_of_headers({"x-cost": " 0.01 "}), 0.01)
        self.assertEqual(usd_of_headers({"x-nano-cost": "1.5e-3"}), 0.0015)
        self.assertEqual(usd_of_headers({"x-cost": ".5"}), 0.5)
        self.assertEqual(usd_of_json({"x_nanogpt_pricing": {"costUsd": "+0.25"}}), 0.25)

    def test_bad_x_cost_falls_through_to_x_nano_cost(self):
        self.assertEqual(usd_of_headers({"x-cost": "bad", "x-nano-cost": "0.01"}), 0.01)
        self.assertEqual(usd_of_headers({"x-cost": "-1", "x-nano-cost": "0.01"}), 0.01)
        self.assertEqual(usd_of_headers({"x-cost": "", "x-nano-cost": "0.01"}), 0.01)
        # A good x-cost still wins, and two bad figures are still unknown.
        self.assertEqual(usd_of_headers({"x-cost": "0.02", "x-nano-cost": "0.01"}), 0.02)
        self.assertIsNone(usd_of_headers({"x-cost": "bad", "x-nano-cost": "-3"}))

    def test_long_cost_string_is_read_in_linear_time(self):
        # A pattern that tries every split of a digit run between its whole and
        # fraction parts takes seconds per figure on 40,000 digits and a stray
        # letter. Only the sizes are asserted, never the strings themselves.
        digits = "9" * 40000
        t0 = time.monotonic()
        self.assertIsNone(usd_of_headers({"x-cost": digits + "x"}))
        self.assertIsNone(usd_of_json({"x_nanogpt_pricing": {"costUsd": digits + "x"}}))
        self.assertIsNone(usd_of_json({"metadata": {"cost": "1e" + digits + "x"}}))
        self.assertIsNone(usd_of_headers({"x-cost": "1" + " " * 40000 + "x"}))
        ms = (time.monotonic() - t0) * 1000
        self.assertLess(ms, 1500, "reading four long cost strings took %d ms" % ms)

    def test_negative_call_cost_makes_the_run_total_inexact(self):
        # A chat call reports a negative cost and an image call a positive one.
        # The run total must not come out as a smaller "exact" figure.
        def http(method, url, headers=None, body=None, timeout=None):
            if "/chat/completions" in url:
                payload = {"choices": [{"message": {"content": "a red fox"}}],
                           "x_nanogpt_pricing": {"costUsd": -0.005}}
            elif "/images/generations" in url:
                payload = {"data": [{"b64_json": "iVBORw0KGgo="}], "x_nanogpt_pricing": {"costUsd": 0.009}}
            else:
                return HttpResponse(404, {}, b"not found")
            return HttpResponse(200, {"content-type": "application/json"}, json.dumps(payload).encode())

        wf = Workflow.from_dict({
            "nodes": [
                {"id": "t", "type": "llm", "fields": {"model": "chat-model", "prompt": "describe a fox"}},
                {"id": "i", "type": "image", "fields": {"model": "image-model", "size": "1024x1024"}},
            ],
            "links": [{"from": {"node": "t", "port": "text"}, "to": {"node": "i", "port": "prompt"}}],
        }, api_key="test-key", http=http, base_url="http://127.0.0.1:9")
        r = wf.run({})
        self.assertEqual(r.errors, [])
        self.assertIs(r.cost_exact, False)
        self.assertEqual(r.cost_usd, 0.009)
        self.assertIsNone(r.nodes["t"].cost_usd)
        self.assertEqual(r.nodes["i"].cost_usd, 0.009)


if __name__ == "__main__":
    unittest.main()
