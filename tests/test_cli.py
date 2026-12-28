"""CLI: python -m nanoodle run|inspect — flags, --json shape, media saving,
@file inputs, error exit codes. All against the mock harness."""

import base64
import contextlib
import io
import json
import os
import shutil
import struct
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path

from tests import fixture
from tests._util import MockedTest
from tests.harness import chat_response, image_response

from nanoodle.__main__ import main

PNG_B64 = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
           "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class FrameFilesTest(unittest.TestCase):
    def test_inspect_distinguishes_a_time_gap_from_an_explicit_frame_stride(self):
        for stride in (None, "1", "60"):
            with self.subTest(stride=stride), tempfile.TemporaryDirectory() as folder:
                fields = {"frames": "4", "gap": "2.5", "dir": "start"}
                if stride is not None:
                    fields["stride"] = stride
                graph = {"nodes": [
                    {"id": "take", "type": "vupload", "fields": {}},
                    {"id": "frames", "type": "vframes", "fields": fields},
                ], "links": [{"from": {"node": "take", "port": "video"},
                              "to": {"node": "frames", "port": "video"}}]}
                path = Path(folder) / "g.json"
                path.write_text(json.dumps(graph))
                code, out, err = run_cli(["inspect", str(path)])
                self.assertEqual(code, 0, err)
                self.assertRegex(out, r"frames\.gap\s+kind=number\s+current='2\.5'")
                line = next(s for s in out.splitlines() if s.strip().startswith("frames.stride "))
                if stride is None:
                    self.assertNotIn("current=", line)
                else:
                    self.assertIn("current='%s'" % stride, line)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_saves_every_actual_frame_and_reserves_primary_names(self):
        graph = {"nodes": [
            {"id": "clip", "type": "vupload", "fields": {}},
            {"id": "stills", "type": "vframes", "name": "Look",
             "fields": {"frames": 1, "dir": "start", "gap": 0.25}},
            {"id": "cover", "type": "vframes", "name": "Look_frame2", "fields": {"frames": 1}},
        ], "links": [{"from": {"node": "clip", "port": "video"}, "to": {"node": node, "port": "video"}}
                     for node in ("stills", "cover")]}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "g.json"
            path.write_text(json.dumps(graph))
            code, out, err = run_cli(["run", str(path), "--input", "clip.video=@" + fixture("media/clipA.mp4"),
                                      "--set", "stills.frames=4", "--out", d, "--json", "--save-step", "stills"])
            self.assertEqual(code, 0, err)
            summary = json.loads(out)
            self.assertEqual(summary["costUsd"], 0)
            files = summary["frameFiles"]["Look"]
            self.assertEqual(list(summary["stepFiles"]["stills"].values()), files)
            primary = summary["outputs"]["Look"]["file"]
            other = summary["outputs"]["Look_frame2"]["file"]
            self.assertEqual(primary, str(Path(d) / "Look.jpg"))
            self.assertEqual(other, str(Path(d) / "Look_frame2.jpg"))
            self.assertEqual(files[0], primary)
            self.assertEqual(len(files), 4)
            self.assertEqual(len(set(files + [other])), 5)
            for name in files + [other]:
                self.assertTrue(Path(name).read_bytes().startswith(b"\xff\xd8"))


