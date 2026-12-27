"""The files of a finished 3D job beyond what the shared cases (jobs/model3d-unnamed-files) show: every kind of file,
how much of one is read, and which are lost. Twin of nanoodle-js tests/result-files.test.mjs."""

import json
import unittest
import warnings

from nanoodle import NanoodleError
from nanoodle.engine import Engine
from nanoodle.graph import Node
from nanoodle.job_files import model3d_status_url
from nanoodle.model3d_result import Model3dResult, with_kinds
from nanoodle.result_files import ResultFiles, kind_of_bytes
from nanoodle.transport import HttpResponse

LINK = "https://files.example/1"


def run_job(output, files=(), model="maker", returns=("3d", "json")):
    """One 3D step: (its outputs or its error, {url of a lost file: what it is called}). ``files``: link -> answer."""
    def http(method, url, headers=None, body=None, timeout=None):
        if url in files:
            return files[url]
        answer = {"runId": "r1"} if method == "POST" else {"data": {"status": "COMPLETED", "output": output}}
        return HttpResponse(200, {"content-type": "application/json"}, json.dumps(answer).encode())
    engine = Engine("k", "https://nano-gpt.com", http, poll_intervals={"model3d": 0.001})
    engine.catalog = {"model3d": [{"id": model, "architecture": {"input_modalities": ["text"],
                                                                 "output_modalities": list(returns)}}]}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            out = engine.run_node(Node("n", "model3d", {"model": model, "prompt": "a cup"}), {}, lambda *a: None)
        except NanoodleError as error:
            out = error
    return out, {notice["url"]: notice["message"].split(" left out: ")[0] for notice in engine.notices}


class KindTest(unittest.TestCase):
    def test_a_file_tells_its_kind_by_its_type_else_by_its_first_bytes(self):
        for start, mime, kind in (
                (b"\0\0\0\x1cftypavif", "image/avif", "image"), (b"\0\0\0\x1cftypisom", "", "video"),
                (b"RIFF\0\0\0\0WAVE", "", "audio"), (b"glTF\x02\0\0\0", "application/octet-stream", "model3d"),
                (b"glTF\x02\0\0\0", "text/plain", "model3d"), (b'{"asset":{"version":"2.0"}}', "application/json", "model3d"),
                (b'{"printable":true}', "application/json", "text"), (b'{"printable":true}', "", "text"),
                (b"PK\x03\x04\0\0model.obj", "application/zip", "model3d"),
                (b"solid cube\nfacet normal 0 0 1", "", "model3d"), (b"No problems found.", "", "text"),
                (b"\x01\x02\0\x03", "", "file")):
            with self.subTest(start=start, mime=mime):
                self.assertEqual(kind_of_bytes(start, mime), kind)

    def test_a_finished_job_of_which_only_sound_is_left_has_no_usable_result(self):
        result = Model3dResult("", [{"label": "Result", "url": LINK, "kind": "file"}], "")
        with self.assertRaises(NanoodleError) as ctx:
            with_kinds(result, lambda link, **options: "audio")
        self.assertEqual(ctx.exception.code, "empty-result")
        self.assertEqual(with_kinds(result, lambda link, **options: "").assets[0]["kind"], "model3d")


