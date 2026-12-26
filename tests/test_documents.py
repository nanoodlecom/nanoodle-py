"""Document input and the document port of an LLM: what the shared cases (interface/documents, provider/llm-document)
cannot show."""

import base64
import copy
import tempfile
import time
import unittest
from pathlib import Path

from nanoodle import MediaRef, NanoodleError, Workflow, estimate_graph_cost, media_from_file
from nanoodle.documents import check_document, document_text, store_document
from tests._util import MockedTest
from tests.harness import chat_response

GRAPH = {
    "nodes": [{"id": "d", "type": "dupload", "fields": {}},
              {"id": "n", "type": "llm", "name": "Out", "fields": {"model": "m", "prompt": "Sum up", "system": " "}}],
    "links": [{"from": {"node": "d", "port": "document"}, "to": {"node": "n", "port": "document"}}],
}


def stored(data, mime="text/plain", name="a.txt"):
    return "data:%s;name=%s;base64,%s" % (mime, name, base64.b64encode(data).decode())


class GivenDocumentsTest(MockedTest):
    def contents(self, value, graph=GRAPH):
        """What one run sends for this document."""
        self.mock.reset()
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("ok", cost_usd=0.01))
        self.wf_dict(graph).run({} if value is None else {"Document": value})
        return [request.json["messages"][-1]["content"] for request in self.mock.requests]

    def test_a_program_gives_a_document_as_a_file_with_its_name(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "a b é.txt")
            path.write_bytes(b"hi")
            self.assertEqual(media_from_file(path).name, "a b é.txt")
            for value in (path, media_from_file(path), media_from_file(str(path)),
                          {"data": b"hi", "name": "C:\\me\\a b é.txt", "mime": "text/plain"},
                          {"data": memoryview(b"hi"), "name": "a b é.txt"}):
                with self.subTest(type(value)):
                    self.assertEqual(self.contents(value), ["Sum up\n\na b é.txt:\nhi"])
        self.assertEqual(self.contents({"data": "aGk=", "mime": "text/markdown"}), ["Sum up\n\ndocument.md:\nhi"])

    def test_a_document_without_a_name_to_tell_its_kind_is_refused_and_the_message_says_how_to_give_one(self):
        for value, words in ((b"\1", "media_from_file"), ("hello", "media_from_file"), (5, "media_from_file"),
                             ({}, "media_from_file"), ({"url": "x"}, "media_from_file"),
                             (MediaRef("https://files.example/a.pdf", name="a.pdf"), "media_from_file"),
                             ({"data": b"\1"}, "Choose a PDF, .txt, .md or .csv file."),
                             ({"data": b"", "name": "a.txt"}, "This file is empty."),
                             ({"data": "", "name": "a.txt"}, "This file is empty."),
                             ({"data": "no base64!", "name": "a.txt"}, "base64"),
                             ({"data": 5, "name": "a.txt"}, "base64"),
                             (Path("/no/such/file.pdf"), "could not read")):
            with self.subTest(value), self.assertRaises(NanoodleError) as caught:
                self.contents(value)
            self.assertEqual(caught.exception.code, "invalid-input")
            self.assertIn(words, str(caught.exception))
            self.assertEqual(str(caught.exception).count("input Document: "), 1)
        self.assertEqual(self.mock.requests, [])

    def test_the_document_of_one_run_is_the_input_of_the_next(self):
        result = Workflow.from_dict({"nodes": GRAPH["nodes"][:1], "links": []}).run(
            {"Document": {"data": b"ID3 is a tag", "name": "a.txt"}})
        document = result["Document input"]
        self.assertEqual(document.bytes(), b"ID3 is a tag")
        self.assertEqual(document.mime, "text/plain", "it keeps its type")
        self.assertEqual(self.contents(document), ["Sum up\n\na.txt:\nID3 is a tag"])

    def test_the_callers_file_and_graph_stay_as_they_were(self):
        graph, given = copy.deepcopy(GRAPH), {"data": bytearray(b"\xe9"), "name": "a.txt"}
        self.assertEqual(self.contents(given, graph), ["Sum up\n\na.txt:\né"])
        self.assertEqual((graph, given), (GRAPH, {"data": bytearray(b"\xe9"), "name": "a.txt"}))

    def test_long_and_odd_saved_documents_hold_nothing_up(self):
        since = time.process_time()
        for url in ("data:" + " " * 3_000_000, "data:" + ";name=" * 500_000 + ",x",
                    "data:text/plain;name=" + "%20" * 1_000_000 + ";base64,aGk=",
                    "data:text/plain;name=" + "%" * 3_000_000 + ";base64,aGk=",
                    "data:text/plain;base64," + "=" * 3_000_000, "data:text/plain;base64," + " " * 3_000_000):
            graph = {**GRAPH, "nodes": [{"id": "d", "type": "dupload", "fields": {"document": url}}, GRAPH["nodes"][1]]}
            try:
                self.assertEqual(len(self.contents(None, graph)), 1)
            except NanoodleError as error:
                self.assertIn(error.code, ("invalid-input", "body-too-large"))
        self.assertLess(time.process_time() - since, 20)