class SpriteFilesTest(unittest.TestCase):
    def test_poster_and_optional_movie(self):
        from PIL import Image

        sheet = Path(fixture("media/sprite-sequence.apng"))
        graph = {
            "nodes": [
                {"id": "source", "type": "upload", "fields": {}},
                {"id": "render", "type": "sprite-stack-render", "name": "Walk", "fields": {"turntable": False}},
            ],
            "links": [{"from": {"node": "source", "port": "image"}, "to": {"node": "render", "port": "sheet"}}],
        }
        with tempfile.TemporaryDirectory() as d:
            path, still = Path(d) / "sprite.json", Path(d) / "still.png"
            path.write_text(json.dumps(graph))
            with Image.open(sheet) as image:
                image.save(still)
            args = ["run", str(path), "--input", "source.image=@" + str(sheet)]
            code, out, err = run_cli(args + ["--json"])
            self.assertEqual(code, 0, err)
            inline = json.loads(out)["extraOutputs"]["render"]["video"]
            self.assertEqual(inline["mime"], "video/mp4")
            self.assertIsNone(inline["file"])
            movie = base64.b64decode(inline["url"].split(",", 1)[1])
            self.assertEqual(movie[4:8], b"ftyp")

            code, out, err = run_cli(args + ["--out", d, "--json", "--save-step", "render"])
            self.assertEqual(code, 0, err)
            summary = json.loads(out)
            self.assertEqual(summary["costUsd"], 0)
            poster = str(Path(d) / "Walk.png")
            self.assertEqual(summary["outputs"]["Walk"]["file"], poster)
            self.assertEqual(Path(poster).read_bytes()[1:4], b"PNG")
            video = summary["extraOutputs"]["render"]["video"]
            self.assertEqual(summary["stepFiles"]["render"], {"image": poster, "video": video["file"]})
            self.assertEqual(video, {"url": None, "mime": "video/mp4", "file": str(Path(d) / "Walk_video.mp4")})
            self.assertEqual(Path(video["file"]).read_bytes(), movie)

            # Later runs into the same folder keep the earlier files (Walk_2.png).
            code, out, err = run_cli(args + ["--out", d])
            self.assertEqual(code, 0, err)
            self.assertIn("render.video: " + str(Path(d) / "Walk_video_2.mp4"), out)
            self.assertEqual(Path(video["file"]).read_bytes(), movie)
            code, out, err = run_cli(["run", str(path), "--input", "source.image=@" + str(still),
                                      "--out", d, "--json"])
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["outputs"]["Walk"]["file"], str(Path(d) / "Walk_3.png"))
            self.assertNotIn("extraOutputs", json.loads(out))

    def test_at_file_slices_gltf_and_binary_ply_and_preserves_upload_extension(self):
        graph = json.loads(Path(fixture("sprite-stack.json")).read_text())
        ply = base64.b64decode(graph["nodes"][0]["fields"]["model"].partition(",")[2])
        graph["nodes"][0]["fields"] = {}
        graph["nodes"][2]["fields"]["turntable"] = False

        # Unpack the fixture GLB into a self-contained JSON glTF with its original animation.
        glb = Path(fixture("media/sprite-knight.glb")).read_bytes()
        size = struct.unpack_from("<I", glb, 12)[0]
        model = json.loads(glb[20:20 + size])
        model["buffers"][0]["uri"] = "data:application/octet-stream;base64," + base64.b64encode(glb[28 + size:]).decode()
        gltf = json.dumps(model).encode()

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            saved = root / "graph.json"
            for name, data, mime in (("knight.GLTF", gltf, "model/gltf+json"), ("cloud.PLY", ply, "model/ply")):
                with self.subTest(name=name):
                    mesh = root / name
                    mesh.write_bytes(data)
                    graph["nodes"][1]["fields"]["frames"] = 2 if name.endswith("GLTF") else 1
                    saved.write_text(json.dumps(graph))
                    code, out, err = run_cli(["run", str(saved), "--input", "m.model=@" + str(mesh), "--json"])
                    self.assertEqual(code, 0, err or out)
                    self.assertEqual(json.loads(out)["nodes"]["r"]["status"], "done")

                    saved.write_text(json.dumps({"nodes": [dict(graph["nodes"][0], name="Model")]}))
                    code, out, err = run_cli(["run", str(saved), "--input", "m.model=@" + str(mesh),
                                              "--out", d, "--json"])
                    self.assertEqual(code, 0, err or out)
                    self.assertEqual((root / ("Model" + mesh.suffix.lower())).read_bytes(), data)
                    self.assertEqual(json.loads(out)["outputs"]["Model"]["mime"], mime)

    def test_at_file_reads_sprite_palettes_and_animated_sheet(self):
        from nanoodle.sprite_codecs import encode_png
        from tests.test_sprite_bmp import icon

        graph = json.loads(Path(fixture("sprite-stack.json")).read_text())
        graph["nodes"].append({"id": "p", "type": "upload", "fields": {}})
        graph["nodes"][1]["fields"]["palette"] = 2
        graph["nodes"][2]["fields"]["turntable"] = False
        graph["links"].append({"from": {"node": "p", "port": "image"},
                               "to": {"node": "s", "port": "paletteImage"}})
        ico = icon([(1, 1, 32, encode_png(1, 1, bytes((235, 77, 41, 255))))])
        cur = b"\0\0\x02\0" + ico[4:]
        avif = Path(fixture("media/sprite-alpha.avif")).read_bytes()

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            saved = root / "graph.json"
            saved.write_text(json.dumps(graph))
            for name, data in (("palette.AVIF", avif), ("palette.ico", ico), ("palette.cur", cur)):
                with self.subTest(name=name):
                    path = root / name
                    path.write_bytes(data)
                    code, out, err = run_cli(["run", str(saved), "--input", "p.image=@" + str(path), "--json"])
                    self.assertEqual(code, 0, err or out)
                    self.assertEqual(json.loads(out)["nodes"]["s"]["status"], "done")

            saved.write_text(json.dumps({
                "nodes": [graph["nodes"][-1], graph["nodes"][2]],
                "links": [{"from": {"node": "p", "port": "image"}, "to": {"node": "r", "port": "sheet"}}],
            }))
            code, out, err = run_cli(["run", str(saved), "--input",
                                      "p.image=@" + fixture("media/sprite-sequence.apng"), "--json"])
            self.assertEqual(code, 0, err or out)
            self.assertEqual(json.loads(out)["nodes"]["r"]["status"], "done")



class InspectTest(unittest.TestCase):
    def test_inspect_prints_inputs_outputs_settings_nodes(self):
        code, out, err = run_cli(["inspect", fixture("starter-graph.json")])
        self.assertEqual(code, 0)
        self.assertIn("Inputs:", out)
        self.assertIn("Text", out)
        self.assertIn("System prompt", out)
        self.assertIn("Outputs:", out)
        self.assertIn("Image", out)
        self.assertIn("Settings:", out)
        self.assertIn("n2.model", out)
        self.assertIn("Nodes:", out)
        self.assertIn("n3", out)


class VideoModelsTest(MockedTest):
    def test_video_settings_use_model_wire_names_without_fetching_a_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            graph = Path(tmp) / "graph.json"
            models = Path(tmp) / "video-models.json"
            fields = {"model": "film", "prompt": "fish", "duration": "5", "aspect": "16:9", "resolution": "480p"}
            graph.write_text(json.dumps({"nodes": [{"id": "shot", "type": "tvideo", "fields": fields}], "links": []}))
            args = ["run", str(graph), "--api-key", "test", "--base-url", self.mock.base_url,
                    "--video-models", str(models), "--json"]
            for wrong in ("private contents", '{"data":[]}', '[{"id":"film"}]'):
                models.write_text(wrong)
                code, out, err = run_cli(args)
                self.assertEqual(code, 1)
                self.assertIn("--video-models", str(json.loads(out)["errors"]))
                self.assertNotIn("private contents", out + err)
                self.assertFalse(self.mock.requests_to("/api/generate-video"))
            params = {"resolution": {}, "seconds": {}, "orientation": {}}
            models.write_text(json.dumps({"data": [{"id": "film", "supported_parameters": {"parameters": params}}]}))
            self.mock.script("POST", "/api/generate-video", {"status": 400, "json": {"error": "test stop"}})
            run_cli(args)
            calls = self.mock.requests_to("/api/generate-video")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0].json, {"model": "film", "prompt": "fish", "resolution": "480p",
                                              "seconds": "5", "orientation": "16:9"})


