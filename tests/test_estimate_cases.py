"""The shared prices of conformance/estimates, which the command line cannot show.

Twin of nanoodle-js tests/estimate-cases.test.mjs. conformance/README.md, "Prices", describes the files.
"""

import json
import pathlib
import unittest

from nanoodle import estimate_graph_cost

CASES = pathlib.Path(__file__).parents[1] / "conformance" / "estimates"
OUTPUT = {"upload": "image", "vupload": "video", "aupload": "audio", "mupload": "model", "text": "text", "choice": "text"}


class EstimateCasesTest(unittest.TestCase):
    def test_the_shared_prices(self):
        cases = [(path.stem, case) for path in sorted(CASES.glob("*.json"))
                 for case in json.loads(path.read_text(encoding="utf-8"))]
        self.assertTrue(cases)
        for kind, case in cases:
            for i, step in enumerate(case["steps"], 1):
                with self.subTest("%s#%s, step %d: %s" % (kind, case["name"], i, step.get("note") or case["note"])):
                    wires = {port: {"type": source, "fields": {"optional": True}} if isinstance(source, str) else source
                             for port, source in (step.get("wires") or {}).items()}
                    graph = {
                        "nodes": [*({"id": "s-" + port, **source} for port, source in wires.items()),
                                  {"id": "v", "type": step["type"], "fields": step["fields"]}],
                        "links": [{"id": "l-" + port, "from": {"node": "s-" + port, "port": OUTPUT[source["type"]]},
                                   "to": {"node": "v", "port": port}} for port, source in wires.items()]}
                    item, = estimate_graph_cost(graph, {kind: [case["model"]]}).items
                    if step["usd"] is None:
                        self.assertIsNone(item["usd"])
                    else:
                        self.assertAlmostEqual(item["usd"], step["usd"], 9, item.get("guesses"))
                    self.assertEqual(item["basis"], step["basis"], item.get("guesses"))


if __name__ == "__main__":
    unittest.main()
