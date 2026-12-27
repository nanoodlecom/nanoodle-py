"""The shared prices of conformance/estimates, which the command line cannot show.

Twin of nanoodle-js tests/estimate-cases.test.mjs. conformance/README.md, "Prices", describes the files.
"""

import json
import pathlib
import unittest

from nanoodle import estimate_graph_cost

CASES = pathlib.Path(__file__).parents[1] / "conformance" / "estimates"
OUTPUT = {"upload": "image", "vupload": "video", "aupload": "audio", "mupload": "model", "text": "text", "choice": "text"}


def before(wires, to):
    """The steps in front of ``to``, each with those before it."""
    found = []
    for port, given in (wires or {}).items():
        source = {"type": given, "fields": {"optional": True}} if isinstance(given, str) else given
        nid = "%s-%s" % (to, port)
        found += [{"output": OUTPUT.get(source["type"]), **source, "id": nid, "to": to, "port": port},
                  *before(source.get("wires"), nid)]
    return found


class EstimateCasesTest(unittest.TestCase):
    def test_the_shared_prices(self):
        cases = [(path.stem, case) for path in sorted(CASES.glob("*.json"))
                 for case in json.loads(path.read_text(encoding="utf-8"))]
        self.assertTrue(cases)
        for kind, case in cases:
            for i, step in enumerate(case["steps"], 1):
                with self.subTest("%s#%s, step %d: %s" % (kind, case["name"], i, step.get("note") or case["note"])):
                    sources = before(step.get("wires"), "v")
                    graph = {
                        "nodes": [*({key: source[key] for key in ("id", "type", "fields")} for source in sources),
                                  {"id": "v", "type": step["type"], "fields": step["fields"]}],
                        "links": [{"id": "l-" + source["id"], "from": {"node": source["id"], "port": source["output"]},
                                   "to": {"node": source["to"], "port": source["port"]}} for source in sources]}
                    catalogs = {"image": [source["row"] for source in sources if source.get("row")]}
                    catalogs[kind] = [case["model"], *catalogs.get(kind, [])]
                    item = next(item for item in estimate_graph_cost(graph, catalogs).items if item["node_id"] == "v")
                    if step["usd"] is None:
                        self.assertIsNone(item["usd"])
                    else:
                        self.assertAlmostEqual(item["usd"], step["usd"], 9, item.get("guesses"))
                    self.assertEqual(item["basis"], step["basis"], item.get("guesses"))


if __name__ == "__main__":
    unittest.main()
