"""Game, Draw 2D and Build 3D. The conformance kit checks what these steps ask for, say and make.

What its cases can't see: that the driver refuses what the loop page may not ask for, that neither that page nor a game
gets out of its browser, what the remarks about a step hold, and that a step that is stopped at any moment leaves nothing.
"""
import asyncio
import contextlib
import http.client
import json
import os
import re
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from nanoodle import NanoodleError, RunError, Workflow
from nanoodle.chat_stream import ChatStream
from nanoodle.cli.run import _Progress
from nanoodle.makers import _chat_limit
from nanoodle.media import make_data_url
from nanoodle.sealed_browser import SealedBrowser
from nanoodle.transport import HttpResponse
from tests.test_cli import run_cli
from tests.test_vlettering import HAS_FFMPEG, SRC, alive, started_by
from tests.test_x402 import PAYMENT_ID, fresh_402, json_resp

needs_browser = unittest.skipUnless(os.environ.get("NANOODLE_TEST_RENDER3D"), "requires Chromium")
GOOD = Path(__file__).parents[1].joinpath("conformance", "fixtures", "small-game.html").read_text("utf-8")
STUCK = GOOD.replace("if (p.x >= GOAL)", "if (p.x >= 2 * GOAL && p.x < 0)")
DIFF = """```diff
--- a/index.html
+++ b/index.html
@@ -1,1 +1,1 @@
-const GOAL = 800, SPEED = 200;
+const GOAL = 800, SPEED = 260;
```"""
DRAWING = """window.drawing = {
  width: 64, height: 64,
  clips: { bounce: { frames: 4, seconds: 0.5 } },
  draw(ctx, clip, t) {
    ctx.fillStyle = "#e05020"; ctx.beginPath(); ctx.arc(32, 32 - 14 * Math.sin(t * Math.PI * 2), 12, 0, 7); ctx.fill();
  }
};"""
ENDLESS = GOOD.replace("function frame(now) {", 'function frame(now) { while (scene === "play") {}')
PNG = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5E"
       "rkJggg==")
WAV = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA="
_UPLOADS = {"image": ("upload", "image", "image"), "audio": ("aupload", "audio", "audio"),
            "vid": ("vupload", "video", "video"), "mesh": ("mupload", "model", "model"),
            "game": ("text", "text", "text"), "drawing": ("upload", "image", "image")}
# The pages here are ours, not a model's, so they may run where Chromium cannot start its sandbox.
OUR_PAGES = {"NANOODLE_CHROME_NO_SANDBOX": os.environ.get("NANOODLE_CHROME_NO_SANDBOX", "1")}


def fenced(page):
    return "```html\n" + page + "\n```"


def graph(kind="game", wired=None, **fields):
    nodes = [{"id": "x", "type": kind, "fields": {"model": "some/model", "prompt": "walk", **fields}}]
    links = []
    for port, value in (wired or {}).items():
        source, field, out = _UPLOADS[port.rstrip("0123456789")]
        nodes.append({"id": port, "type": source, "fields": {field: value}})
        links.append({"from": {"node": port, "port": out}, "to": {"node": "x", "port": port}})
    return {"nodes": nodes, "links": links}


class Played(object):
    """One step with a scripted model, and all that was asked for and said."""

    def __init__(self, page=None, chat=None, kind="game", wired=None, limits=(5.0, 120.0), cancel=None, payment=None,
                 timeout=None, **fields):
        self.chats, self.fetched, self.events, self.error = [], [], [], None
        answer = chat or (lambda body: fenced(GOOD))

        def http(method, url, headers=None, body=None, timeout=None):
            if method == "GET":
                self.fetched.append(url)
                return HttpResponse(200, {"content-type": "image/png"}, make_bytes(PNG))
            self.chats.append(json.loads(body))
            said = answer(self.chats[-1])
            return said if isinstance(said, HttpResponse) else HttpResponse(200, {}, json.dumps(
                {"choices": [{"message": {"content": said}}], "cost": 0.5}).encode())

        with tempfile.TemporaryDirectory() as folder:
            pages = contextlib.nullcontext()
            if page is not None:
                path = Path(folder, "page.html")
                path.write_text(page, "utf-8")
                pages = patch("nanoodle.makers._PAGE", path)
            wf = Workflow.from_dict(graph(kind, wired, **fields), api_key="" if payment else "test-key", http=http,
                                    payment=payment)
            with pages, patch("nanoodle.makers._COMPUTE_S", limits[0]), patch("nanoodle.makers._PLAY_S", limits[1]), \
                    patch.dict(os.environ, OUR_PAGES):
                try:
                    self.result = wf.run(on_progress=self.events.append, cancel=cancel, timeout=timeout)
                except RunError as error:
                    self.result = error.result
                except NanoodleError as error:      # before the run
                    self.error, self.code = str(error), error.code
                    return
        self.run = self.result.nodes["x"]
        self.error, self.code, self.out = self.run.error, self.run.code, self.run.out

    def heard(self, kind):
        return [{key: value for key, value in event.items() if key not in ("type", "node_id", "name")}
                for event in self.events if event["type"] == kind]


def make_bytes(url):
    import base64
    return base64.b64decode(url.split(",", 1)[1])


def asking(*messages):
    """A page that asks for these things one after another, whatever the answers are, and says at the end what it was
    told."""
    return """<!doctype html><script>
const list = %s, heard = [], said = {}; let at = 0, open = 0;
const texts = ["data:text/html;base64,PGI+", "short", "https://example.com/", 'data:image/png;base64,A"><script>'];
window.__makers = {
  start(job) { heard.push(job); }, hear(id, text) {}, take: (n, from) => texts[n].slice(from),
  answer(id, part, last) { said[id] = (said[id] ?? "") + part; if (last) { heard.push(said[id]); open--; } },
  async next() {
    while (open) await new Promise((r) => setTimeout(r, 5));
    const end = { type: "end", error: { message: JSON.stringify(heard), code: null, from: null } };
    const batch = [list[at++] ?? end].flat();
    for (const m of batch) if (m.id) open++;
    return JSON.stringify(batch);
  } };
</script>""" % json.dumps(messages).replace("<", "\\u003c")


OPEN = {"type": "open", "three": False, "size": 0, "id": 1}
CHAT = {"type": "chat", "model": "step", "effort": None, "stream": False,
        "messages": [{"role": "user", "content": "hi"}], "id": 2}


def chat(**change):
    return {**CHAT, **change}


def sees(url):
    return chat(messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}])


def play(**change):
    return {"type": "play", "page": {"text": 0, "length": 26}, "method": "info", "args": [], "id": 3, **change}


def end(**outputs):
    return {"type": "end", "outputs": outputs}