class StoredDocumentsTest(unittest.TestCase):
    def test_a_text_file_is_read_whatever_program_wrote_it(self):
        words = "Grüße €5"
        for data in (words.encode(), b"\xef\xbb\xbf" + words.encode(), b"\xff\xfe" + words.encode("utf-16-le"),
                     b"\xfe\xff" + words.encode("utf-16-be"), words.encode("cp1252")):
            with self.subTest(data):
                url = store_document(data, "a.txt")
                self.assertEqual(document_text(url), words)
                self.assertEqual(url, stored(words.encode()))
        # Bytes that stand for nothing in Windows-1252.
        self.assertEqual(document_text(store_document(b"\x81\x8d\x80", "a.txt")), "\x81\x8d€")

    def test_what_is_no_document_is_refused(self):
        for data, name, mime in ((b"a", "a.docx", None), (b"a", "", None), (b"a", "txt.", "image/png"), (b"a\0", "a.txt", None),
                                 (b"no pdf", "a.pdf", None), (b" " * 1024 + b"%PDF-", "a.pdf", None), (b" \n\t", "a.md", None),
                                 (b"\xef\xbb\xbf", "a.csv", None),
                                 (b"\xff\xfea\x00b", "a.txt", None)):     # UTF-16 that ends in half a character
            with self.subTest(data[:9], name=name), self.assertRaises(NanoodleError) as caught:
                store_document(data, name, mime)
            self.assertEqual(caught.exception.code, "invalid-input")
        self.assertTrue(store_document(b" " * 1019 + b"%PDF-1.7", "a.pdf").startswith("data:application/pdf;name=a.pdf;"))

    def test_a_name_keeps_no_folder_no_control_character_and_100_characters(self):
        def name_of(name, mime="text/plain"):
            return store_document(b"x", name, mime).split(";")[1]
        self.assertEqual(name_of("/home/me\\a b.txt"), "name=a%20b.txt")
        self.assertEqual(name_of("a\r\n\u202e\ud800.txt"), "name=a.txt")
        self.assertEqual(name_of("😀" * 200), "name=" + "%F0%9F%98%80" * 100)
        self.assertEqual(name_of("!~*'();,#.txt"), "name=!~*'()%3B%2C%23.txt")
        self.assertEqual(name_of("folder/"), "name=")

    def test_a_wire_into_optional_decides_in_the_run_whether_an_empty_step_may_stay_empty(self):
        nodes = [{"id": "blank", "type": "text", "fields": {"text": " "}},
                 {"id": "answer", "type": "text", "fields": {"text": '{"optional": true}'}},
                 {"id": "split", "type": "split", "fields": {"names": "optional"}}]
        links = [{"from": {"node": a, "port": p}, "to": {"node": b, "port": q}} for a, p, b, q in (
            ("blank", "text", "d", "document"), ("answer", "text", "split", "text"), ("split", "optional", "d", "optional"))]
        for step in ({"type": "dupload", "fields": {}}, {"type": "dupload", "fields": {"locked": True}},
                     {"type": "upload", "fields": {"locked": True}}):
            graph = {"nodes": [*nodes, {"id": "d", **step}], "links": links[step["type"] == "upload":]}
            with self.subTest(step):
                self.assertEqual(Workflow.from_dict(graph, api_key="").run().outputs["d"], "")

    def test_a_damaged_document_is_never_paid_for(self):
        for url in ("", "https://files.example/a.txt", "data:text/plain", "data:text/plain,hi", "data:text/plain;base64,",
                    "data:text/plain;base64,a", "data:text/plain;base64,aGk*", "data:text/plain;base64,aG=k",
                    "data:text/plain;base64,aGk==", "data:image/png;base64,aGk=", "data:;base64,aGk=", "data:text/plain;base64;x,aGk="):
            with self.subTest(url), self.assertRaises(NanoodleError) as caught:
                check_document(url)
            self.assertEqual(caught.exception.code, "invalid-input")
        for url in ("data:text/plain;base64,aGk", "DATA:TEXT/PLAIN;NAME=%ff;BASE64, aG k=\n"):
            check_document(url)
            self.assertEqual(document_text(url), "hi")

    def test_an_llm_with_a_document_has_no_sure_price(self):
        catalog = {"chat": [{"id": "m", "pricing": {"prompt": 1, "completion": 2}, "capabilities": {"pdf_upload": True}}]}

        def guesses(graph):
            return " ".join(estimate_graph_cost(graph, catalog).items[0].get("guesses", ()))
        self.assertIn("a document is billed by its length", guesses(GRAPH))
        self.assertNotIn("billed by its length", guesses({**GRAPH, "links": []}))


if __name__ == "__main__":
    unittest.main()