class EnvFileTest(MockedTest):
    def _write_env(self, d, body):
        path = os.path.join(d, ".env")
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        return path

    def test_run_reads_key_from_env_file(self):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("a vivid prompt"))
        self.mock.script("POST", "/v1/images/generations", image_response(b64_list=[PNG_B64]))
        with tempfile.TemporaryDirectory() as d:
            env_path = self._write_env(d, "# comment\nNANOGPT_API_KEY=key-from-file\n")
            with unittest.mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("NANOGPT_API_KEY", None)
                code, _, _ = run_cli(["run", fixture("starter-graph.json"),
                                      "--base-url", self.mock.base_url,
                                      "--env-file", env_path,
                                      "--input", "Text=x", "--json"])
        self.assertEqual(code, 0)
        chat = self.mock.requests_to("/api/v1/chat/completions")[0]
        self.assertEqual(chat.headers.get("authorization"), "Bearer key-from-file")

    def test_env_file_wins_over_the_environment_and_says_so(self):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("a vivid prompt"))
        self.mock.script("POST", "/v1/images/generations", image_response(b64_list=[PNG_B64]))
        with tempfile.TemporaryDirectory() as d:
            env_path = self._write_env(d, 'NANOGPT_API_KEY="file-key"\n')
            with unittest.mock.patch.dict(os.environ, {"NANOGPT_API_KEY": "env-key"}):
                code, out, err = run_cli(["run", fixture("starter-graph.json"),
                                          "--base-url", self.mock.base_url,
                                          "--env-file", env_path,
                                          "--input", "Text=x", "--json"])
        self.assertEqual(code, 0)
        chat = self.mock.requests_to("/api/v1/chat/completions")[0]
        self.assertEqual(chat.headers.get("authorization"), "Bearer file-key")
        self.assertIn("warning: using the key from", err)
        self.assertNotRegex(out + err, "file-key|env-key")

    def test_missing_env_file_exits_1_before_any_call(self):
        code, _, err = run_cli(["run", fixture("starter-graph.json"),
                                "--base-url", self.mock.base_url,
                                "--env-file", "/nonexistent/.env",
                                "--input", "Text=x"])
        self.assertEqual(code, 1)
        self.assertIn("env-file", err)
        self.assertEqual(self.mock.requests, [])

    def test_inspect_accepts_env_file(self):
        with tempfile.TemporaryDirectory() as d:
            env_path = self._write_env(d, "export NANOGPT_API_KEY=inspect-key\n")
            with unittest.mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("NANOGPT_API_KEY", None)
                code, out, _ = run_cli(["inspect", fixture("starter-graph.json"),
                                        "--env-file", env_path])
                self.assertEqual(os.environ.get("NANOGPT_API_KEY"), "inspect-key")
        self.assertEqual(code, 0)
        self.assertIn("Inputs:", out)


