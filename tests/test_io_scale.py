"""Deriving a graph's input and output keys is near-linear.

Loading a graph derived its keys by trying "Text", "Text 2", "Text 3", … for
every node and by scanning every wire for every node, so a graph of 7000
bare text nodes took seconds of CPU before a paid server could count its
nodes. The keys are exactly the ones the old rule gave. Twin of nanoodle-js
tests/io-scale.test.mjs.
"""

import json
import time
import unittest

from nanoodle import NanoodleError, Workflow
from nanoodle.graph import display_name, materialize, topo_order
from nanoodle.iodef import derive_inputs, derive_outputs, derive_settings
from nanoodle.unset import folded

N = 7000


def ids(n, f):
    return [f(i) for i in range(n)]


class ScaleTest(unittest.TestCase):
    # The JS limits are 1500 ms per load; CPython does the same linear work
    # several times slower than V8, and the old rule takes tens of seconds here.
    LIMIT_MS = 6000

    def timed(self, label, graph, max_ms=LIMIT_MS):
        t0 = time.monotonic()
        wf = Workflow.from_dict(graph, api_key="")
        counts = (len(wf.inputs), len(wf.outputs), len(wf.settings))
        ms = (time.monotonic() - t0) * 1000
        self.assertLess(ms, max_ms, "%s: loading %d nodes took %d ms" % (label, len(graph["nodes"]), ms))
        return counts

    def test_large_graphs_load_in_near_linear_time(self):
        self.timed("text sinks", {"nodes": ids(N, lambda i: {"id": str(i), "type": "text"}), "links": []})
        self.timed("join sinks", {"nodes": ids(N, lambda i: {"id": str(i), "type": "join"}), "links": []})
        self.timed("llm nodes", {"nodes": ids(N, lambda i: {"id": str(i), "type": "llm"}), "links": []})
        # Half the ids squat on the suffixes the other half would be given.
        self.timed("ids on suffixes", {"nodes": ids(N // 2, lambda i: {"id": str(i), "type": "text"})
                                       + ids(N // 2, lambda i: {"id": "Text %d" % (i + 2), "type": "text"}),
                                       "links": []})
        # Names that differ only in case share one lowercase key sequence.
        self.timed("case variants", {
            "nodes": ids(N, lambda i: {"id": str(i), "type": "text", "name": "".join(
                c.upper() if (i >> b) & 1 else c for b, c in enumerate("abcdefghijklm"))}),
            "links": []})
        # Wires: field overrides on every node, and vframes fan-out.
        self.timed("text into join", {
            "nodes": ids(N // 2, lambda i: {"id": "t%d" % i, "type": "text"})
            + ids(N // 2, lambda i: {"id": "j%d" % i, "type": "join"}),
            "links": ids(N // 2, lambda i: {"from": {"node": "t%d" % i, "port": "text"},
                                            "to": {"node": "j%d" % i, "port": "a"}})})
        self.timed("vframes", {
            "nodes": ids(N // 2, lambda i: {"id": "v%d" % i, "type": "vframes"})
            + ids(N // 2, lambda i: {"id": "r%d" % i, "type": "resize"}),
            "links": ids(N // 2, lambda i: {"from": {"node": "v%d" % i, "port": "frame1"},
                                            "to": {"node": "r%d" % i, "port": "image"}})})
        # A cycle is reported, and naming its nodes stays cheap.
        cyc = {"nodes": ids(N, lambda i: {"id": str(i), "type": "join"}), "links": []}
        for i in range(N // 2, N):
            cyc["links"].append({"from": {"node": str(i), "port": "text"},
                                 "to": {"node": str(i + 1 if i + 1 < N else N // 2), "port": "a"}})
        g = materialize(cyc)
        t0 = time.monotonic()
        with self.assertRaisesRegex(NanoodleError, "cycle"):
            topo_order(g)
        self.assertLess((time.monotonic() - t0) * 1000, 4000)


# ---- the keys are the old rule's keys ----

# The old allocator, verbatim: try each suffix in turn.
def old_reserve_key(reserved, key, owner):
    key = folded(key)
    reserved[key] = owner if reserved.get(key, owner) == owner else None


def old_unique_key(base, used, reserved, owner):
    key = base
    normalized = folded(key)
    suffix = 2
    while normalized in used or reserved.get(normalized, owner) != owner:
        key = f"{base} {suffix}"
        normalized = folded(key)
        suffix += 1
    used.add(normalized)
    return key


def old_input_keys(inputs):
    """The old input key assignment, applied to the entries the new code derived."""
    per_node = {}
    for spec in inputs:
        per_node.setdefault(spec.node_id, []).append(spec)
    reserved = {}
    for spec in inputs:
        owner = (spec.node_id, spec.field)
        old_reserve_key(reserved, f"{spec.node_id}.{spec.field}", owner)
        if len(per_node[spec.node_id]) == 1:
            old_reserve_key(reserved, spec.node_id, owner)
    used = set()
    keys = []
    for spec in inputs:
        node_inputs = per_node[spec.node_id]
        required = [s for s in node_inputs if not s.optional]
        names = ((len(required) == 1 and required[0] is spec)
                 or (not required and len(node_inputs) == 1))
        cand = spec.node_name if (spec.node_name and names) else spec.label
        keys.append(old_unique_key(cand, used, reserved, (spec.node_id, spec.field)))
    return keys


def old_output_keys(graph, outputs):
    sinks = [graph.node(o.node_id) for o in outputs]
    reserved = {}
    for node in sinks:
        old_reserve_key(reserved, node.id, node.id)
    used = set()
    return [old_unique_key(display_name(node), used, reserved, node.id) for node in sinks]


def rng(seed):
    """The JS test's PRNG, double arithmetic included, so the rounds are the same graphs."""
    state = [seed]

    def rand():
        v = float(state[0]) * 1103515245.0 + 12345.0
        state[0] = (int(v) % (1 << 32)) & 0x7FFFFFFF
        return state[0] / 0x7FFFFFFF
    return rand


class KeyRuleTest(unittest.TestCase):
    def test_keys_match_the_old_rule_on_random_tricky_graphs(self):
        rand = rng(1214)

        def pick(arr):
            return arr[int(rand() * len(arr))]
        # Ids and names chosen to collide: suffixes, case variants, addresses, spaces, sigma.
        IDS = ["Text", "text", "TEXT", "Text 2", "text 3", "Text 10", "Prompt", "prompt 2", "Out", "out 2",
               "a", "A", "a.text", "Text 2 2", " Text", "Choice", "ΟΔΟΣ", "οδος 2", "Join", "join 2", "1", "2",
               "LLM", "llm 2"]
        NAMES = ["", "", "", "Text", "text", "Text 2", "Prompt", "Out", "out", "Choice", "ΟΔΟΣ", "Join", "a", "LLM 2"]
        TYPES = ["text", "text", "llm", "join", "choice", "image", "tts", "upload", "edit", "inpaint", "decide"]
        cyclic = 0
        for rnd in range(400):
            count = 2 + int(rand() * 14)
            nodes = []
            seen = set()
            for i in range(count):
                nid = pick(IDS)
                if nid in seen:
                    nid = "%s#%d" % (nid, i)
                seen.add(nid)
                n = {"id": nid, "type": pick(TYPES), "fields": {}}
                name = pick(NAMES)
                if name:
                    n["name"] = name
                if rand() < 0.2:
                    n["fields"]["optional"] = True
                nodes.append(n)
            links = []
            for i in range(count):
                if rand() < 0.5:
                    continue
                src, dst = pick(nodes), pick(nodes)
                if src is dst:
                    continue
                port = pick(["prompt", "a", "b", "text", "system", "image", "image2", "question"])
                links.append({"from": {"node": src["id"], "port": "text"}, "to": {"node": dst["id"], "port": port}})
            what = "round %d: %s" % (rnd, json.dumps({"nodes": nodes, "links": links}, ensure_ascii=False))
            g = materialize({"nodes": nodes, "links": links})
            inputs = derive_inputs(g)
            self.assertEqual([e.key for e in inputs], old_input_keys(inputs), "inputs, " + what)
            try:
                outputs = derive_outputs(g)
            except NanoodleError as e:
                # This SDK refuses a cyclic graph's outputs (the JS one still keys them).
                self.assertIn("cycle", str(e), what)
                cyclic += 1
                continue
            self.assertEqual([o.key for o in outputs], old_output_keys(g, outputs), "outputs, " + what)
        self.assertLess(cyclic, 100)

    def test_hand_picked_key_cases_keep_their_keys(self):
        # A node id squatting on a suffix pushes the second "Text" past it; the id's owner keeps it.
        m = materialize({"nodes": [{"id": "n1", "type": "text"}, {"id": "Text 2", "type": "text"},
                                   {"id": "n3", "type": "text"}], "links": []})
        self.assertEqual([e.key for e in derive_inputs(m)], ["Text", "Text 2", "Text 3"])
        self.assertEqual([o.key for o in derive_outputs(m)], ["Text", "Text 2", "Text 3"])
        # Case variants share one key sequence.
        c = materialize({"nodes": [{"id": "x1", "type": "text", "name": "Cat"}, {"id": "x2", "type": "text", "name": "CAT"},
                                   {"id": "x3", "type": "text", "name": "cat"}], "links": []})
        self.assertEqual([e.key for e in derive_inputs(c)], ["Cat", "CAT 2", "cat 3"])
        # Wired fields are not inputs, and settings skip wired knobs.
        w = materialize({"nodes": [{"id": "t", "type": "text", "fields": {"text": "hi"}},
                                   {"id": "j", "type": "join", "fields": {}}],
                         "links": [{"from": {"node": "t", "port": "text"}, "to": {"node": "j", "port": "a"}}]})
        self.assertFalse(any(s.node_id == "j" and s.field == "a" for s in derive_settings(w)))
        self.assertEqual([o.node_id for o in derive_outputs(w)], ["j"])
        self.assertFalse(any(e.node_id == "j" and e.field == "a" for e in derive_inputs(w)))


class LinearTest(unittest.TestCase):
    """Four times the steps take about four times the CPU time, not sixteen. The ratio, and
    not a time, so that a slow or busy machine gives the same answer."""

    SMALL, FACTOR = 400, 4

    def assert_linear(self, prepare):
        def cost(n):
            job = prepare(n)
            times = []
            for _ in range(3):
                t0 = time.process_time()
                job()
                times.append(time.process_time() - t0)
            return min(times)
        cost(self.SMALL // 4)   # imports and caches
        small, large = cost(self.SMALL), cost(self.SMALL * self.FACTOR)
        self.assertLess(large / max(small, 0.001), self.FACTOR * 2.2)

    @staticmethod
    def _link(source, target, port):
        return {"from": {"node": source, "port": "text"}, "to": {"node": target, "port": port}}

    def test_run_chain(self):
        def prepare(n):
            nodes = [{"id": "0", "type": "text", "fields": {"text": "x"}}]
            nodes += [{"id": str(i), "type": "join"} for i in range(1, n)]
            return Workflow.from_dict({"nodes": nodes, "links": [
                self._link(str(i - 1), str(i), "a") for i in range(1, n)]}, api_key="").run
        self.assert_linear(prepare)

    def test_run_wide(self):
        def prepare(n):
            nodes = [{"id": "0", "type": "text", "fields": {"text": "x"}}]
            nodes += [{"id": str(i), "type": "join"} for i in range(1, n)]
            return Workflow.from_dict({"nodes": nodes, "links": [
                self._link("0", str(i), "a") for i in range(1, n)]}, api_key="").run
        self.assert_linear(prepare)

    def test_inputs_and_settings(self):
        def prepare(n):
            nodes, inputs, settings = [], {}, {}
            for i in range(n // 2):
                nodes += [{"id": "t%d" % i, "type": "text"}, {"id": "j%d" % i, "type": "join", "fields": {"a": "q"}}]
                inputs["t%d.text" % i] = "v"
                settings["j%d.sep" % i] = "-"
            wf = Workflow.from_dict({"nodes": nodes}, api_key="")
            return lambda: wf.run(inputs, settings)
        self.assert_linear(prepare)

    def test_estimate(self):
        catalogs = {"image": [{"id": "m", "pricing": {"per_image": 0.1}}],
                    "video": [{"id": "m", "pricing": {"per_second": 0.1}}]}
        for ntype in ("edit", "tvideo", "lipsync"):
            def prepare(n, ntype=ntype):
                nodes = [{"id": "t", "type": "text", "fields": {"text": "x"}}]
                nodes += [{"id": str(i), "type": ntype, "fields": {"model": "m"}} for i in range(n)]
                wf = Workflow.from_dict({"nodes": nodes, "links": [
                    self._link("t", str(i), "prompt") for i in range(n)]}, api_key="")
                return lambda: wf.estimate(catalogs)
            with self.subTest(ntype=ntype):
                self.assert_linear(prepare)

    def test_a_run_does_not_copy_media(self):
        media = "data:image/png;base64," + "A" * 1000
        wf = Workflow.from_dict({"nodes": [{"id": "u", "type": "upload", "fields": {"image": media}}]}, api_key="")
        self.assertIs(wf._copy_graph().node("u").fields["image"], wf.graph.node("u").fields["image"])


if __name__ == "__main__":
    unittest.main()
