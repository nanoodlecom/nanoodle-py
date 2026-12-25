"""The texts of a request are those that nanoodle-js sends: white space as its trim() knows it, an empty default below a
wire that brings nothing, no half characters in a form."""

import json
import time
import unittest

from nanoodle import NanoodleError, Workflow
from nanoodle.endpoint import endpoint_resolve_target
from nanoodle.graph import Node
from nanoodle.transport import HttpResponse

WAV = "data:audio/wav;base64,UklGRgAAAABXQVZF"
STEPS = {"decide": ({"mode": "yesno", "question": "Is it a cat?"}, "text"), "tvideo": ({}, "prompt"),
         "model3d": ({"model": "tripo3d/h3.1"}, "prompt"), "endpoint": ({"url": "http://127.0.0.1:1/x", "mode": "chat"}, "prompt")}


def sent(nodes, links=(), settings=None):
    """The body of the first paid request of a run. None when there is none."""
    bodies = []

    def http(method, url, headers=None, body=None, timeout=None):
        if method == "POST":
            bodies.append(body)
        return HttpResponse(400, {}, b"{}")
    ends = [[dict(zip(("node", "port"), end.split("."))) for end in link] for link in links]
    graph = {"nodes": nodes, "links": [{"from": start, "to": end} for start, end in ends]}
    try:
        Workflow.from_dict(graph, api_key="k", http=http).run(settings=settings)
    except NanoodleError:
        pass
    return bodies[0] if bodies else None


class RequestTextTest(unittest.TestCase):
    def test_white_space_is_what_javascript_takes_for_it(self):
        for text, reads in (("\u0085hi\u001c", "\u0085hi\u001c"), ("\ufeff hi\ufeff", "hi")):
            for ntype, (fields, port) in STEPS.items():
                with self.subTest(ntype=ntype, text=text):
                    body = sent([{"id": "t", "type": "text", "fields": {"text": text}},
                                 {"id": "n", "type": ntype, "fields": {"model": "m", **fields}}], [("t.text", "n." + port)])
                    self.assertIn(json.dumps(reads), json.dumps(json.loads(body)))

    def test_half_a_character_goes_into_a_form_as_the_replacement_character(self):
        body = sent([{"id": "a", "type": "aupload", "fields": {"audio": WAV}},
                     {"id": "n", "type": "transcribe", "fields": {"model": "m", "language": "x\udc00"}}],
                    [("a.audio", "n.audio")])
        self.assertIn("\r\n\r\nx\ufffd\r\n".encode(), body)

    def test_a_saved_space_below_a_quiet_wire_is_read_as_without_the_wire(self):
        nodes = [{"id": "t", "type": "text", "fields": {"text": "", "optional": True}},
                 {"id": "n", "type": "llm", "fields": {"model": "m", "prompt": "p", "system": " "}}]
        for links in ([], [("t.text", "n.system")]):
            with self.subTest(links=links):
                self.assertEqual(json.loads(sent(nodes, links))["messages"], [{"role": "user", "content": "p"}])

    def test_a_number_for_a_setting_is_sent_as_its_text_is(self):
        for ntype, field in (("tvideo", "duration"), ("image", "size"), ("llm", "temperature")):
            with self.subTest(ntype=ntype):
                step = {"id": "n", "type": ntype, "fields": {"model": "m", "prompt": "p"}}
                number, text = (json.loads(sent([step], settings={"n." + field: value})) for value in (1.5, "1.5"))
                self.assertEqual(number, text)
                self.assertEqual(number[field], 1.5 if ntype == "llm" else "1.5")

    def test_a_long_text_for_the_address_of_an_endpoint_is_read_at_once(self):
        node, since = Node("n", "endpoint", {"url": "http://127.0.0.1:1/x"}), time.process_time()
        for part in (" ", " (", "(", ") (", "https://"):
            endpoint_resolve_target(node, {"mode": "chat:x" + part * 100_000 + "x)"})
        self.assertLess(time.process_time() - since, 5)
        self.assertEqual(endpoint_resolve_target(node, {"url": "image: /post (the default)"}),
                         {"url": "http://127.0.0.1:1/post", "mode": "image"})


if __name__ == "__main__":
    unittest.main()
