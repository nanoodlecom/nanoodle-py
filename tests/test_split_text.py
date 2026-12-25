"""Split text: what the shared cases (run/split-text) cannot show."""

import time
import unittest

from nanoodle import NanoodleError, Workflow
from nanoodle.split_text import split_text

LONG = 300_000


def wire(source, port, target, into):
    return {"from": {"node": source, "port": port}, "to": {"node": target, "port": into}}


class SplitTextTest(unittest.TestCase):
    def test_text_of_a_model_may_be_anything_and_is_read_in_a_moment(self):
        deep = 200_000
        since = time.process_time()
        for text in (
            "`" * LONG, "```\n" + "`" * LONG + "x", "```" + " " * LONG + "`", " " * LONG + "x", "- \n" * LONG, "\r" * LONG,
            "[" * LONG, "[" * deep + "]" * deep, '{"a":' * deep + "1" + "}" * deep, '{"a":' + "[" * LONG, '"' * LONG,
            "\\" * LONG, "[x " * 100 + '" ' * LONG, "[ " + " " * LONG + "x", "{" + "a" * LONG + ":",
            '{"a":"' + "\\" * LONG, "[" + "null," * LONG + "null]", '["' * LONG, "1" * LONG, "[" + "1" * LONG + "]",
        ):
            for names in ("title\n1", "a.b"):
                for missing in ("empty", "stop"):
                    with self.subTest(text=text[:20], names=names, missing=missing):
                        try:
                            values = split_text({"names": names, "missing": missing}, text).values()
                            self.assertTrue(all(isinstance(value, str) for value in values))
                        except NanoodleError as error:
                            self.assertTrue(error.code)
                            self.assertLess(len(str(error)), 1000)
        # A pattern that starts over at every character takes minutes.
        self.assertLess(time.process_time() - since, 60)

    def test_a_name_of_the_languages_own_objects_reaches_nothing(self):
        for name in ("__proto__", "constructor", "__class__", "__len__", "items", "length", "a.__class__", "a.append",
                     "0.length"):
            with self.subTest(name):
                with self.assertRaises(NanoodleError) as caught:
                    split_text({"names": name}, '{"a":["x"]}')
                self.assertEqual(caught.exception.code, "invalid-input")
                self.assertEqual(split_text({"names": name, "missing": "empty"}, '{"a":["x"]}'), {name: ""})

    def test_a_workflow_lists_an_output_for_each_name_and_the_values_are_in_the_result(self):
        wf = Workflow.from_dict({
            "nodes": [{"id": "t", "type": "text", "fields": {"text": '{"a":{"b":"x"},"__proto__":"p"}'}},
                      {"id": "s.1", "type": "split", "name": "Parts",
                       "fields": {"names": "a.b\n__proto__\nc", "missing": "empty"}}],
            "links": [wire("t", "text", "s.1", "text")]})
        self.assertEqual(wf.outputs[0].ports, ["a.b", "__proto__", "c"])
        result = wf.run()
        self.assertEqual(result["Parts"], "x")
        self.assertEqual(list(result.nodes["s.1"].out.items()), [("a.b", "x"), ("__proto__", "p"), ("c", "")])

    def test_dots_in_ids_and_names_do_not_mix_up_two_wires(self):
        graph = {
            "nodes": [{"id": "t", "type": "text", "fields": {"text": '{"b":"1","a.b":"2"}'}},
                      {"id": "s", "type": "split", "fields": {"names": "a.b"}},
                      {"id": "s.a", "type": "split", "fields": {"names": "b"}},
                      {"id": "j", "type": "join", "fields": {"sep": ","}}],
            "links": [wire("t", "text", "s", "text"), wire("t", "text", "s.a", "text"),
                      wire("s", "a.b", "j", "a"), wire("s.a", "b", "j", "a")]}
        with self.assertRaises(NanoodleError) as caught:
            Workflow.from_dict(graph).run()
        self.assertEqual(caught.exception.code, "competing-input-wires")
        graph["links"][3]["to"]["port"] = "b"
        self.assertEqual(Workflow.from_dict(graph).run()["Join"], "2,1")


if __name__ == "__main__":
    unittest.main()