class RunCliTest(MockedTest):
    def setUp(self):
        super().setUp()
        # A plain run saves media under ./noodle-out. Keep that out of the checkout.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)

    def _script_ok(self):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("a vivid prompt"))
        self.mock.script("POST", "/v1/images/generations", image_response(b64_list=[PNG_B64]))

    def _argv(self, *extra):
        return ["run", fixture("starter-graph.json"),
                "--api-key", "cli-key", "--base-url", self.mock.base_url] + list(extra)

    def test_save_step_keeps_only_the_requested_draft_and_reuses_final_media(self):
        self._script_ok()
        with tempfile.TemporaryDirectory() as d:
            code, out, err = run_cli(self._argv("--out", d, "--save-step", "n2",
                                               "--save-step", "n3", "--save-step", "n2", "--json"))
            self.assertEqual(code, 0, err)
            result = json.loads(out)
            self.assertEqual(len(self.mock.requests), 2)
            self.assertEqual(list(result["outputs"]), ["Image"])
            draft = Path(d) / "step-n2.txt"
            self.assertEqual(result["stepFiles"], {"n2": {"text": str(draft)},
                                                   "n3": {"image": result["outputs"]["Image"]["file"]}})
            self.assertEqual(draft.read_text(), "a vivid prompt")
            self.assertEqual(Path(result["stepFiles"]["n3"]["image"]).read_bytes(), base64.b64decode(PNG_B64))

    def test_save_step_validates_id_and_directory_before_billing(self):
        with tempfile.TemporaryDirectory() as d:
            taken = Path(d) / "taken"
            taken.write_text("unchanged")
            for key, path, expected in [("n99", d, "n99"), ("n2", taken, "taken")]:
                code, out, _ = run_cli(self._argv("--out", str(path), "--save-step", key, "--json"))
                self.assertEqual(code, 1)
                result = json.loads(out)
                self.assertEqual(result["costUsd"], 0)
                self.assertIn(expected, result["errors"][0]["message"])
                self.assertEqual(result["nodes"], {})
            self.assertEqual(self.mock.requests, [])

    def test_save_step_recovers_completed_draft_before_failure(self):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("an unfinished trip"))
        self.mock.script("POST", "/v1/images/generations", {"status": 400, "json": {"error": "invalid drawing"}})
        with tempfile.TemporaryDirectory() as d:
            code, out, err = run_cli(self._argv("--out", d, "--save-step", "n2", "--save-step", "n3"))
            self.assertEqual(code, 1)
            self.assertIn("invalid drawing", err)
            self.assertIn("step-n2.txt", out)
            self.assertEqual((Path(d) / "step-n2.txt").read_text(), "an unfinished trip")
            self.assertEqual(len(self.mock.requests), 2)

    def test_save_step_keeps_picture_reviewed_by_vision_and_reports_failed_download(self):
        graph = {"nodes": [
            {"id": "paint", "type": "image", "fields": {"model": "fixture", "prompt": "a lighthouse"}},
            {"id": "review", "type": "vision", "name": "Notes",
             "fields": {"model": "fixture", "prompt": "What do you see?"}},
        ], "links": [{"from": {"node": "paint", "port": "image"}, "to": {"node": "review", "port": "image"}}]}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "review.json"
            path.write_text(json.dumps(graph))
            for missing in (False, True):
                asset = self.mock.base_url + "/picture?sig=private-fixture"
                self.mock.script("POST", "/v1/images/generations", image_response(urls=[asset], cost=0.02))
                self.mock.script("POST", "/api/v1/chat/completions", chat_response("the light is on"))
                self.mock.script("GET", "/picture", {"status": 404} if missing else {
                    "headers": {"content-type": "image/png"}, "body": base64.b64decode(PNG_B64),
                })
                code, out, err = run_cli(["run", str(path), "--out", d, "--save-step", "paint", "--json",
                                          "--base-url", self.mock.base_url, "--api-key", "fixture"])
                self.assertEqual(code, int(missing), err)
                result = json.loads(out)
                self.assertEqual(result["outputs"], {"Notes": "the light is on"})
                self.assertNotIn("private-fixture", err)      # logs must not hold a signed link
                image = result["stepFiles"]["paint"]["image"]
                if missing:
                    self.assertIsNone(image)
                    self.assertEqual(result["errors"][0]["node_id"], "paint")
                    self.assertEqual(result["errors"][0]["code"], "output-save-failed")
                    self.assertEqual(result["errors"][0]["url"], asset, "the paid picture can still be fetched")
                    self.assertNotIn("private-fixture", result["errors"][0]["message"])
                else:
                    self.assertEqual(image, str(Path(d) / "step-paint.png"))
                    self.assertEqual(Path(image).read_bytes(), base64.b64decode(PNG_B64))
            self.assertEqual(len(self.mock.requests), 6)

    def test_save_step_keeps_gate_answer_and_skips_unrun_step(self):
        from tests.test_decide import decision, gate_graph
        self.mock.script("POST", "/api/v1/decisions", decision({"type": "noul", "noul": 0.1}, 0.000001))
        with tempfile.TemporaryDirectory() as d:
            graph = Path(d) / "gate.json"
            graph.write_text(json.dumps(gate_graph()))
            code, out, err = run_cli(["run", str(graph), "--out", d, "--save-step", "g", "--save-step", "l",
                                      "--json", "--base-url", self.mock.base_url, "--api-key", "fixture"])
            self.assertEqual(code, 0, err)
            result = json.loads(out)
            self.assertEqual(result["nodes"]["l"]["status"], "skipped")
            self.assertEqual(list(result["stepFiles"]), ["g"])
            self.assertEqual(Path(result["stepFiles"]["g"]["text"]).read_text(), "no")
            self.assertEqual(len(self.mock.requests), 1)

    def test_save_step_keeps_parallel_requests_in_one_run(self):
        self.mock.script("POST", "/api/v1/chat/completions",
                         dict(chat_response("finished"), barrier=threading.Barrier(2)))
        with tempfile.TemporaryDirectory() as d:
            code, out, err = run_cli(["run", fixture("parallel-lanes.json"), "--json", "--out", d,
                                      "--save-step", "n3", "--save-step", "n2",
                                      "--base-url", self.mock.base_url, "--api-key", "fixture"])
            self.assertEqual(code, 0, err)
            result = json.loads(out)
            self.assertEqual(result["outputs"], {"Lane A": "finished", "Lane B": "finished"})
            for key in ("n2", "n3"):
                self.assertEqual(Path(result["stepFiles"][key]["text"]).read_text(), "finished")
            self.assertEqual(len(self.mock.requests), 2)
            self.assertEqual(self.mock.max_concurrent, 2)

    def test_save_step_distinct_safe_paths_and_no_overwrite(self):
        ids = ["A B", "a_B", "../draft", "__proto__", "constructor"]
        graph = {"nodes": [
            {"id": key, "type": "text", "name": f"Note {i}", "fields": {"text": f"word {i}"}}
            for i, key in enumerate(ids)
        ]}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "test.json"
            path.write_text(json.dumps(graph))
            previous = Path(d) / "step-A_B.txt"
            previous.write_text("precious")
            flags = [arg for key in ids for arg in ("--save-step", key)]
            code, out, err = run_cli(["run", str(path), "--out", d, "--json"] + flags)
            self.assertEqual(code, 0, err)
            paths = [Path(json.loads(out)["stepFiles"][key]["text"]) for key in ids]
            self.assertEqual(len({p.name.lower() for p in paths}), len(ids))
            self.assertEqual(previous.read_text(), "precious")
            for i, p in enumerate(paths):
                self.assertEqual(p.parent, Path(d))
                self.assertEqual(p.read_text(), f"word {i}")

    def test_conversion_guide_saves_the_returned_svg_intact(self):
        doc = Path(__file__).parents[1] / "docs" / "vector-and-video-workflows.md"
        text = doc.read_text(encoding="utf-8")
        graph = text.split("```json\n")[1].split("\n```")[0]
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><circle r="2"/></svg>'
        self.mock.script("POST", "/v1/images/generations",
                         image_response(b64_list=[base64.b64encode(svg).decode()]))
        with tempfile.TemporaryDirectory() as folder, contextlib.chdir(folder):
            Path("trace.json").write_text(graph, encoding="utf-8")
            Path("sticker.png").write_bytes(base64.b64decode(PNG_B64))
            args = ["run", "trace.json", "--input", "Source=@sticker.png", "--out", "./traced"]
            self.assertIn("python -m nanoodle " + " ".join(args), text)
            code, output, errors = run_cli(args + [
                "--api-key", "test-key", "--base-url", self.mock.base_url])
            self.assertEqual(code, 0, errors)
            self.assertEqual(len(self.mock.requests), 1)
            body = self.mock.requests[0].json
            self.assertEqual(body["model"], "ideogram/vector")
            self.assertEqual(body["vector_operation"], "convert")
            self.assertEqual(body["imageDataUrl"], "data:image/png;base64," + PNG_B64)
            self.assertNotIn("prompt", body)
            self.assertIn("Vector.svg", output)
            self.assertEqual(Path("traced/Vector.svg").read_bytes(), svg)

    def test_run_json_output_shape(self):
        self._script_ok()
        code, out, err = run_cli(self._argv("--input", "Text=hello", "--json"))
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertTrue(payload["outputs"]["Image"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(payload["nodes"]["n3"]["status"], "done")
        self.assertEqual(payload["errors"], [])
        chat = self.mock.requests_to("/api/v1/chat/completions")[0]
        self.assertEqual(chat.json["messages"][1]["content"], "hello")
        self.assertEqual(chat.headers.get("authorization"), "Bearer cli-key")

    def test_cycle_failure_preserves_json_diagnostic(self):
        code, out, err = run_cli(["run", fixture("cycle.json"), "--json"])
        self.assertEqual(code, 1)
        report = json.loads(out)
        self.assertEqual(report["nodes"], {})
        self.assertEqual(report["outputs"], {})
        self.assertEqual(report["costUsd"], 0.0)
        message = report["errors"][0]["message"]
        self.assertIn("cycle involving", message)
        self.assertIn("n1", message)
        self.assertIn("n2", message)
        self.assertIn(message, err)
        self.assertEqual(self.mock.requests, [])

    def test_hosted_video_uses_download_type_and_reserves_other_output_names(self):
        clip = Path(fixture("media/clipA.mp4")).read_bytes()
        other = Path(fixture("media/clipB.mp4")).read_bytes()
        inline = "data:video/mp4;base64," + base64.b64encode(other).decode("ascii")
        self.mock.script("GET", "/result", {"body": clip, "headers": {"Content-Type": "video/mp4"}})
        graph = {"nodes": [
            {"id": "a", "type": "vupload", "name": "Clip A", "fields": {"video": inline}},
            {"id": "b", "type": "vupload", "name": "Clip / A",
             "fields": {"video": self.mock.base_url + "/result"}},
            {"id": "c", "type": "vupload", "name": "Clip_A_2", "fields": {"video": inline}},
        ]}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "graph.json"
            path.write_text(json.dumps(graph))
            folder = Path(d) / "out"
            code, out, err = run_cli(["run", str(path), "--json", "--save-step", "b", "--out", str(folder)])
            self.assertEqual(code, 0, err)
            report = json.loads(out)
            saved = folder / "Clip_A_3.mp4"
            self.assertEqual(report["outputs"]["Clip / A"], {"file": str(saved), "mime": "video/mp4", "url": None})
            self.assertEqual(report["stepFiles"]["b"]["video"], str(saved))
            self.assertEqual(saved.read_bytes(), clip)
            self.assertEqual((folder / "Clip_A.mp4").read_bytes(), other)
            self.assertEqual((folder / "Clip_A_2.mp4").read_bytes(), other)
            self.assertEqual(len(list(folder.iterdir())), 3)
            self.assertEqual(len(self.mock.requests), 1)

    def test_distinct_media_outputs_get_distinct_sanitized_filenames(self):
        clip_a = Path(fixture("media/clipA.mp4")).read_bytes()
        clip_b = Path(fixture("media/clipB.mp4")).read_bytes()
        clips = {"Clip / A": clip_a, "Clip ? A": clip_b, "clip_A_2": clip_a}
        graph = {"nodes": [
            {"id": f"v{i}", "type": "vupload", "name": name, "fields": {
                "video": "data:video/mp4;base64," + base64.b64encode(data).decode("ascii"),
            }} for i, (name, data) in enumerate(clips.items())
        ]}
        with tempfile.TemporaryDirectory() as d:
            saved = Path(d) / "graph.json"
            saved.write_text(json.dumps(graph), encoding="utf-8")
            folder = Path(d) / "out"
            code, out, err = run_cli(["run", str(saved), "--out", str(folder), "--json"])
            self.assertEqual(code, 0, err or out)
            files = {name: Path(output["file"]) for name, output in json.loads(out)["outputs"].items()}
            self.assertEqual({name: path.name for name, path in files.items()}, {
                "Clip / A": "Clip_A.mp4", "Clip ? A": "Clip_A_3.mp4", "clip_A_2": "clip_A_2.mp4",
            })
            self.assertEqual({name: path.read_bytes() for name, path in files.items()}, clips)
            self.assertEqual(set(folder.iterdir()), set(files.values()))
        self.assertEqual(self.mock.requests, [])

    def test_malformed_wires_are_inspectable_and_stop_run_before_paid_work(self):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("ok"))
        data = {
            "nodes": [
                {"id": "source", "type": "text", "fields": {"text": "upstream"}},
                {"id": "sink", "type": "llm", "fields": {"model": "m", "prompt": "stored fallback"}},
            ],
        }
        cases = [
            ("source", "obsoletePort", "sink", "prompt", 'has no output port "obsoletePort"'),
            ("source", "text", "sink", "promtp", 'has no input port "promtp"'),
            ("absent", "text", "sink", "prompt", 'missing source node "absent"'),
            ("source", "text", "absent", "prompt", 'missing target node "absent"'),
        ]
        with tempfile.TemporaryDirectory() as d:
            saved = Path(d) / "graph.json"
            argv = ["run", str(saved), "--api-key", "cli-key",
                    "--base-url", self.mock.base_url, "--json"]
            for source, from_port, target, to_port, issue in cases:
                with self.subTest(issue=issue):
                    data["links"] = [{"id": "wire", "from": {"node": source, "port": from_port},
                                      "to": {"node": target, "port": to_port}}]
                    saved.write_text(json.dumps(data), encoding="utf-8")
                    code, _, err = run_cli(["inspect", str(saved)])
                    self.assertEqual(code, 0)
                    self.assertIn(issue, err)
                    code, out, err = run_cli(argv)
                    self.assertEqual(code, 1)
                    self.assertIn(issue, err)
                    payload = json.loads(out)
                    self.assertIn(issue, payload["errors"][0]["message"])
                    self.assertIn(f'"{source}"', payload["errors"][0]["message"])
                    self.assertIn(f'"{target}"', payload["errors"][0]["message"])
                    self.assertIn("Reconnect", payload["errors"][0]["message"])
                    self.assertEqual(payload["nodes"], {})
                    self.assertIsNone(payload["outputs"]["LLM"])
                    self.assertEqual(payload["costUsd"], 0.0)
                    self.assertEqual(self.mock.requests, [])

            data["links"] = [{"id": "wire", "from": {"node": "source", "port": "text"},
                              "to": {"node": "sink", "port": "prompt"}}]
            saved.write_text(json.dumps(data), encoding="utf-8")
            code, out, err = run_cli(argv)
        self.assertEqual(code, 0, err or out)
        req, = self.mock.requests_to("/api/v1/chat/completions")
        self.assertEqual(req.json["messages"][-1]["content"], "upstream")

    def test_malformed_node_records_have_json_errors_before_paid_work(self):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("ok"))
        request = {"id": 12, "type": "llm", "fields": {"model": "m", "prompt": "stored prompt"}}
        cases = [
            (None, "node at position 2 must be an object"),
            ({"type": "text"}, "node at position 2 has a missing or invalid id"),
            ({"id": "damaged"}, "node at position 2 has a missing or invalid type"),
            ({"id": "future", "type": "future-node-fixture"}, "unknown node type 'future-node-fixture'"),
        ]
        with tempfile.TemporaryDirectory() as d:
            saved = Path(d) / "graph.json"
            argv = ["run", str(saved), "--api-key", "cli-key",
                    "--base-url", self.mock.base_url, "--json"]
            for bad, diagnostic in cases:
                with self.subTest(bad=bad):
                    saved.write_text(json.dumps({"nodes": [request, bad]}), encoding="utf-8")
                    code, out, err = run_cli(argv)
                    self.assertEqual(code, 1)
                    self.assertIn(diagnostic, err)
                    self.assertNotIn("Traceback", err)
                    report = json.loads(out)
                    self.assertIn(diagnostic, report["errors"][0]["message"])
                    self.assertEqual(report["nodes"], {})
                    self.assertEqual(report["costUsd"], 0.0)
                    self.assertEqual(self.mock.requests, [])

            saved.write_text(json.dumps({"nodes": [request, {
                "id": 0, "type": "text", "fields": {"text": "wired prompt"},
            }], "links": [
                {"from": {"node": 0, "port": "text"}, "to": {"node": 12, "port": "prompt"}},
            ]}), encoding="utf-8")
            code, out, err = run_cli(argv)
        self.assertEqual(code, 0, err or out)
        self.assertEqual(json.loads(out)["errors"], [])
        req, = self.mock.requests_to("/api/v1/chat/completions")
        self.assertEqual(req.json["messages"][-1]["content"], "wired prompt")

    def test_run_set_overrides_setting(self):
        self._script_ok()
        code, _, _ = run_cli(self._argv("--input", "Text=x", "--set", "n3.size=2k", "--json"))
        self.assertEqual(code, 0)
        img = self.mock.requests_to("/v1/images/generations")[0]
        self.assertEqual(img.json["size"], "2k")

    def test_competing_prompt_wires_fail_before_paid_work_in_either_order(self):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("ok"))
        data = {"nodes": [
            {"id": "first", "type": "text", "fields": {"text": "first"}},
            {"id": "second", "type": "text", "fields": {"text": "second"}},
            {"id": "sink", "type": "llm", "fields": {"model": "m", "prompt": "stored fallback"}},
        ]}
        left = {"id": "left", "from": {"node": "first", "port": "text"},
                "to": {"node": "sink", "port": "prompt"}}
        right = {"id": "right", "from": {"node": "second", "port": "text"},
                 "to": {"node": "sink", "port": "prompt"}}
        issue = ("input sink.prompt has competing wires from first.text, second.text. "
                 "Leave one active wire for this input.")
        with tempfile.TemporaryDirectory() as d:
            saved = Path(d) / "graph.json"
            argv = ["run", str(saved), "--api-key", "cli-key",
                    "--base-url", self.mock.base_url, "--json"]
            for links in ([left, right], [right, left]):
                data["links"] = links
                saved.write_text(json.dumps(data), encoding="utf-8")
                code, _, err = run_cli(["inspect", str(saved)])
                self.assertEqual(code, 0)
                self.assertIn(issue, err)
                code, out, err = run_cli(argv)
                self.assertEqual(code, 1)
                self.assertIn(issue, err)
                result = json.loads(out)
                self.assertEqual(result["errors"][0]["message"], issue)
                self.assertEqual(result["nodes"], {})
                self.assertEqual(result["costUsd"], 0.0)
                self.assertEqual(self.mock.requests, [])

            data["links"] = [left, dict(left, id="copy")]
            saved.write_text(json.dumps(data), encoding="utf-8")
            code, out, err = run_cli(argv)
        self.assertEqual(code, 0, err or out)
        req, = self.mock.requests_to("/api/v1/chat/completions")
        self.assertEqual(req.json["messages"][-1]["content"], "first")

    def test_run_out_dir_saves_media(self):
        self._script_ok()
        with tempfile.TemporaryDirectory() as d:
            out_dir = os.path.join(d, "out")
            code, out, _ = run_cli(self._argv("--input", "Text=x", "--out", out_dir, "--json"))
            self.assertEqual(code, 0)
            payload = json.loads(out)
            path = payload["outputs"]["Image"]["file"]
            self.assertTrue(path.endswith("Image.png"))
            with open(path, "rb") as f:
                self.assertTrue(f.read().startswith(b"\x89PNG"))

    def test_run_at_file_input(self):
        self._script_ok()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "idea.txt")
            with open(p, "w", encoding="utf-8") as f:
                f.write("from a file")
            code, _, _ = run_cli(self._argv("--input", "Text=@" + p, "--json"))
            self.assertEqual(code, 0)
            chat = self.mock.requests_to("/api/v1/chat/completions")[0]
            self.assertEqual(chat.json["messages"][1]["content"], "from a file")

    def test_bad_input_syntax_exits_2(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as usage:
            main(self._argv("--input", "no-equals-sign"))
        self.assertEqual(usage.exception.code, 2)
        self.assertIn("error: argument --input: expected NAME=VALUE", err.getvalue())
        self.assertEqual(self.mock.requests, [])

    def test_unknown_input_key_exits_1_and_lists_keys(self):
        code, _, err = run_cli(self._argv("--input", "Bogus=x"))
        self.assertEqual(code, 1)
        self.assertIn("Bogus", err)
        self.assertIn("Text", err)
        self.assertEqual(self.mock.requests, [])

    def test_plain_run_prints_outputs_and_progress(self):
        self._script_ok()
        code, out, err = run_cli(self._argv("--input", "Text=x"))
        self.assertEqual(code, 0)
        self.assertIn("Image:", out)
        self.assertIn("cost:", err)
        self.assertIn("LLM", err)   # progress lines on stderr

    def test_a_setting_that_was_left_out_is_told_once_and_only_in_the_report_with_json(self):
        Path("g.json").write_text(json.dumps({"nodes": [
            {"id": "i", "type": "image", "fields": {"model": "m", "prompt": "p", "steps": 4}}], "links": []}))
        for flags in ([], ["--json"]):
            self._script_ok()
            code, out, err = run_cli(["run", "g.json", "--api-key", "k", "--base-url", self.mock.base_url, *flags])
            self.assertEqual(code, 0, err)
            self.assertEqual((err.count("was not sent"), out.count("was not sent")), (0, 1) if flags else (1, 0))
        self.assertEqual(err, "")

    def test_plain_run_prints_the_results_beside_the_main_one(self):
        self._script_ok()
        self.mock.script("POST", "/v1/images/generations", {"status": 200, "json": {
            "data": [{"b64_json": PNG_B64, "layer": {"x": 1}}, {"b64_json": "/9j/xxxx"}]}})
        graph = {"nodes": [{"id": "u", "type": "upload", "fields": {"image": "data:image/png;base64," + PNG_B64}},
                           {"id": "e", "type": "edit", "name": "Look", "fields": {"model": "m", "prompt": "p"}}],
                 "links": [{"from": {"node": "u", "port": "image"}, "to": {"node": "e", "port": "image"}}]}
        Path("g.json").write_text(json.dumps(graph))
        code, out, err = run_cli(["run", "g.json", "--api-key", "k", "--base-url", self.mock.base_url, "--out", "o"])
        self.assertEqual(code, 0, err)
        self.assertEqual(out.splitlines(), ["Look: %s" % os.path.join("o", "Look.png"),
                                            "e.image2: %s" % os.path.join("o", "Look_image2.jpg"),
                                            'e.layers: [{"x":1},null]'])

    def test_plain_run_prints_balance_when_api_reports_it(self):
        # image_response with balance → remaining_balance on result → stderr cost line
        self.mock.script("POST", "/api/v1/chat/completions",
                         chat_response("a vivid prompt", cost_usd=0.001, balance=9.5))
        self.mock.script("POST", "/v1/images/generations",
                         image_response(b64_list=[PNG_B64], cost=0.02, balance=9.48))
        code, _, err = run_cli(self._argv("--input", "Text=x"))
        self.assertEqual(code, 0)
        self.assertIn("cost:", err)
        self.assertIn("balance:", err)
        self.assertIn("9.48", err)


class FailedRunJsonTest(MockedTest):
    """A failed run must still answer --json. An agent caller reads the per-node status,
    the per-node error, the partial outputs and the cost already spent from stdout."""

    def _argv(self, *extra):
        return ["run", fixture("partial-failure.json"),
                "--api-key", "cli-key", "--base-url", self.mock.base_url] + list(extra)

    def _script_one_lane_fails(self):
        # the llm lane completes and costs money; the image lane fails
        self.mock.script("POST", "/api/v1/chat/completions",
                         chat_response("some notes", cost_usd=0.002, balance=9.5))
        self.mock.script("POST", "/v1/images/generations",
                         {"status": 400, "json": {"error": "Invalid image input."}})

    def test_failed_run_with_json_prints_the_same_shape_and_exits_1(self):
        self._script_one_lane_fails()
        code, out, err = run_cli(self._argv("--json"))
        self.assertEqual(code, 1)
        payload = json.loads(out)
        # per-node status and error map
        self.assertEqual(payload["nodes"]["n2"]["status"], "done")
        self.assertEqual(payload["nodes"]["n3"]["status"], "error")
        self.assertIn("Invalid image input", payload["nodes"]["n3"]["error"])
        self.assertEqual([e["node_id"] for e in payload["errors"]], ["n3"])
        # partial outputs: the lane that finished keeps its value, the failed one is null
        self.assertEqual(payload["outputs"]["Notes"], "some notes")
        self.assertIsNone(payload["outputs"]["Picture"])
        # the money already spent is reported, not lost with the exception
        self.assertEqual(payload["costUsd"], 0.002)
        self.assertEqual(payload["remainingBalance"], 9.5)
        self.assertIn("run failed:", err)

    def test_failed_run_with_json_still_saves_the_partial_media(self):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("some notes"))
        self.mock.script("POST", "/v1/images/generations",
                         {"status": 400, "json": {"error": "Invalid image input."}})
        with tempfile.TemporaryDirectory() as d:
            out_dir = os.path.join(d, "out")
            code, out, _ = run_cli(self._argv("--json", "--out", out_dir))
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["outputs"]["Notes"], "some notes")

    def test_failed_run_without_json_prints_the_outputs_it_has(self):
        self._script_one_lane_fails()
        code, out, err = run_cli(self._argv())
        self.assertEqual(code, 1)
        self.assertEqual(out, "Notes:\nsome notes\nPicture: (no result)\n")
        self.assertIn('run failed: output node failed: "Picture"', err)
        self.assertIn("cost: ", err)