class ReadTest(unittest.TestCase):
    def test_a_link_that_only_a_browser_can_read_is_a_result_too(self):
        files = self.files(None)
        self.assertEqual(files.collect("https:/files.example\\a.png"), "https:/files.example\\a.png")
        for link in ("https://", "ftp://files.example/a.png"):
            with self.assertRaises(NanoodleError):
                files.collect(link)

    def files(self, answer):
        engine = Engine("k", "https://nano-gpt.com", lambda *a, **k: answer)
        self.addCleanup(engine.cancel)
        files = ResultFiles(engine, Node("n", "model3d", {}))
        engine.note_run_id(Node("n", "model3d", {}), "r1")
        return files

    def test_a_web_page_is_no_file_and_it_is_lost(self):
        files = self.files(HttpResponse(200, {"content-type": "text/html"}, b"<html>"))
        self.assertEqual(files.kind_of(LINK), "")
        [(link, error)] = files.errors()
        self.assertEqual((link, error.code, error.url), (LINK, "download", LINK))
        self.assertRegex(str(error), "NanoGPT job r1$")

    def test_a_report_is_text_without_its_mark_and_nothing_else(self):
        self.assertEqual(self.files(HttpResponse(200, {}, "\ufeffd\u2019accord".encode())).read(LINK), "d\u2019accord")
        with self.assertRaisesRegex(NanoodleError, "the report is not text"):
            self.files(HttpResponse(200, {"content-type": "text/plain"}, b"a\0b")).read(LINK)

    def test_a_report_with_several_fields_is_json_to_read(self):
        report = {"holes": 0, "closed": True, "notes": None, "sizes": [1.0, 2.5, None], "more": {}}
        out, lost = run_job({"data": report})
        self.assertEqual(lost, {})
        self.assertEqual(out["text"], '{\n  "holes": 0,\n  "closed": true,\n  "notes": null,\n  "sizes": [\n    1,\n'
                                      '    2.5,\n    null\n  ],\n  "more": {}\n}')

    def test_every_lost_output_is_named_once_and_the_rest_is_kept(self):
        def asset(label, name):
            return {"label": label, "url": "https://files.example/" + name}
        gone = HttpResponse(404, {}, b"gone")
        files = {"https://nano-gpt.com/v1/media/content?id=mask": gone, "https://files.example/report": gone,
                 "https://files.example/what": gone}
        out, lost = run_job({"model3d_assets": [
            asset("GLB", "a.glb"), {"label": "mask", "url": "https://nano-gpt.com/v1/media/content?id=mask", "contentType": "image/png"},
            {**asset("notes", "report"), "contentType": "application/json"}, asset("what", "what")]}, files)
        self.assertEqual(out["model"].url, "https://files.example/a.glb")
        self.assertFalse(out.keys() & {"mask", "text"})
        self.assertEqual(lost, {"https://nano-gpt.com/v1/media/content?id=mask": "mask",
                                "https://files.example/report": "text", "https://files.example/what": "one of the files"})

    def test_a_job_of_which_everything_is_lost_has_failed(self):
        error, lost = run_job({"model3d_assets": [{"label": "notes", "url": LINK, "contentType": "application/json"}]},
                              {LINK: HttpResponse(404, {}, b"gone")})
        self.assertEqual((error.code, error.url, lost), ("download", LINK, {}))
        self.assertIn("NanoGPT job r1", str(error))

    def test_what_is_no_link_is_named_as_it_came(self):
        for came, named in (("files/what.glb", "files/what.glb"), ("/api/what.glb", "https://nano-gpt.com/api/what.glb")):
            self.assertEqual(run_job({"kind": "3d", "model_url": came})[0].url, named)


class IdolTest(unittest.TestCase):
    """This model puts a preview where others put the result, and its splat beside it."""

    def test_the_splat_is_the_result_and_without_one_the_paid_preview(self):
        output = {"kind": "3d", "format": "glb", "model_url": "https://cdn.example/preview.glb",
                  "model_mesh": {"url": "https://cdn.example/output.ply"}}
        self.assertEqual(model3d_status_url({"output": output}, "speridlabs/idol"), "https://cdn.example/output.ply")
        self.assertEqual(model3d_status_url({"output": output}, "other"), "https://cdn.example/preview.glb")

        def run():
            return run_job(output, model="speridlabs/idol", returns=("3d",))[0]
        self.assertEqual(run()["model"].url, "https://cdn.example/output.ply")
        del output["model_mesh"]
        self.assertEqual(run()["model"].url, "https://cdn.example/preview.glb")
        del output["model_url"]
        self.assertIn("no model url", str(run()))


if __name__ == "__main__":
    unittest.main()