@needs_browser
class LoopPageTest(unittest.TestCase):
    """The page is not trusted: it reads what models write."""

    def test_it_gets_an_answer_and_nothing_else_about_the_run(self):
        def down(_body):
            raise NanoodleError("could not reach http://10.0.0.7:81/v1 with /home/me/key", code="network")
        info = {"stage": "write", "type": "node-done", "node_id": "other", "lines": "x", "code": "a", "round": True,
                "usual": [60, 240], "checks": 3, "picture": "https://example.com/a.png"}
        step = Played(asking(OPEN, CHAT, {"type": "picture", "port": "image", "id": 3}, {"type": "live", "info": info},
                             {"type": "live", "info": {"stage": "look", "picture": PNG, "label": "won"}},
                             {"type": "live", "info": {"stage": "look", "usual": {"secret": "s"}}},
                             {"type": "live", "info": {"stage": "look", "usual": ["a", "b"]}},
                             {"type": "live", "info": {"stage": "look", "usual": [60], "round": [1]}},
                             {"type": "progress", "message": "playing it…"}),
                      down, wired={"image": "https://example.com/private.png?sig=1"}, rounds="2",
                      modelOpts={"secret": "s"}, reasoningEffort="high")
        job, *answers = json.loads(step.error)
        self.assertEqual(job, {"type": "game", "model": "some/model", "prompt": "walk", "rounds": 2, "effort": "high",
                               "sees": True, "ports": ["image"]})
        self.assertEqual([json.loads(text) for text in answers],
                         [{"value": None}, {"error": {"code": "network"}}, {"value": [PNG]}])
        self.assertEqual(step.heard("node-live"), [
            {"stage": "write", "code": "a", "usual": [60, 240], "checks": 3},
            {"stage": "look", "picture": PNG, "label": "won"}, *[{"stage": "look"}] * 3])
        self.assertEqual(step.heard("node-note"), [{"message": "playing it…"}])

    def test_a_mark_becomes_the_words_of_the_error(self):
        def down(_body):
            return HttpResponse(500, {}, b'{"error": "down"}')
        failed = Played(asking(OPEN, CHAT, {"type": "end", "error": {
            "message": "[[error 2]]", "code": "http", "from": 2}}), down)
        self.assertEqual(failed.code, "http")
        self.assertRegex(failed.error, "down")
        self.assertNotIn("[[", failed.error)
        # Only at its place: a model may write such a mark into the name of a play.
        report = 'FAIL  play "[[error 2]]"\nstopped early: [[error 2]]'
        kept = Played(asking(OPEN, CHAT, end(game={"text": 0, "length": 26}, image=None, report=report)), down)
        self.assertEqual(kept.out["report"], 'FAIL  play "[[error 2]]"\nstopped early: ' + failed.error)
        self.assertEqual((kept.out["game"].url, "image" in kept.out), ("data:text/html;base64,PGI+", False))
        unknown = Played(asking(end(game=None, report="stopped early: [[error 9]]")))
        self.assertEqual(unknown.out, {"report": "stopped early: [[error 9]]"})

    def test_what_it_may_not_ask_for_ends_the_step_without_another_request(self):
        cases = {
            "another model": ([OPEN, chat(model="big/model")], 0),
            "a picture by its address": ([OPEN, sees("https://example.com/a.png")], 0),
            "a file by its path": ([OPEN, sees("file:///etc/passwd")], 0),
            "another key in a message": ([OPEN, chat(messages=[{"role": "user", "content": "hi", "tools": []}])], 0),
            "another role": ([OPEN, chat(messages=[{"role": "tool", "content": "hi"}])], 0),
            "no list of messages": ([OPEN, chat(messages={"role": "user"})], 0),
            "an effort of many words": ([OPEN, chat(effort="high, and more")], 0),
            "a chat before a browser": ([CHAT], 0),
            "two chats at once": ([OPEN, [CHAT, chat(id=3)]], 1),
            "more chats than its rounds allow": ([OPEN, *(chat(id=i + 2) for i in range(9))], 7),
            "a port that is not wired": ([{"type": "file", "port": "vid1", "id": 1}], 0),
            "a port that is no text": ([{"type": "file", "port": ["image"], "id": 1}], 0),
            "the same file again": ([{"type": "file", "port": "image", "id": 1},
                                     {"type": "picture", "port": "image", "id": 2}], 0),
            "a sound as a picture": ([{"type": "picture", "port": "audio", "id": 1}], 0),
            "stills of an address": ([{"type": "stills", "video": {"text": 2, "length": 20}, "id": 1}], 0),
            "a second browser": ([OPEN, {**OPEN, "id": 2}], 0),
            "a chat after a browser that did not start": ([{**OPEN, "size": 90_000_000}, CHAT], 0),
            "a play after a browser that did not start": ([{**OPEN, "size": 90_000_000}, play()], 0),
            "a browser of an unknown kind": ([{**OPEN, "three": "yes"}], 0),
            "a play before a browser": ([play()], 0),
            "another method": ([OPEN, play(method="constructor")], 0),
            "a method that is no text": ([OPEN, play(method=["info"])], 0),
            "a text that is shorter than it says": ([OPEN, play(page={"text": 1, "length": 9})], 0),
            "a text that is longer than it says": ([OPEN, play(page={"text": 0, "length": 9})], 0),
            "a text without an end": ([OPEN, play(page={"text": 1, "length": 10 ** 12})], 0),
            "code in place of a number": ([OPEN, play(page={"text": "0), fetch('x'", "length": 5})], 0),
            "a yes in place of a number": ([OPEN, play(page={"text": True, "length": 5})], 0),
            "something unknown": ([{"type": "fetch", "url": "https://example.com", "id": 1}], 0),
            "a kind that is no text": ([{"type": {}, "id": 1}], 0),
            "a question without a number": ([{**OPEN, "id": "1"}], 0),
            "a remark that is no text": ([{"type": "progress", "message": {}}], 0),
            "a live report of nothing": ([{"type": "live"}], 0),
            "a live report without a stage": ([{"type": "live", "info": {"label": "won"}}], 0),
            "another output": ([end(secrets="x")], 0),
            "an address as an output": ([end(image={"text": 2, "length": 20})], 0),
            "a page as a picture": ([end(image={"text": 0, "length": 26})], 0),
            "a picture with more than a file in it": ([end(image={"text": 3, "length": 33})], 0),
            "a report that is no text": ([end(report={"text": 1, "length": 5})], 0),
            "an error of another shape": ([{"type": "end", "error": {"message": 7}}], 0),
        }
        for name, (messages, chats) in cases.items():
            with self.subTest(name):
                step = Played(asking(*messages), wired={"image": PNG, "audio": WAV}, rounds="3")
                self.assertRegex(step.error or "no error", "^the loop page asked for what it may not have: ")
                self.assertEqual(len(step.chats), chats)

    def test_the_effort_of_the_step_goes_out_as_it_stands(self):
        step = Played(asking(OPEN, chat(effort="as much, as needed")), reasoningEffort="as much, as needed")
        self.assertEqual(step.chats[0]["reasoning_effort"], "as much, as needed")

    def test_one_that_hangs_or_floods_is_stopped(self):
        hangs = "<!doctype html><script>window.__makers = { start() { for (;;); } };</script>"
        never = "<!doctype html><script>window.__makers = { start() {}, next: () => new Promise(() => {}) };</script>"
        empty = "<!doctype html>"
        for name, page in (("hangs", hangs), ("never answers", never), ("never loads", empty)):
            with self.subTest(name):
                began = time.monotonic()
                self.assertEqual(Played(page, limits=(2.0, 120)).error, "the loop page stopped answering")
                self.assertLess(time.monotonic() - began, 15)
        busy = asking(OPEN, chat(stream=True)).replace("hear(id, text) {}", "hear() { for (;;); }")
        self.assertEqual(Played(busy, lambda _body: streamed("a"), limits=(2.0, 120)).error,
                         "the loop page stopped answering")
        floods = """<!doctype html><script>window.__makers = { start() {}, next: async () =>
            JSON.stringify(Array(30000).fill({ type: "progress", message: "a" })) };</script>"""
        self.assertRegex(Played(floods).error, "too much")
        # Messages first, so that a few pieces of a text are too many.
        drips = asking([{"type": "progress", "message": "a"}] * 99_990, end(report="", game={"text": 0, "length": 200}))
        self.assertRegex(Played(drips.replace("take: (n, from) => texts[n].slice(from)", 'take: () => "A"')).error, "too much")
        for name, news in {"nothing, for ever": "[]", "half a list": "[", "lists in lists": "[" * 99_999, "no JSON": "[NaN]",
                           "a long number": "[%s]" % ("1" * 5000), "no list": '{"type":"end"}'}.items():
            with self.subTest(name):
                page = never.replace("new Promise(() => {})", "Promise.resolve(%s)" % json.dumps(news))
                self.assertRegex(Played(page).error, "^the loop page asked for what it may not have: something unknown")
        throws = "<!doctype html><script>window.__makers = { start() { throw new Error('no'); } };</script>"
        self.assertRegex(Played(throws).error, "^the loop page failed: Error: no")

    def test_long_texts_and_half_pairs_arrive_whole(self):
        half = "\ud83d"
        # An answer goes to the page in pieces of a million characters, and one ends within a pair.
        long = "a" * 999_988 + "\U0001f600" * 700_000 + half
        page = asking(OPEN, CHAT).replace("JSON.stringify(heard)", """(() => { const value = JSON.parse(heard[2] ?? "{}").value ?? "";
            let sum = 0; for (let i = 0; i < value.length; i++) sum = (sum * 31 + value.charCodeAt(i)) % 65521;
            return value.length + " " + sum; })()""")
        units = memoryview(long.encode("utf-16-le", "surrogatepass")).cast("H")
        total = 0
        for unit in units:
            total = (total * 31 + unit) % 65521
        self.assertEqual(Played(page, lambda _body: long).error, "%d %d" % (len(units), total))
        # And back, as part of a request.
        step = Played(asking(OPEN, chat(messages=[{"role": "user", "content": "x" + half + "\ude00y" + half}])))
        self.assertEqual(step.chats[0]["messages"][0]["content"], "x\U0001f600y" + half)

    def test_the_limits_of_its_requests(self):
        limits = [_chat_limit({"type": kind, "rounds": rounds}) for kind, rounds in (
            ("game", None), ("game", 0), ("game", 99), ("game", -4), ("game", 2.9), ("draw2d", None), ("draw2d", 0),
            ("build3d", 99), ("animated", 0), ("animated", None), ("animated", 9))]
        self.assertEqual(limits, [7, 3, 17, 3, 5, 5, 3, 13, 1, 3, 7])