class OutputSaveFailureTest(MockedTest):
    def test_missing_hosted_output_preserves_cost_and_saves_other_media(self):
        asset = self.mock.base_url + "/missing.png"
        self.mock.script("POST", "/v1/images/generations", image_response(urls=[asset], cost=0.2, balance=3))
        self.mock.script("GET", "/missing.png", {"status": 404})
        inline = "data:image/png;base64," + PNG_B64
        graph = {"nodes": [
            {"id": "generated", "type": "image", "name": "Generated", "fields": {
                "model": "fixture", "prompt": "make a thumbnail",
            }},
            {"id": "reference", "type": "upload", "name": "Reference", "fields": {"image": inline}},
        ]}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            graph_path = root / "graph.json"
            graph_path.write_text(json.dumps(graph), encoding="utf-8")
            code, out, err = run_cli(["run", str(graph_path), "--json", "--out", str(root / "out"),
                                      "--base-url", self.mock.base_url, "--api-key", "fixture"])
            self.assertEqual(code, 1)
            payload = json.loads(out)
            self.assertEqual(payload["costUsd"], 0.2)
            self.assertTrue(payload["costExact"])
            self.assertEqual(payload["remainingBalance"], 3)
            self.assertEqual(payload["nodes"]["generated"]["status"], "done")
            self.assertEqual(payload["outputs"]["Generated"], {"file": None, "mime": None, "url": asset})
            saved = payload["outputs"]["Reference"]
            self.assertIsNone(saved["url"])
            self.assertEqual(Path(saved["file"]).read_bytes(), base64.b64decode(PNG_B64))
            issue, = payload["errors"]
            self.assertEqual((issue["node_id"], issue["name"]), ("generated", "Generated"))
            self.assertIn("could not download media (404)", issue["message"])
            self.assertIn(issue["message"], err)
        self.assertEqual(len(self.mock.requests_to("/v1/images/generations")), 1)
        self.assertEqual(len(self.mock.requests_to("/missing.png")), 1)

    def test_bad_output_directory_is_refused_before_anything_runs(self):
        # Checked before the run, as --save-step's folder is: a folder that cannot
        # be written must not be found only after the models have been paid for.
        inline = "data:image/png;base64," + PNG_B64
        graph = {"nodes": [{"id": "image", "type": "upload", "fields": {"image": inline}}]}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            graph_path = root / "graph.json"
            graph_path.write_text(json.dumps(graph), encoding="utf-8")
            occupied = root / "not-a-directory"
            occupied.write_text("original", encoding="utf-8")
            code, out, err = run_cli(["run", str(graph_path), "--out", str(occupied), "--json"])
            self.assertEqual(occupied.read_text(encoding="utf-8"), "original")
        self.assertEqual(code, 1)
        self.assertIn("cannot save outputs under %r" % str(occupied), err)
        payload = json.loads(out)
        self.assertEqual(payload["nodes"], {})
        self.assertEqual(payload["costUsd"], 0.0)
        self.assertEqual(payload["outputs"], {"Image input": None})
        self.assertIn("cannot save outputs under", payload["errors"][0]["message"])
        self.assertEqual(payload["runError"]["code"], "output-save-failed")
        self.assertEqual(self.mock.requests, [])


