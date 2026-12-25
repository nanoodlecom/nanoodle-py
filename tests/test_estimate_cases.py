"""The shared prices of conformance/estimates, which the command line cannot show.

Twin of nanoodle-js tests/estimate-cases.test.mjs. conformance/README.md, "Prices", describes the files.
"""

import json
import pathlib
import unittest

from nanoodle import estimate_graph_cost

CASES = pathlib.Path(__file__).parents[1] / "conformance" / "estimates"
OUTPUT = {"upload": "image", "vupload": "video", "aupload": "audio"}


class EstimateCasesTest(unittest.TestCase):
    def test_the_shared_prices(self):
        cases = [(path.stem, case) for path in sorted(CASES.glob("*.json"))
                 for case in json.loads(path.read_text(encoding="utf-8"))]
        self.assertTrue(cases)
        for file, case in cases:
            for i, step in enumerate(case["steps"], 1):
                with self.subTest("%s#%s, step %d: %s" % (file, case["name"], i, case["note"])):
                    wires = step.get("wires") or {}
                    graph = {
                        "nodes": [*({"id": "s-" + port, "type": source, "fields": {"optional": True}}
                                    for port, source in wires.items()),
                                  {"id": "v", "type": step["type"], "fields": step["fields"]}],
                        "links": [{"id": "l-" + port, "from": {"node": "s-" + port, "port": OUTPUT[source]},
                                   "to": {"node": "v", "port": port}} for port, source in wires.items()]}
                    item, = estimate_graph_cost(graph, {"video": [case["model"]]}).items
                    self.assertLess(abs(item["usd"] - step["usd"]), 1e-9, "%s (%s)" % (item["usd"], item.get("guesses")))
                    self.assertEqual(item["basis"], step["basis"], item.get("guesses"))


if __name__ == "__main__":
    unittest.main()