@needs_browser
class StepTest(unittest.TestCase):
    def test_the_text_of_a_model_is_never_code_in_the_page(self):
        bad = '<img src=x onerror="window.pwned=1"></script><script>window.pwned=1</script>'
        step = Played(chat=lambda _body: bad + fenced(GOOD.replace("<body", bad + "<body")), rounds="0", prompt=bad)
        self.assertRegex(step.out["report"], "finished")
        self.assertIn("window.pwned=1", json.dumps(step.chats[0]["messages"]))

    def test_half_a_pair_of_a_model_ends_up_as_in_a_page(self):
        step = Played(chat=lambda _body: fenced(GOOD.replace("<body", "<!--\ud83d--><body")), rounds="0")
        self.assertRegex(step.out["report"], "finished")
        self.assertIn("<!--\ufffd-->".encode(), step.out["game"].bytes())

    def test_what_a_streamed_answer_says_on_its_way(self):
        def write(_body):
            return streamed(fenced(GOOD), thought="How far is the flag? ", size=400)
        step = Played(chat=write, rounds="0")
        self.assertTrue(step.chats[0]["stream"])
        self.assertEqual(step.chats[0]["stream_options"], {"include_usage": True})
        told = step.heard("node-live")
        self.assertEqual(told[0]["stage"], "write")
        for info in told:
            self.assertLessEqual(set(info), {"stage", "usual", "round", "rounds", "passed", "checks", "thinking",
                                             "lines", "code", "picture", "label"})
            self.assertTrue(info.get("picture", "data:image/").startswith("data:image/"))
        self.assertTrue(any(info.get("lines") for info in told))
        self.assertTrue(any("picture" in info for info in told))
        self.assertEqual((step.run.cost_usd, step.result.cost_exact), (0.25, True))

    def test_a_play_that_never_ends_is_given_up(self):
        step = Played(chat=lambda _body: fenced(ENDLESS), rounds="0", limits=(60.0, 3.0))
        self.assertRegex(step.out["report"], "stopped answering")

    def test_a_page_with_large_files_is_there_in_time(self):
        page = '<!doctype html><script>window.__kit = { info: () => document.scripts.length };</script><!--%s-->'
        size = len(page) - 2 + 70_000_000
        texts = 'const texts = [btoa(%s.replace("%%s", "a".repeat(7e7)))' % json.dumps(page).replace("</", "<\\/")
        loop = asking(OPEN, play(page={"text": 0, "length": -(-size // 3) * 4})).replace(
            'const texts = ["data:text/html;base64,PGI+"', texts)
        step = Played(loop, limits=(60.0, 20.0))
        self.assertEqual(json.loads(json.loads(step.error)[2]), {"value": "1"})

    def test_paid_per_call_it_asks_for_whole_answers(self):
        step = Played(asking(OPEN, chat(stream=True)), payment=lambda _invoice: None)
        self.assertNotIn("stream", step.chats[0])

    def test_a_paid_answer_that_nobody_can_read_counts_once_and_the_game_stays(self):
        done, deposits = [], []

        def http(method, url, headers=None, body=None, timeout=None):
            if url.endswith("/api/x402/complete/" + PAYMENT_ID):
                done.append(url)
                return json_resp(200, {"choices": [{"message": {"content": fenced(STUCK)}}], "cost": 0.01}) if len(
                    done) == 1 else HttpResponse(200, {"content-type": "application/json", "x-cost": "0.2"}, b"{")
            return json_resp(402, fresh_402())
        with patch.dict(os.environ, OUR_PAGES):
            result = Workflow.from_dict(graph(rounds="2"), http=http, payment=deposits.append).run()
        out = result.nodes["x"].out
        self.assertRegex(out["report"], "^not finished[^$]*stopped early: NanoGPT x402 completion")
        self.assertEqual((len(deposits), len(done), round(result.cost_usd, 6)), (2, 2, 0.21))

    def test_the_command_line_saves_all_of_it_and_takes_it_back(self):
        def answers(*texts):
            left = list(texts)
            return lambda *_a, **_k: HttpResponse(200, {}, json.dumps(
                {"choices": [{"message": {"content": left.pop(0)}}], "cost": 0.01}).encode())
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                os.environ, {**OUR_PAGES, "NANOGPT_API_KEY": "test-key"}):
            path, out = Path(folder, "g.json"), Path(folder, "out")

            def run(kind, http, *more):
                path.write_text(json.dumps(graph(kind, rounds="0", prompt="")), "utf-8")
                with patch("nanoodle.workflow.default_http", http):
                    code, said, noise = run_cli(["run", str(path), "--json", "--out", str(out), *more])
                self.assertEqual(code, 0, said + noise)
                return json.loads(said)
            made = run("game", answers(fenced(GOOD)), "--input", "Game idea=walk", "--save-step", "x")
            game = Path(made["outputs"]["Game"]["file"])
            self.assertEqual(game.name, "Game.html")
            self.assertEqual(sorted(os.listdir(out)), sorted(
                ["Game.html", "Game_image.jpg", "Game_map.jpg", "Game_cast.jpg", "step-x_report.txt"]))
            self.assertRegex(made["extraOutputs"]["x"]["report"], "^finished")
            again = run("game", answers(DIFF), "--input", "Game idea=faster", "--input", "Game to change=@%s" % game)
            changed = Path(again["outputs"]["Game"]["file"])
            self.assertEqual(changed.name, "Game_2.html")
            self.assertIn("SPEED = 260", changed.read_text("utf-8"))
            drawn = run("draw2d", answers(fenced(DRAWING).replace("html", "js")), "--input", "Drawing=a ball",
                        "--save-step", "x")
            self.assertEqual({port: Path(file["file"] if isinstance(file, dict) else file).name
                              for port, file in drawn["stepFiles"]["x"].items()},
                             {"image": "Draw_2D.png", "sheet": "Draw_2D_sheet.png", "layout": "step-x_layout.json",
                              "report": "step-x_report_2.txt"})

    def test_a_missing_program_is_named_before_anything_is_paid_for(self):
        asked = []
        wf = Workflow.from_dict(graph(), api_key="test-key", http=lambda *a, **_k: asked.append(a))
        with patch.dict(os.environ, NANOODLE_CHROME="/nowhere/chrome"), self.assertRaises(NanoodleError) as caught:
            wf.run()
        self.assertEqual((caught.exception.code, asked), ("missing-tool", []))


def streamed(text, thought="", size=50, tail=b"data: [DONE]\n\n"):
    """An answer in pieces, as a provider sends it."""
    def piece(**delta):
        return b"data: " + json.dumps({"choices": [{"delta": delta}]}).encode() + b"\n\n"
    body = [piece(reasoning=thought)] if thought else []
    body += [piece(content=text[at:at + size]) for at in range(0, len(text), size)]
    body.append(b'data: {"choices":[],"usage":{"total_tokens":9},"cost":0.25}\n\n')
    return HttpResponse(200, {"content-type": "text/event-stream"}, b": hold on\n\n" + b"".join(body) + tail)


class SkeletonTest(unittest.TestCase):
    def test_skeleton_text_uses_editor_word_and_space_boundaries(self):
        # Check preflight without a mesh. Ordinary notes reach the missing mesh check.
        invalid = ("invalid-setting", "Use text for Skeleton’s model and fitting notes. (node x)")
        missing = ("missing-input", "Connect a standing character GLB to Skeleton. (node x)")
        for kind, field in [("localskeleton", "prompt"), ("skeleton", "prompt"), ("skeleton", "model")]:
            for text, expected in [
                ("肩部data:image/png;base64,AAAA", invalid),
                ("caféBLOB:local", invalid),
                ("note data:text\u0085,example", invalid),
                ("note data:text\ufeff,example", missing),
                ("Keep metadata:hips, shoulders", missing),
            ]:
                with self.subTest(kind=kind, field=field, text=text):
                    asked = []
                    wf = Workflow.from_dict(graph(kind, **{field: text}), api_key="test-key",
                                            http=lambda *a, **_k: asked.append(a))
                    with self.assertRaises(NanoodleError) as caught:
                        wf.run()
                    self.assertEqual((caught.exception.code, str(caught.exception)), expected)
                    self.assertEqual((caught.exception.node_id, asked), ("x", []))


class MovesetTest(unittest.TestCase):
    def test_moveset_checks_the_effective_speed_before_the_mesh(self):
        invalid = ("invalid-setting", "Choose a Moveset speed from 0.25 to 3. (node x)")
        missing = ("missing-input", "Connect the model from Skeleton to Moveset. (node x)")
        for speed, wired, expected in [
            ("0.24", None, invalid), (4, None, invalid),
            (0.25, None, missing), ("3", None, missing), (None, None, missing),
            (" ", None, missing), (4, "1", missing), (1, "0", invalid),
        ]:
            with self.subTest(speed=speed, wired=wired):
                data = graph("moveset", speed=speed)
                if wired is not None:
                    data["nodes"].append({"id": "rate", "type": "text", "fields": {"text": wired}})
                    data["links"].append({"from": {"node": "rate", "port": "text"}, "to": {"node": "x", "port": "speed"}})
                with self.assertRaises(NanoodleError) as caught:
                    Workflow.from_dict(data).run()
                self.assertEqual((caught.exception.code, str(caught.exception)), expected)

    def test_an_invalid_take_stops_before_the_skeleton_request(self):
        mesh = Path(__file__).parents[1] / "conformance" / "cases" / "media" / "fixtures" / "standing.glb"
        for take in ("-1", 9, 1.5, "bad", False, []):
            with self.subTest(take=take):
                data = graph("skeleton", {"mesh": make_data_url(mesh.read_bytes(), "model/gltf-binary")})
                data["nodes"].append({"id": "moves", "type": "moveset", "fields": {"take": take}})
                data["links"].append({"from": {"node": "x", "port": "model"}, "to": {"node": "moves", "port": "mesh"}})
                asked = []
                wf = Workflow.from_dict(data, api_key="test-key", http=lambda *a, **_k: asked.append(a))
                with self.assertRaises(NanoodleError) as caught:
                    wf.run()
                self.assertEqual((caught.exception.code, asked), ("invalid-setting", []))


class EstimateTest(unittest.TestCase):
    """What docs/ESTIMATE.md says, at 1 USD a million tokens in and 10 out."""

    def test_the_price_is_always_a_guess(self):
        catalogs = {"chat": [{"id": "some/model", "pricing": {"prompt": 1, "completion": 10, "unit": "per_million_tokens"}}]}
        for usd, step in ((0.477, graph()), (0.352, graph(rounds=0)), (0.125, graph(wired={"game": GOOD})),
                          (0.125, graph(game=GOOD)), (0.1085, graph("draw2d")), (0.0715, graph("draw2d", rounds="0")),
                          (0.037, graph("draw2d", {"drawing": PNG})), (0.1085, graph("trainnet")),
                          (0.5835, graph("build3d", reasoningEffort="high"))):
            found = Workflow(step).estimate(catalogs)
            self.assertAlmostEqual(found.usd, usd)
            self.assertEqual((found.guessed, found.exact), (1, False))
            self.assertEqual(Workflow(step).estimate(catalogs, strict=True).unpriced, 1)


class ProgressLineTest(unittest.TestCase):
    def test_one_line_now_and_then_says_how_far_a_program_is(self):
        def event(**info):
            return {"type": "node-live", "node_id": "x", "name": "Frog", **info}
        said, clock = [], iter([0, 10, 16, 17, 31, 47])
        with patch("nanoodle.cli.run.say", said.append), patch("nanoodle.cli.run.time.monotonic", lambda: next(clock)):
            show = _Progress(quiet=False)
            show({"type": "node-start", "node_id": "x", "name": "Frog"})
            show(event(thinking=3))
            show(event(thinking=30, usual=[40, 400]))
            show(event(thinking=40))
            show(event(lines=120))
            show(event(stage="look"))
        self.assertEqual(said[1:], ["· Frog — the model is thinking (16 s, usually 1 to 7 min)",
                                    "· Frog — 120 lines written (31 s)"])


class ChatStreamTest(unittest.TestCase):
    def read(self, data, size, broken=None):
        heard = []
        stream = ChatStream(lambda text, reasoning: heard.append((text(), reasoning())))
        for at in range(0, len(data), size):
            stream.feed(data[at:at + size])
        return (*stream.answer(broken), heard)

    def test_pieces_may_be_cut_anywhere(self):
        data = streamed("Größe 😀 ok", thought="hm", size=3).body
        data += b'data: {"choices":[{"delta":{"content":"' + "é".encode() + b'"}}]}\r\n\r\n'
        for size in (1, 7, len(data)):
            answer, error, heard = self.read(data, size)
            self.assertIsNone(error)
            self.assertEqual(answer["choices"][0]["message"]["content"], "Größe 😀 oké")
            self.assertEqual((answer["cost"], answer["usage"]), (0.25, {"total_tokens": 9}))
            self.assertEqual(heard[-1], ("Größe 😀 oké", "hm"))

    def test_one_that_breaks_off_or_is_refused_keeps_its_price(self):
        cut = streamed("half", tail=b"").body
        answer, error, _ = self.read(cut, 20)
        self.assertEqual((error.code, answer["cost"]), ("network", 0.25))
        self.assertRegex(str(error), "may have been billed")
        answer, error, _ = self.read(cut + b'data: {"error":{"message":"no money"}}\n\n', 20)
        self.assertEqual((error.code, answer["cost"]), ("http", 0.25))
        self.assertRegex(str(error), "no money")


# Everything a page can do to get out. It says what came of it.
ESCAPES = """
const home = "http://127.0.0.1:%(port)d", within = (p) => Promise.race([p, new Promise((r) => setTimeout(r, 800, "nothing"))]);
const loads = (tag, key, url) => new Promise((r) => { const e = document.createElement(tag);
  e.onload = () => r(tag === "iframe" ? "nothing" : "IN"); e.onerror = () => r("no"); e[key] = url;
  (document.body || document.documentElement).append(e); });
const tries = {
  fetch: () => fetch(home + "/fetch").then(() => "IN"),
  opaque: () => fetch(home + "/opaque", { mode: "no-cors" }).then(() => "IN"),
  beacon: () => { navigator.sendBeacon(home + "/beacon", "x"); return "sent"; },
  image: () => loads("img", "src", home + "/img"), script: () => loads("script", "src", home + "/s.js"),
  frame: () => loads("iframe", "src", home + "/frame"),
  socket: () => new Promise((r) => { const w = new WebSocket(home.replace("http", "ws")); w.onopen = () => r("IN"); w.onerror = () => r("no"); }),
  events: () => new Promise((r) => { const e = new EventSource(home + "/es"); e.onopen = () => r("IN"); e.onerror = () => r("no"); }),
  hints: () => { for (const rel of ["prefetch", "preconnect", "dns-prefetch", "modulepreload", "prerender", "stylesheet"]) {
    const l = document.createElement("link"); l.rel = rel; l.href = home + "/" + rel; document.documentElement.append(l); } return "asked"; },
  form: () => { const f = document.createElement("form"); f.action = home + "/form"; f.target = "_blank";
    document.documentElement.append(f); f.submit(); return "sent"; },
  popup: () => { window.open(home + "/popup"); return "asked"; },
  worker: () => new Promise((r) => { const w = new Worker(URL.createObjectURL(new Blob(
    [`fetch('${home}/worker').then(() => postMessage('IN'), () => postMessage('no'))`])));
    w.onmessage = (e) => r(e.data); w.onerror = () => r("no"); }),
  call: async () => { const c = new RTCPeerConnection({ iceServers: [{ urls: "stun:127.0.0.1:%(udp)d" },
    { urls: ["turn:127.0.0.1:%(udp)d?transport=udp", "turn:127.0.0.1:%(port)d?transport=tcp"], username: "a", credential: "b" }] });
    c.createDataChannel("x"); await c.setLocalDescription(await c.createOffer()); await new Promise((r) => setTimeout(r, 700)); return "asked"; },
  disk: () => fetch("file:///etc/hostname").then(() => "IN"),
  diskFrame: () => loads("iframe", "src", "file:///etc/hostname").then(() => {
    try { return frames[frames.length - 1].document.body.innerText ? "IN" : "nothing"; } catch { return "no"; } }),
  download: () => { const a = document.createElement("a"); a.href = "data:text/plain,x"; a.download = "nanoodle-escaped.txt";
    document.documentElement.append(a); a.click(); return "asked"; },
};
async function escape() { const said = {};
  for (const name in tries) said[name] = await within((async () => tries[name]())().catch(() => "no"));
  await new Promise((r) => setTimeout(r, 500)); return said; }
async function away() { location.href = home + "/away"; await new Promise((r) => setTimeout(r, 1000)); }
"""


@needs_browser
class ClosedPageTest(unittest.TestCase):
    """Neither page gets out, also without the rules that it has itself."""

    def setUp(self):
        self.seen = seen = []

        class Note(socketserver.BaseRequestHandler):
            def handle(self):
                seen.append(self.request)
        tcp = self.enterContext(socketserver.ThreadingTCPServer(("127.0.0.1", 0), Note))
        udp = self.enterContext(socketserver.ThreadingUDPServer(("127.0.0.1", 0), Note))
        for server in (tcp, udp):
            threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
            self.addCleanup(server.shutdown)
        # Nor through a proxy, and what the driver itself fetches from this computer does not go there either.
        proxy = "http://127.0.0.1:%d" % tcp.server_address[1]
        self.enterContext(patch.dict(os.environ, {
            **{name: proxy for kind in ("http", "https", "all") for name in (kind + "_proxy", kind.upper() + "_PROXY")},
            "NO_PROXY": "", "no_proxy": ""}))
        self.escapes = ESCAPES % {"port": tcp.server_address[1], "udp": udp.server_address[1]}

    def test_the_loop_page(self):
        step = Played("""<!doctype html><script>%s
            let result; window.__makers = { start() { result = escape(); }, next: async () => JSON.stringify([{ type: "end",
              error: { message: JSON.stringify(await result), code: null, from: null } }]) };</script>""" % self.escapes,
                      limits=(60.0, 120.0))
        came = json.loads(step.error)
        self.assertIn("call", came)
        self.assertEqual([name for name, how in came.items() if how == "IN"], [])
        self.assertEqual(self.seen, [])

    def test_a_played_page(self):
        page = "<!doctype html><body><script>%s\nwindow.__kit = { info: escape, view: away, basics: () => 7 };</script>"
        texts = 'const texts = ["data:text/html;base64,PGI+"'
        encoded = json.dumps(make_data_url((page % self.escapes).encode(), "text/html").partition(",")[2])
        size = len(encoded) - 2
        loop = asking(OPEN, play(page={"text": 0, "length": size}),
                      play(page={"text": 0, "length": size}, method="view", id=4),
                      play(page={"text": 0, "length": size}, method="basics", id=5)).replace(texts, "const texts = [" + encoded)
        step = Played(loop, limits=(60.0, 120.0))
        _job, _open, came, away, works = json.loads(step.error)
        came = json.loads(json.loads(came)["value"])
        self.assertIn("call", came)
        self.assertEqual([name for name, how in came.items() if how == "IN"], [])
        self.assertIn("error", json.loads(away))        # the page went away with its answer
        self.assertEqual(json.loads(works), {"value": "7"})
        self.assertEqual(self.seen, [])

    def test_a_held_page_has_one_address_and_only_for_a_moment(self):
        answers = {}

        async def look():
            with tempfile.TemporaryDirectory(prefix="nn-", dir="/tmp") as folder:
                browser = SealedBrowser("game", folder)
                try:
                    await browser.started
                    get = browser._fetcher.get

                    async def fetch(url, **options):
                        host, _, name = url.removeprefix("http://").partition("/")
                        for method, address in (("GET", "/"), ("GET", "/index.html"), ("GET", "/" + name[1:]), ("POST", "/" + name),
                                                ("GET", "/%2e%2e/" + name), ("GET", "/" + name)):
                            caller = http.client.HTTPConnection(host, timeout=10)
                            caller.request(method, address)
                            answers[method + address.replace(name, "NAME").replace(name[1:], "AME")] = caller.getresponse().status
                            caller.close()
                        answers["at"] = host
                        return await get(url, **options)
                    with patch.object(browser._fetcher, "get", fetch):
                        page = await browser.hold(b"<title>held</title>")
                    self.assertEqual(await page.body(), b"<title>held</title>")
                finally:
                    await browser.close()
        with patch.dict(os.environ, OUR_PAGES):
            asyncio.run(look())
        host, port = answers.pop("at").split(":")
        self.assertEqual(answers, {"GET/": 404, "GET/index.html": 404, "GET/AME": 404, "POST/NAME": 404, "GET/%2e%2e/NAME": 404,
                                   "GET/NAME": 200})
        with self.assertRaises(ConnectionRefusedError):
            socket.create_connection((host, int(port)), 5)
        self.assertEqual(self.seen, [])

    def test_a_download_does_not_reach_the_disk(self):
        page = """<!doctype html><a download="a.bin">a</a><script>window.__kit = { async info() {
            const a = document.querySelector("a"); a.href = URL.createObjectURL(new Blob([new Uint8Array(3e6)])); a.click();
            await new Promise((r) => setTimeout(r, 4000)); return "asked"; } };</script>"""
        encoded = make_data_url(page.encode(), "text/html").partition(",")[2]
        loop = asking(OPEN, [play(page={"text": 0, "length": len(encoded)}), CHAT]).replace(
            "data:text/html;base64,PGI+", encoded, 1)
        files = []

        def look(_body):        # while the page is open, because its files go with it
            time.sleep(3)
            files.extend(path.name for path in Path(folder).rglob("*") if path.is_file() and path.stat().st_size == 3_000_000)
            return ""
        with tempfile.TemporaryDirectory(prefix="nn-", dir="/tmp") as folder, patch("tempfile.tempdir", folder):
            step = Played(loop, look)
        self.assertIn("asked", step.error)
        self.assertEqual((len(step.chats), files), (1, []))


@needs_browser
class BrowserStartTest(unittest.TestCase):
    """How the browsers are started, seen by a program that stands in for Chromium. That is before the run."""

    def start(self, **env):
        with tempfile.TemporaryDirectory() as folder:
            program, seen = Path(folder, "chrome"), Path(folder, "seen")
            program.write_text('#!/bin/sh\n{ echo "$@"; env; } > "%s"\necho "No usable sandbox! Use --no-sandbox" >&2\n'
                               "exit 1\n" % seen)
            program.chmod(0o755)
            with patch.dict(os.environ, {"NANOODLE_CHROME": str(program), "MY_API_KEY": "k-1234", "DB_PASSWORD": "p-1234",
                                         **env}):
                if "NANOODLE_CHROME_NO_SANDBOX" not in env:
                    os.environ.pop("NANOODLE_CHROME_NO_SANDBOX", None)
                with patch("%s.OUR_PAGES" % __name__, {}):
                    step = Played()
            flags, _, environ = seen.read_text().partition("\n")
            return step, flags.split(), environ

    def test_one_that_cannot_be_reached_is_as_good_as_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder, "chrome")    # it goes on, but not at the other end of the pipes
            program.write_text("#!/bin/sh\nexec sleep 20 3>&- 4>&-\n")
            program.chmod(0o755)
            with patch.dict(os.environ, NANOODLE_CHROME=str(program)):
                for kind, title in (("game", "Game"), ("draw2d", "Draw 2D"), ("build3d", "Build 3D")):
                    with self.subTest(kind):
                        step = Played(kind=kind)
                        self.assertEqual((step.code, step.chats), ("missing-tool", []))
                        self.assertRegex(step.error, "^%s: Chromium did not start" % title)

    def test_a_stop_in_the_middle_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory(prefix="nn-", dir="/tmp") as temp, \
                self.assertNoLogs("asyncio"):
            program = Path(folder, "chrome")    # it never answers, and ends when nobody listens any more
            program.write_text("#!/bin/sh\nexec cat <&3 >/dev/null\n")
            program.chmod(0o755)
            for seconds in (0.1, 0.3, 0.6, 1.5):
                cancel = threading.Event()
                timer = threading.Timer(seconds, cancel.set)
                timer.start()
                self.addCleanup(timer.join)
                with self.subTest(seconds=seconds), patch.dict(
                        os.environ, NANOODLE_CHROME=str(program), TMPDIR=temp), patch("tempfile.tempdir", temp):
                    step = Played(cancel=cancel)
                    self.assertEqual((step.code, step.chats, os.listdir(temp)), ("cancelled", [], []))

    def test_the_sandbox_is_on_unless_told_otherwise(self):
        step, flags, environ = self.start()
        self.assertNotIn("--no-sandbox", flags)
        self.assertEqual((step.code, step.chats), ("missing-tool", []))
        self.assertRegex(step.error, "^Game: Chromium could not start its sandbox")
        self.assertNotIn("k-1234", environ)
        self.assertNotIn("p-1234", environ)
        for flag in ("--mute-audio", "--disable-gpu", "--webrtc-ip-handling-policy=disable_non_proxied_udp",
                     "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"):
            self.assertIn(flag, flags)
        self.assertIn("--host-resolver-rules=MAP * ~NOTFOUND", " ".join(flags))
        self.assertNotIn("--hide-scrollbars", flags)
        step, flags, _environ = self.start(NANOODLE_CHROME_NO_SANDBOX="1")
        self.assertIn("--no-sandbox", flags)
        self.assertEqual(step.code, "missing-tool")
        self.assertNotRegex(step.error, "sandbox on this computer")


def programs(read):
    """What ``read`` finds in /proc about each program that this one has started. One can end while it is looked at."""
    found = {}
    for pid in sorted(started_by(os.getpid())):
        with contextlib.suppress(OSError):
            found[pid] = read(Path("/proc/%d" % pid))
    return found


def helpers():
    """Playwright's helper programs, one for each browser."""
    return [pid for pid, name in programs(lambda folder: os.readlink(folder / "exe")).items() if name.endswith("/node")]


def browsers():
    """The main program of each Chromium: first that of the loop page, then that of the plays."""
    lines = programs(lambda folder: (folder / "cmdline").read_bytes())
    return [pid for pid, line in lines.items() if b"--remote-debugging-p" in line and b"--type=" not in line]


@needs_browser
@unittest.skipUnless(sys.platform == "linux", "reads /proc")
class StoppedStepTest(unittest.TestCase):
    """Whenever a step is stopped, no program of it goes on and no file of it stays."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.mkdtemp(prefix="nn-", dir="/tmp")
        cls.addClassCleanup(os.rmdir, cls.temp)

    def stopped(self, page, answer, when, limit=None):
        """Seconds from the stop to the end. ``when(seconds since the start)`` says that it is time. The own limit of the
        step begins after the check that Chromium starts."""
        cancel, began, seen, times = threading.Event(), time.monotonic(), set(), []

        def watch():
            while not cancel.is_set() and time.monotonic() < began + 60:
                seen.update(started_by(os.getpid()))
                if when and when(time.monotonic() - began):
                    times.append(time.monotonic())
                    cancel.set()
                time.sleep(0.02)
        watching = threading.Thread(target=watch)
        watching.start()
        with patch("tempfile.tempdir", self.temp), patch.dict(os.environ, TMPDIR=self.temp):
            step = Played(page, answer, cancel=None if limit else cancel, limits=(60.0, 120.0), rounds="0",
                          **({"timeoutMs": limit} if limit else {}))
        ended = time.monotonic()
        cancel.set()
        watching.join()
        self.assertEqual(step.code, "timeout" if limit else "cancelled")
        until = time.monotonic() + 3        # a killed program is gone a moment later
        while any(map(alive, seen)) and time.monotonic() < until:
            time.sleep(0.05)
        self.assertEqual([pid for pid in seen if alive(pid)], [])
        self.assertGreater(len(seen), 0)
        # Played has made and removed its own.
        self.assertEqual(os.listdir(self.temp), [])
        return (step.run.ms - limit) / 1000 if limit else ended - times[0]

    def test_at_any_moment(self):
        slow = "<!doctype html><script>setTimeout(() => { window.__makers = { start() {} }; }, 30_000);</script>"
        endless = "<!doctype html><script>for (;;);</script>"
        asked, silent = [], threading.Event()
        self.addCleanup(silent.set)

        def wait(_body):
            asked.append(time.monotonic())
            silent.wait(60)
            return ""

        def hang(_body):
            asked.append(time.monotonic())
            return fenced(ENDLESS)

        def asked_for(seconds):
            return lambda _since: bool(asked) and time.monotonic() > asked[0] + seconds

        def busy(since):        # as with a large page
            now = asked_for(1)(since)
            for pid in helpers() if now else ():
                os.kill(pid, signal.SIGSTOP)
            return now
        for name, page, answer, when, limit in (
                ("while it starts", None, None, lambda s: s > 0.7, None),
                ("while the loop page loads", slow, None, lambda s: s > 3, None),
                ("while the loop page computes", endless, None, lambda s: s > 3, None),
                ("while the model writes", None, wait, asked_for(0.1), None),
                ("while a game hangs", None, hang, asked_for(2), None),
                ("while Playwright is busy", None, hang, busy, None),
                ("at its own limit", None, hang, None, 6000)):
            with self.subTest(name):
                asked.clear()
                self.assertLess(self.stopped(page, answer, when, limit), 3.5)

    def killed(self, victim, after, said=None, **fields):
        """A game that hangs, while ``victim()`` is killed so many seconds after the model wrote it. ``said``: what
        the model writes instead."""
        def answer(_body):
            timer = threading.Timer(after, os.kill, (victim(), signal.SIGKILL))
            self.addCleanup(timer.join)
            timer.start()
            return said or fenced(ENDLESS)
        with patch("tempfile.tempdir", self.temp), patch.dict(os.environ, TMPDIR=self.temp):
            step = Played(chat=answer, **fields)
        self.assertEqual((step.run.cost_usd, len(step.chats)), (0.5, 1))
        self.assertEqual(os.listdir(self.temp), [])
        return step

    def test_no_repair_is_paid_for_once_the_browser_of_the_plays_has_ended(self):
        """A game does that with an answer of 300 MB: it ends Playwright's helper program for the plays."""
        for name, victim in ("the helper program", lambda: helpers()[-1]), ("Chromium", lambda: browsers()[-1]):
            for after in (0, 1):
                with self.subTest(name, after=after):
                    step = self.killed(victim, after)
                    self.assertRegex(step.out["report"], "(?s)^not finished.*\nstopped early: game: Chromium disconnected$")
                    self.assertIn("while (scene", step.out["game"].bytes().decode())

    def test_what_was_never_seen_or_not_changed_yet_fails(self):
        for said, message, fields in (
                (fenced(DRAWING).replace("html", "js"), "the drawing does not run", {"kind": "draw2d"}),
                (DIFF, "the change could not be made", {"game": GOOD})):
            with self.subTest(message):
                step = self.killed(lambda: browsers()[-1], 0, said, **fields)
                self.assertEqual(step.code, "media-failed")
                self.assertRegex(step.error, "%s: .*Chromium disconnected" % message)

    def test_the_browser_of_the_loop_page_ends(self):
        for after in (0, 1):
            with self.subTest(after=after):
                step = self.killed(lambda: browsers()[0], after)
                self.assertEqual((step.code, step.error), ("media-failed", "game: Chromium disconnected"))

    def test_from_a_terminal_while_an_answer_comes_in(self):
        """Ctrl-C goes to every program that the command started. SIGTERM goes to the command only."""
        for how in (signal.SIGINT, signal.SIGTERM):
            with (self.subTest(how=how), tempfile.TemporaryDirectory(prefix="nn-", dir="/tmp") as folder,
                  socket.create_server(("127.0.0.1", 0)) as server):
                temp, path = Path(folder, "temp"), Path(folder, "graph.json")
                temp.mkdir()
                path.write_text(json.dumps(graph()), "utf-8")
                server.settimeout(60)
                program = subprocess.Popen(
                    [sys.executable, "-m", "nanoodle", "run", str(path), "--json"], stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, start_new_session=True, env={
                        **os.environ, **OUR_PAGES, "PYTHONPATH": SRC, "TMPDIR": str(temp), "NANOGPT_API_KEY": "test-key",
                        "NANOGPT_BASE_URL": "http://127.0.0.1:%d" % server.getsockname()[1]})
                self.addCleanup(program.kill)
                caller = server.accept()[0]
                self.addCleanup(caller.close)
                caller.settimeout(10)
                caller.recv(1 << 20)
                caller.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\n\r\n"
                               b'data: {"choices":[{"delta":{"content":"```html"}}]}\n\n')
                time.sleep(0.5)
                seen = started_by(program.pid)
                self.assertGreater(len(seen), 6)
                began = time.monotonic()
                (os.killpg if how == signal.SIGINT else os.kill)(program.pid, how)
                answer = json.loads(program.communicate(timeout=20)[0])
                self.assertLess(time.monotonic() - began, 6)
                self.assertEqual((answer["errors"][0]["code"], answer["costExact"]), ("cancelled", False))
                self.assertEqual([pid for pid in seen if alive(pid)], [])
                self.assertEqual(os.listdir(temp), [])


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class PlaylistTest(unittest.TestCase):
    """A list of other files is no picture, sound or video. ffmpeg would open whatever it names."""

    LISTS = {"HLS": b"#EXTM3U\n#EXT-X-TARGETDURATION:9\nfile:///etc/passwd\n", "ffmpeg": b"ffconcat version 1.0\nfile '/etc/passwd'\n",
             "HLS after spaces": b"\xef\xbb\xbf\n  #extm3u\n", "DASH": b'<?xml version="1.0"?>\n<!-- hi --><MPD type="static">'}

    def test_no_step_hands_one_to_ffmpeg(self):
        from nanoodle import local_media as media
        still = lambda url: media.video_stills(url)    # noqa: E731
        steps = {
            "Game": still, "Trim audio": lambda url: media.trim_audio_to_wav(url, "0", "1"),
            "Extract audio": lambda url: media.extract_audio_to_wav(url, "0", "1"),
            "Video to frames": lambda url: media.extract_video_frames(url),
            "Combine": lambda url: media.concat_videos([url, url]),
            "Soundtrack": lambda url: media.mux_soundtrack(url, url),
            "a picture": lambda url: media.fit_image_jpeg(url, 512, 1000),
            "Depth Shift": lambda url: media.depth_shift_video(url, url),
        }
        for step, run in steps.items():
            for kind, data in self.LISTS.items():
                with (self.subTest(step=step, kind=kind), patch("nanoodle.local_media._start") as started,
                      self.assertRaises(NanoodleError) as caught):
                    run(make_data_url(data, "video/mp4"))
                self.assertEqual((caught.exception.code, started.call_count), ("media-failed", 0))
                if step not in ("a picture", "Depth Shift"):
                    self.assertRegex(str(caught.exception), "playlist")

    def test_no_file_is_a_script_to_ffmpeg(self):
        from nanoodle.local_media import _write_bytes
        with tempfile.TemporaryDirectory() as folder:
            for ending, name in (("avs", "a.bin"), ("AVS", "a.bin"), ("xyz", "a.xyz")):
                path = _write_bytes(folder, "a", b"Version()", "https://example.com/clip." + ending)
                self.assertEqual(os.path.basename(path), name)
            zero = _write_bytes(folder, "b", b"\0<MPD")
            self.assertTrue(re.search(r"b\.bin$", zero))


if __name__ == "__main__":
    unittest.main()