class PreRunFailureJsonTest(MockedTest):
    """--json must answer the failures that happen BEFORE the first node runs.

    A missing required input is the commonest way an agent's call fails, and it is caught
    during validation, so there is no RunResult and RunError is never raised. The CLI used
    to print nothing at all on stdout for it: exit 1, empty stdout, one line on stderr. The
    docs promised JSON. An agent caller needs it most exactly here.
    """

    def _argv(self, graph, *extra):
        return ["run", fixture(graph), "--api-key", "cli-key",
                "--base-url", self.mock.base_url] + list(extra)

    def test_missing_required_input_prints_json_and_exits_1(self):
        code, out, err = run_cli(self._argv("needs-input.json", "--json"))
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual([e["message"] for e in payload["errors"]],
                         ["missing required input: Answer (n1.prompt)"])
        self.assertEqual(payload["errors"][0]["node_id"], "n1", "the step that needs the input")
        self.assertEqual(payload["nodes"], {}, "nothing executed")
        self.assertEqual(payload["costUsd"], 0.0, "and nothing was spent")
        self.assertEqual(payload["outputs"], {"Answer": None},
                         "the interface is still described, with no values")
        self.assertEqual(payload["promptTrims"], [])
        self.assertEqual(payload["payments"], [], "no node ran, so no deposit exists")
        self.assertIn("error: missing required input", err)
        self.assertEqual(self.mock.requests, [], "the API was never called")

    def test_unknown_input_key_prints_json_and_exits_1(self):
        code, out, _ = run_cli(self._argv("needs-input.json", "--json",
                                          "--input", "Bogus=x"))
        self.assertEqual(code, 1)
        self.assertIn("Bogus", json.loads(out)["errors"][0]["message"])

    def test_malformed_graph_files_return_json_without_a_traceback(self):
        cases = [(b'{"nodes": [}', "invalid workflow JSON"),
                 (b'{"nodes": ["\xff"]}', "workflow file must be UTF-8")]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "graph.json"
            argv = ["run", str(path), "--api-key", "fixture", "--base-url", self.mock.base_url]
            for body, expected in cases:
                with self.subTest(expected=expected):
                    path.write_bytes(body)
                    code, out, err = run_cli(argv + ["--json"])
                    self.assertEqual(code, 1)
                    report = json.loads(out)
                    self.assertEqual(report["nodes"], {})
                    self.assertEqual(report["costUsd"], 0.0)
                    self.assertIn(expected, report["errors"][0]["message"])
                    self.assertIn(expected, err)
                    self.assertNotIn("Traceback", err)
                    code, out, err = run_cli(argv)
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn(expected, err)
                    self.assertNotIn("Traceback", err)
        self.assertEqual(self.mock.requests, [])

    def test_a_graph_that_cannot_be_read_still_answers_json(self):
        code, out, err = run_cli(["run", os.path.join(tempfile.gettempdir(), "no-such-graph.json"),
                                  "--json", "--api-key", "k"])
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertIn("no-such-graph.json", payload["errors"][0]["message"])
        self.assertEqual(payload["outputs"], {}, "no interface is known, so none is described")

    def test_the_human_path_is_unchanged(self):
        code, out, err = run_cli(self._argv("needs-input.json"))
        self.assertEqual(code, 1)
        self.assertEqual(out, "", "no JSON leaks into the plain path")
        self.assertIn("error: missing required input: Answer", err)


