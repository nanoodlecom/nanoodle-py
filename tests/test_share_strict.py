"""Share links a paid server reads for an anonymous caller.

The server must be able to (1) tell, with the codec's own rule, whether a link
would be resolved over the network, (2) forbid resolving short links
outright, and (3) decode without the best-effort salvage, whose cost used to
grow with the square of the link. Twin of nanoodle-js
tests/share-strict.test.mjs. Everything runs offline: the redirect reads go
through an injected opener.
"""

import base64
import glob
import gzip
import json
import os
import random
import time
import unittest

from tests import fixture

import nanoodle
from nanoodle import NanoodleError, Workflow, decode_share_fragment, decode_share_url, share_fragment_of
from nanoodle.share import _match_bracket, is_share_ref

GOLDENS = []
for _p in sorted(glob.glob(os.path.join(fixture("share"), "*.json"))):
    with open(_p, encoding="utf-8") as _fh:
        GOLDENS.append(json.load(_fh))
STARTER = next(g for g in GOLDENS if g["name"] == "g-starter")


def b64u(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def corrupt_trailer(url):
    # A char inside the gzip CRC32/ISIZE trailer, as in test_share.
    i = len(url) - 6
    return url[:i] + ("B" if url[i] == "A" else "A") + url[i + 1:]


def counting_opener():
    calls = []

    def opener(url):
        calls.append(str(url))
        return 200, None
    return opener, calls


def short_link_opener():
    frag = STARTER["url"][STARTER["url"].index("#"):]

    def opener(url):
        if url == "https://da.gd/abc":
            return 302, "https://nanoodle.com/" + frag
        return 404, None
    return opener


def damaged_json():
    """Damage in a cosmetic key: the default salvages it, strict mode refuses."""
    graph = dict(STARTER["graph"], view={"panX": 1})
    return json.dumps(graph, separators=(",", ":")).replace('"view":{', '"view"{')


def quadratic_payload(reps):
    return '"nodes":[' * reps


def elapsed_ms(fn):
    t0 = time.monotonic()
    fn()
    return (time.monotonic() - t0) * 1000


class FragmentRuleTest(unittest.TestCase):
    def test_first_hash_must_start_the_share_fragment(self):
        url = STARTER["url"]
        frag = url[url.index("#"):]
        self.assertEqual(share_fragment_of(url), frag)
        self.assertEqual(share_fragment_of(frag), frag)            # bare "#g=…"
        self.assertEqual(share_fragment_of(frag[1:]), frag[1:])    # bare "g=…"
        self.assertEqual(share_fragment_of("  " + url + "  "), frag)
        # A share-looking fragment that is not the first one.
        for ref in ("http://10.0.0.5/admin##g=", "http://127.0.0.1:41021/x#y#g=AAAA",
                    "http://169.254.169.254/latest/meta-data/##g=", "http://example.com/a?b=#c#j=e30",
                    "https://da.gd/abc", "https://nanoodle.com/", "not a link", "", None):
            self.assertIsNone(share_fragment_of(ref), repr(ref))
        # The package exports the same predicate.
        self.assertIs(nanoodle.share_fragment_of, share_fragment_of)
        self.assertIn("share_fragment_of", nanoodle.__all__)

    def test_a_link_is_trimmed_as_javascript_trims_it(self):
        # str.strip() keeps a leading byte order mark and drops \x1c-\x1f and
        # \x85; JavaScript's trim() does the opposite. A link pasted behind a
        # byte order mark was refused, and a short link behind \x1c was
        # fetched, where the JavaScript library does neither.
        url = STARTER["url"]
        frag = url[url.index("#"):]
        self.assertEqual(share_fragment_of("\ufeff" + url + "\ufeff"), frag)
        r = decode_share_url("\ufeff" + url, follow_short_links=False, salvage=False)
        self.assertEqual(r["graph"], STARTER["graph"])
        for pre in ("\x1c", "\x1f", "\x85"):
            self.assertIsNone(share_fragment_of(pre + url), repr(pre))
            opener, calls = counting_opener()
            with self.assertRaises(NanoodleError):
                decode_share_url(pre + "https://da.gd/abc", opener=opener)
            self.assertEqual(calls, [], repr(pre))

    def test_the_scheme_ignores_case_in_ascii_only(self):
        # Matched without regard to case in all of Unicode, the long s ("ſ")
        # stood for "s": "httpſ://…" read as a link, and a short link spelt
        # that way was fetched. The JavaScript library takes neither.
        url = STARTER["url"]
        frag = url[url.index("#"):]
        self.assertEqual(share_fragment_of("HTTPS://x/" + frag), frag)
        self.assertIsNone(share_fragment_of("http\u017f://x/" + frag))
        self.assertFalse(is_share_ref("http\u017f://x/" + frag))
        for ref in ("http\u017f://x/" + frag, "http\u017f://da.gd/abc"):
            for opts in ({}, {"follow_short_links": False, "salvage": False}):
                opener, calls = counting_opener()
                with self.assertRaises(NanoodleError):
                    decode_share_url(ref, opener=opener, **opts)
                self.assertEqual(calls, [], repr(ref))

    def test_decode_share_url_fetches_exactly_when_there_is_no_fragment(self):
        for url in (STARTER["url"], "http://10.0.0.5/admin##g=", "http://127.0.0.1:41021/x#y#g=AAAA",
                    "https://da.gd/abc", "HTTPS://EXAMPLE.COM/#x=1", "https://example.com/#ga=abc"):
            opener, calls = counting_opener()
            try:
                decode_share_url(url, opener=opener)
            except NanoodleError:
                pass   # only whether it fetched matters here
            self.assertEqual(len(calls) > 0, share_fragment_of(url) is None, url)

    def test_follow_short_links_false_refuses_before_any_request(self):
        for url in ("https://da.gd/abc", "http://10.0.0.5/admin##g=", "http://127.0.0.1:1/x#y#g=AAAA",
                    "http://[::1]:8080/"):
            opener, calls = counting_opener()
            with self.assertRaises(NanoodleError) as ctx:
                decode_share_url(url, opener=opener, follow_short_links=False)
            self.assertEqual(getattr(ctx.exception, "code", None), "short-link")
            self.assertNotRegex(str(ctx.exception), "answered|could not resolve")
            self.assertEqual(len(calls), 0, url)
        # A direct link still decodes, offline.
        opener, calls = counting_opener()
        r = decode_share_url(STARTER["url"], opener=opener, follow_short_links=False)
        self.assertEqual(r["graph"], STARTER["graph"])
        self.assertEqual(len(calls), 0)

    def test_short_links_are_still_followed_by_default(self):
        r = decode_share_url("https://da.gd/abc", opener=short_link_opener())
        self.assertEqual(r["graph"], STARTER["graph"])

    def test_workflow_load_takes_the_strict_options(self):
        # They went on to the constructor, which refused them only after the
        # short link had been fetched.
        opener, calls = counting_opener()
        with self.assertRaises(NanoodleError) as ctx:
            Workflow.load("https://da.gd/abc", opener=opener, follow_short_links=False, api_key="unused")
        self.assertEqual(getattr(ctx.exception, "code", None), "short-link")
        self.assertEqual(calls, [])
        corrupt = corrupt_trailer(STARTER["url"])
        self.assertIn("share link was damaged", Workflow.load(corrupt, api_key="unused").warnings[0])
        with self.assertRaises(NanoodleError):
            Workflow.load(corrupt, salvage=False, api_key="unused")
        # A full link loads offline either way, and the defaults still follow a short link.
        wf = Workflow.load(STARTER["url"], follow_short_links=False, salvage=False, api_key="unused")
        self.assertEqual(len(wf.graph.nodes), len(STARTER["graph"]["nodes"]))
        wf = Workflow.load("https://da.gd/abc", opener=short_link_opener(), api_key="unused")
        self.assertEqual(len(wf.graph.nodes), len(STARTER["graph"]["nodes"]))


class StrictDecodeTest(unittest.TestCase):
    def test_salvage_false_refuses_a_damaged_link(self):
        text = damaged_json()
        self.assertIs(decode_share_fragment("#j=" + b64u(text)).get("recovered"), True)
        with self.assertRaises(NanoodleError):
            decode_share_fragment("#j=" + b64u(text), salvage=False)
        with self.assertRaisesRegex(NanoodleError, "not valid JSON"):
            decode_share_url("https://nanoodle.com/#j=" + b64u(text), salvage=False)
        # A corrupted gzip trailer: strict mode does not inflate laxly.
        corrupt = corrupt_trailer(STARTER["url"])
        self.assertIs(decode_share_url(corrupt).get("recovered"), True)
        with self.assertRaises(NanoodleError):
            decode_share_url(corrupt, salvage=False)
        # #a= takes the option too.
        app = next(g for g in GOLDENS if g["name"].startswith("a-") and "#a=u" not in g["url"])
        bad = corrupt_trailer(app["url"])
        self.assertIs(decode_share_url(bad).get("recovered"), True)
        with self.assertRaises(NanoodleError):
            decode_share_url(bad, salvage=False)
        # Pristine links decode the same either way.
        for g in GOLDENS:
            self.assertEqual(decode_share_url(g["url"], salvage=False)["graph"], g["graph"], g["name"])

    def test_salvage_false_never_runs_the_salvage_scan(self):
        url = "https://nanoodle.com/#g=" + b64u(gzip.compress(quadratic_payload(22000).encode()))

        def strict():
            with self.assertRaises(NanoodleError):
                decode_share_url(url, salvage=False)
        self.assertLess(elapsed_ms(strict), 500)

    def test_opt_out_that_is_not_exactly_true_refuses(self):
        # Only True, or leaving the option out, keeps the permissive default:
        # a server passing "false", 0 or None from its configuration is strict.
        text = damaged_json()
        for off in ("false", 0, None, "", "no", "true", 1, False):
            opener, calls = counting_opener()
            with self.assertRaises(NanoodleError) as ctx:
                decode_share_url("https://da.gd/abc", opener=opener, follow_short_links=off)
            self.assertEqual(getattr(ctx.exception, "code", None), "short-link", repr(off))
            self.assertEqual(len(calls), 0, repr(off))
            with self.assertRaises(NanoodleError, msg=repr(off)):
                decode_share_fragment("#j=" + b64u(text), salvage=off)
            with self.assertRaisesRegex(NanoodleError, "not valid JSON", msg=repr(off)):
                decode_share_url("https://nanoodle.com/#j=" + b64u(text), salvage=off)
        # True and an absent option keep following and salvaging.
        n = len(STARTER["graph"]["nodes"])
        self.assertEqual(len(decode_share_url("https://da.gd/abc", opener=short_link_opener(),
                                              follow_short_links=True)["graph"]["nodes"]), n)
        self.assertEqual(len(decode_share_url("https://da.gd/abc", opener=short_link_opener())["graph"]["nodes"]), n)
        self.assertIs(decode_share_fragment("#j=" + b64u(text), salvage=True).get("recovered"), True)
        self.assertIs(decode_share_fragment("#j=" + b64u(text)).get("recovered"), True)


class BoundedSalvageTest(unittest.TestCase):
    # Time limits are a few times the JS ones: CPython runs the same linear scan
    # several times slower than V8. A quadratic scan misses them by far more.

    def test_salvage_of_a_repeated_unbalanced_key_is_linear(self):
        # A decode bomb: '"nodes":[' repeated. Each occurrence used to re-scan to
        # the end of the text, so 198 kB took seconds.
        def decode(reps):
            frag = "#g=" + b64u(gzip.compress(quadratic_payload(reps).encode()))

            def run():
                with self.assertRaises(NanoodleError):
                    decode_share_fragment(frag)
            return elapsed_ms(run)
        decode(1000)   # warm up
        small = decode(22000)      # 198 kB, a 602-character link
        self.assertLess(small, 3000, "22000 repetitions took %d ms" % small)
        big = decode(200000)       # 1.8 MB: quadratic would be ~80x slower than 22000
        self.assertLess(big, 9000, "200000 repetitions took %d ms" % big)

    def test_salvage_stays_bounded_for_other_hostile_shapes(self):
        shapes = {
            # Balanced at every level, so every occurrence parses its whole tail and fails late.
            "nested_objects": '{"x":' + '{"nodes":' * 30000 + "1" + "}" * 30000 + "x",
            # Brackets inside strings flip the scanner's string state on every occurrence.
            "quoted": '"' + '"nodes":["' * 30000,
            # Whitespace runs between key and value.
            "spaced": ('"nodes"' + " " * 50 + ":[") * 20000,
            # #a= salvage reads "graph" before "nodes" and "links".
            "app": '"graph":{' * 30000,
        }
        for name, text in shapes.items():
            for frag in ("#j=" + b64u(text), "#a=u" + b64u(text), "#g=" + b64u(gzip.compress(text.encode()))):
                def run():
                    try:
                        decode_share_fragment(frag)
                    except NanoodleError:
                        pass   # any other error fails the test
                ms = elapsed_ms(run)
                self.assertLess(ms, 4500, "%s %s: %d ms" % (name, frag[:4], ms))

    def test_salvage_jumps_text_that_cannot_close_the_bracket(self):
        # A small link can inflate to tens of megabytes of spaces, or of one
        # long string, after an unbalanced key. The scan jumps such runs instead
        # of stepping through them a character at a time (4 to 5 s here for
        # 32 MB), and spends its budget all the same.
        mb = 32
        for name, head, fill in (("spaces", b'"nodes":[', b" "), ("string", b'"nodes":["', b"a")):
            body = gzip.compress(head + fill * (mb << 20), 9)
            frag = "#g=" + b64u(body)
            del body

            def run():
                with self.assertRaises(NanoodleError):
                    decode_share_fragment(frag)
            ms = elapsed_ms(run)
            self.assertLess(ms, 1500, "%s, %d MB: %d ms" % (name, mb, ms))

    def test_jumping_scan_spends_the_budget_of_a_step_by_step_scan(self):
        # The scan as nanoodle-js writes it, a character at a time.
        def stepwise(text, i, budget):
            if i >= len(text) or text[i] not in "[{":
                return -1
            depth, in_str, j = 0, False, i
            while j < len(text):
                budget[0] -= 1
                if budget[0] < 0:
                    return -2
                c = text[j]
                if in_str:
                    if c == "\\":
                        j += 1
                    elif c == '"':
                        in_str = False
                elif c == '"':
                    in_str = True
                elif c in "[{":
                    depth += 1
                elif c in "]}":
                    depth -= 1
                    if not depth:
                        return j
                j += 1
            return -1

        rnd = random.Random(1214)
        alphabet = '[]{}"\\ a:,'
        for _ in range(20000):
            text = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 40)))
            i = rnd.randint(0, len(text))
            start = rnd.randint(-1, 50)
            want, got = [start], [start]
            expected = stepwise(text, i, want)
            self.assertEqual((_match_bracket(text, i, got), got[0]), (expected, want[0]),
                             "%r at %d, budget %d" % (text, i, start))

    def test_the_same_links_decode_as_in_javascript(self):
        graph = {"nodes": [{"id": "a", "type": "text", "fields": {"text": "x"}}], "links": []}
        text = json.dumps(graph).encode()
        half = len(text) // 2
        for name, payload in (("byte-order mark", gzip.compress(b"\xef\xbb\xbf" + text)),
                              ("two members", gzip.compress(text[:half]) + gzip.compress(text[half:]))):
            with self.subTest(name):
                result = decode_share_fragment("#g=" + b64u(payload), salvage=False)
                self.assertEqual((result["graph"], result.get("recovered")), (graph, None))
        damaged = "#g=" + b64u(gzip.compress(text) + b"junk")
        self.assertIs(decode_share_fragment(damaged).get("recovered"), True)
        nan = "#j=" + b64u(b'{"nodes": [], "links": [], "x": NaN}')
        for link in (damaged, nan):
            with self.assertRaises(NanoodleError):
                decode_share_fragment(link, salvage=False)

    def test_an_odd_last_character_is_dropped_when_salvaging(self):
        graph = {"nodes": [{"id": "a", "type": "text", "fields": {}}], "links": []}
        fragment = "#j=" + b64u(json.dumps(graph) + " " * 3)
        fragment += "A" * ((4 - len(fragment[3:]) % 4) % 4 + 1)
        self.assertEqual(len(fragment[3:]) % 4, 1)
        with self.assertRaisesRegex(NanoodleError, "truncated"):
            decode_share_fragment(fragment, salvage=False)
        self.assertEqual(decode_share_fragment(fragment)["graph"]["nodes"], graph["nodes"])

    def test_bounded_salvage_still_recovers_damaged_links(self):
        # Several damaged "nodes" occurrences before the intact one.
        nodes, links = STARTER["graph"]["nodes"], STARTER["graph"]["links"]
        text = ('{"note":"nodes": [1,{"nodes":[ broken, "v":1,"nodes":' + json.dumps(nodes)
                + ',"links":' + json.dumps(links) + ',"view":{')
        r = decode_share_fragment("#j=" + b64u(text))
        self.assertIs(r.get("recovered"), True)
        self.assertEqual(r["graph"]["nodes"], nodes)
        self.assertEqual(r["graph"]["links"], links)


if __name__ == "__main__":
    unittest.main()