class CliBaseUrlTest(MockedTest):
    def test_the_flag_wins_over_the_environment_and_blanks_do_not_count(self):
        self.mock.script("POST", "/api/v1/chat/completions", chat_response("ok"))
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "g.json")
            with open(path, "w") as f:
                json.dump({"nodes": [{"id": "n", "type": "llm", "fields": {"model": "m", "prompt": "p"}}]}, f)
            base = self.mock.base_url
            for env, flag in ((base, []), (base, ["--base-url", " "]), ("http://127.0.0.1:1", ["--base-url", base])):
                with unittest.mock.patch.dict(os.environ, {"NANOGPT_BASE_URL": env}):
                    code, _out, err = run_cli(["run", path, "--api-key", "k", *flag])
                self.assertEqual(code, 0, err)
        self.assertEqual(len(self.mock.requests), 3)

    def test_the_submit_limit_can_be_set(self):
        self.mock.script("POST", "/api/v1/chat/completions", dict(chat_response("late"), delay=1))
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "g.json")
            with open(path, "w") as f:
                json.dump({"nodes": [{"id": "n", "type": "llm", "fields": {"model": "m", "prompt": "p"}}]}, f)
            args = ["run", path, "--api-key", "k", "--base-url", self.mock.base_url, "--json", "--submit-timeout-ms"]
            code, out, _err = run_cli([*args, "100"])
            self.assertEqual((code, len(self.mock.requests)), (1, 1))
            self.assertIn("may have been billed", out)
            self.mock.script("POST", "/api/v1/chat/completions", chat_response("in time"))
            self.assertEqual(run_cli([*args, "0"])[0], 0, "0 is no limit")


if __name__ == "__main__":
    unittest.main()
