"""Lettering and Texture maker recipes. The pictures themselves are checked by the conformance kit.

What its cases can't see: that the checks made before a browser runs agree with the packaged
modules, that a stopped browser is gone, that equal recipes are drawn once, and what the wheel holds.
"""
import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unicodedata
import unittest
from pathlib import Path
from unittest.mock import patch

from nanoodle import NanoodleError, RunError, Workflow
from nanoodle.chromium import main_process, open_page, browser_folder
from nanoodle.drawing_turns import _LINE
from nanoodle.engine import Engine
from nanoodle.media import make_data_url
from nanoodle.page_drawing import ASSETS, NO_WORDS, TOO_MANY_LETTERS, check_words, draw_texture
from nanoodle.pictures import resize_crop_image
from nanoodle.texture_recipe import texture_recipe
from tests.test_vlettering import alive, started_by

needs_browser = unittest.skipUnless(os.environ.get("NANOODLE_TEST_RENDER3D"), "requires Chromium")
FIRST = {"v": 1, "a": 50, "b": -1, "mix": 0, "seed": 1, "size": 256}
OWN = "A" * 43
SECOND = {"v": 2, "a": 50, "b": OWN, "pattern": 0.2, "surface": 1, "wear": 3, "seed": 0, "size": 512}
THIRD = {**SECOND, "v": 3}


def workflow(*nodes):
    return Workflow.from_dict({"nodes": list(nodes), "links": []}, api_key="")


def recipe_step(node_id, recipe, **fields):
    return {"id": node_id, "type": "upload", "fields": {"texture": recipe, **fields}}


def recipes():
    """Good and bad ones: each field of a good recipe with each of these values."""
    values = [None, float("nan"), float("inf"), True, "", "1", [1], {}, -2, -1, -0.0, 0, 0.5, 1, 1.0, 2, 3, 3.5, 50, 50.0,
              256, 512, 1023, 1024, 4294967295, 4294967296, OWN, OWN * 2, OWN * 3, OWN + "\n", "A" * 42 + "B", "*" * 42 + "A"]
    out = [None, 0, "x", []]
    for base in (FIRST, SECOND, THIRD):
        for key in (*base, "other"):
            out += [{**base, key: value} for value in values]
            out.append({name: value for name, value in base.items() if name != key})
    return out


@contextlib.contextmanager
def page(**limits):
    limits = {"cancel_check": lambda: None, "deadline": time.monotonic() + 60, **limits}
    with tempfile.TemporaryDirectory() as temp, open_page("Test", ASSETS, "page.html", {}, temp, **limits) as opened:
        yield opened


class ChecksBeforeTheRunTest(unittest.TestCase):
    def test_only_good_recipes_count(self):
        self.assertEqual(texture_recipe({**FIRST, "note": "x"}), FIRST)
        self.assertEqual(texture_recipe({**FIRST, "a": 50.0, "b": 50, "mix": -0.0}), FIRST)
        self.assertEqual(texture_recipe(SECOND), SECOND)
        self.assertEqual(texture_recipe(THIRD), THIRD)
        self.assertIsNone(texture_recipe({**THIRD, "v": 4}))
        for bad in ({"v": 3}, {"v": True}, {"a": -1}, {"a": 1024}, {"a": OWN}, {"b": None}, {"mix": 1.1}, {"seed": 0.5},
                    {"seed": 2 ** 32}, {"size": 300}, {"size": "256"}):
            with self.subTest(bad=bad):
                self.assertIsNone(texture_recipe({**FIRST, **bad}))
        good = [r for r in map(texture_recipe, recipes()) if r]
        self.assertTrue(50 < len(good) < len(recipes()) / 2, len(good))
        for recipe in good:     # what is written into the page and compared between steps has one spelling
            self.assertFalse([v for v in recipe.values() if isinstance(v, float) and v.is_integer()], recipe)

    def test_words(self):
        for text, message in (
                ("", NO_WORDS), (None, NO_WORDS), (" \t\x07\r\n\u2028\u00a0\ufeff", NO_WORDS),
                ("x" * 120, None), ("x" * 121, TOO_MANY_LETTERS), ("ab " * 40 + "a", TOO_MANY_LETTERS),
                ("1\n2\u20283\u20294\n\n5\n6", None), ("1\n2\n3\n4\n5\n6\n7", TOO_MANY_LETTERS),
                ("x" * 60 + "   \t  " + "y" * 59 + "  ", None), ("x" * 60 + "\r\n" + "y" * 60, None),
                ("\U0001f600" * 120, None)):
            with self.subTest(text=text):
                if message is None:
                    check_words(text)
                    continue
                with self.assertRaises(NanoodleError) as caught:
                    check_words(text)
                self.assertEqual(str(caught.exception), message)
                self.assertEqual(caught.exception.code, "missing-input" if message == NO_WORDS else "invalid-input")

    def test_letters_typed_in_parts_are_not_refused_early(self):
        composed = 0
        for number in range(sys.maxunicode + 1):
            if 0xac01 <= number <= 0xd7a3 and number % 97:     # Hangul has thousands that are alike
                continue
            letter = chr(number)
            parts = unicodedata.normalize("NFD", letter)
            if parts == letter or unicodedata.normalize("NFC", parts) != letter:
                continue
            composed += 1
            words = parts * 120
            if len(unicodedata.normalize("NFC", words)) <= 120:
                check_words(words)
        self.assertGreater(composed, 1000)

    def test_inspection_without_a_browser(self):
        with patch("nanoodle.chromium._playwright", side_effect=AssertionError("launched while inspecting")):
            wf = workflow(recipe_step("u", {**FIRST, "note": "x"}), {"id": "l", "type": "lettering", "fields": {}})
        self.assertEqual([spec.default for spec in wf.inputs], [FIRST, None])
        self.assertEqual([(s.field, s.kind) for s in wf.settings],
                         [("font", "select"), ("finish", "select"), ("x", "number"), ("y", "number"),
                          ("color", "color"), ("backing", "select"), ("backgroundColor", "color"), ("shape", "select")])

    def test_the_package_has_every_asset(self):
        root = Path(__file__).resolve().parents[1]
        settings = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        source = root / "src" / "nanoodle"
        packed = {path for pattern in settings["tool"]["setuptools"]["package-data"]["nanoodle"]
                  for path in source.glob(pattern)}
        for folder in ("page_assets", "render3d_assets"):
            files = {path for path in (source / folder).rglob("*") if path.is_file()}
            self.assertGreater(len(files), 3)
            self.assertEqual(files - packed, set())


class EqualRecipesTest(unittest.TestCase):
    """One drawing serves all steps of a run that have the same recipe."""

    def run_with(self, draw, *nodes, **options):
        with patch("nanoodle.chromium.require_browser"), patch("nanoodle.page_drawing._draw", side_effect=draw) as drawn:
            try:
                return workflow(*nodes).run(**options), drawn.call_count
            except RunError as error:
                return error.result, drawn.call_count

    def test_drawn_once(self):
        def draw(step, job, recipe, files, temp, **limits):
            time.sleep(0.2)
            return "data:image/jpeg;base64,/9j/" + ("AAAA" if recipe["seed"] == 1 else "BBBB")
        result, drawn = self.run_with(draw, recipe_step("a", FIRST), recipe_step("b", {**FIRST, "b": 50, "note": "x"}),
                                      recipe_step("c", {**FIRST, "seed": 2}))
        self.assertEqual(drawn, 2)
        a, b, c = (result.nodes[key].out["image"].url for key in "abc")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_a_failure_is_shared_too(self):
        def draw(*args, **limits):
            time.sleep(0.2)
            raise NanoodleError("no picture", code="media-failed")
        result, drawn = self.run_with(draw, recipe_step("a", FIRST), recipe_step("b", FIRST))
        self.assertEqual(drawn, 1)
        self.assertEqual([(result.nodes[key].status, result.nodes[key].code) for key in "ab"], [("error", "media-failed")] * 2)

    def test_a_waiting_step_draws_when_the_first_is_stopped(self):
        started, stop = threading.Event(), threading.Event()

        class Step:
            drawings, shared = {}, Engine.shared

            def __init__(self, stopped=None):
                self.stopped = stopped

            def cancelled(self):
                return self.stopped is not None and self.stopped.is_set()

            def check_cancel(self):
                if self.cancelled():
                    raise NanoodleError("stopped")

            @contextlib.contextmanager
            def drawing_turn(self, step):
                yield {"cancel_check": self.check_cancel, "deadline": None}

        def draw(*args, cancel_check, **limits):
            if started.is_set():
                return "picture"
            started.set()
            stop.wait(10)
            cancel_check()

        answers = {}

        def work(name, step):
            try:
                answers[name] = draw_texture(step, FIRST)
            except NanoodleError as error:
                answers[name] = str(error)

        with patch("nanoodle.page_drawing._draw", side_effect=draw) as drawn:
            first = threading.Thread(target=work, args=("first", Step(stop)))
            first.start()
            self.assertTrue(started.wait(10))
            waiting = threading.Thread(target=work, args=("waiting", Step()))
            waiting.start()
            time.sleep(0.2)
            self.assertEqual(drawn.call_count, 1)
            stop.set()
            first.join(10)
            waiting.join(10)
        self.assertEqual(answers, {"first": "stopped", "waiting": "picture"})
        self.assertEqual(drawn.call_count, 2)


class TurnsTest(unittest.TestCase):
    """Drawings take turns, also those of different runs."""

    def setUp(self):
        self.turns, self.go, self.ended = [], threading.Event(), []
        change = patch("nanoodle.page_drawing._draw", side_effect=self.draw)
        change.start()
        self.addCleanup(change.stop)
        change = patch("nanoodle.chromium.require_browser")
        change.start()
        self.addCleanup(change.stop)
        self.addCleanup(self.go.set)

    def draw(self, step, *_args, cancel_check, deadline):
        self.turns.append(("start", step, time.monotonic() + 119 < deadline))
        while not self.go.wait(0.02):
            cancel_check()
        self.turns.append(("end", step))
        raise NanoodleError("no picture", code="media-failed")

    def begin(self, name, node, **options):
        """A run on a thread of its own, once the one before it waits or draws."""
        def run():
            with self.assertRaises(RunError) as caught:
                workflow({"id": "a", "name": name, **node}).run(**options)
            self.ended.append((name, caught.exception.code))
        thread = threading.Thread(target=run)
        thread.start()
        until = time.monotonic() + 30
        while len(_LINE) + len(self.ended) < self.begun + 1 and time.monotonic() < until:
            time.sleep(0.01)
        self.begun += 1
        return thread

    begun = 0

    def test_in_the_order_in_which_they_were_asked_for_with_a_clock_only_for_the_one_that_draws(self):
        code, cancel = {"type": "qr", "fields": {"text": "I", "look": "hedge"}}, threading.Event()
        words = {"type": "lettering", "fields": {"text": "I"}}
        runs = [self.begin("words", words), self.begin("stopped", code, cancel=cancel),
                self.begin("late", {"type": "lettering", "fields": {"text": "I", "timeoutMs": 50}}),
                self.begin("code", code), self.begin("texture", recipe_step("a", FIRST))]
        cancel.set()
        for run in runs[1:3]:
            run.join(30)
        self.assertEqual(sorted(self.ended), [("late", "timeout"), ("stopped", "cancelled")])
        self.assertEqual(self.turns, [("start", "Lettering", True)])
        self.go.set()
        for run in runs:
            run.join(30)
        self.assertEqual(sorted(self.ended[2:]), [(name, "media-failed") for name in ("code", "texture", "words")])
        self.assertEqual(self.turns, [turn for step in ("Lettering", "QR code", "Texture recipe")
                                      for turn in (("start", step, True), ("end", step))])
        self.assertEqual(_LINE, [])


@unittest.skipUnless(hasattr(socket, "AF_UNIX") and os.name == "posix", "sockets with a path")
class LockFolderTest(unittest.TestCase):
    def test_chromium_keeps_its_lock_in_the_folder_of_the_step_when_the_path_of_a_socket_can_be_that_long(self):
        def fits(folder):
            lock = Path(folder, "org.chromium.Chromium.XXXXXX")
            lock.mkdir(parents=True)
            with socket.socket(socket.AF_UNIX) as end:
                try:
                    end.bind(str(lock / "SingletonSocket"))
                except OSError:
                    return False
            return True
        with tempfile.TemporaryDirectory(dir="/tmp") as root:
            for length in range(50, 70):
                for letter in ("x", "ø"):
                    folder = root + "/" + letter * (length - len(root) - 1)
                    with self.subTest(length=length, letter=letter):
                        with browser_folder(folder) as chosen:
                            self.assertEqual(chosen == folder, fits(folder))
                            if chosen != folder:
                                self.assertTrue(fits(chosen))
                                self.assertEqual(Path(chosen).stat().st_mode & 0o077, 0)
                        if chosen != folder:
                            self.assertFalse(Path(chosen).exists())


class ExitTest(unittest.TestCase):
    def test_a_program_that_exits_waits_for_a_browser(self):
        # A run that ran out of time goes on without its steps, whose threads end with the program.
        script = """if True:
            import threading, time
            from nanoodle.local_media import browser_in_use
            opened = threading.Event()
            def step():
                with browser_in_use():
                    opened.set()
                    time.sleep(1)
                    print("closed", flush=True)
            threading.Thread(target=step, daemon=True).start()
            opened.wait()
        """
        source = str(Path(__file__).resolve().parents[1] / "src")
        done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30,
                              env={**os.environ, "PYTHONPATH": source})
        self.assertEqual((done.returncode, done.stdout), (0, "closed\n"), done.stderr)


@needs_browser
class BrowserTest(unittest.TestCase):
    def test_recipes_are_read_as_the_packaged_texture_maker_reads_them(self):
        source = (ASSETS / "texture" / "recipe.mjs").read_text(encoding="utf-8")
        original = re.search(r"^function textureRecipe.*?\n}\n", source, re.S | re.M)[0]
        tried = recipes()
        with page() as opened:
            expected = opened.evaluate("""recipes => {
                %s
                return recipes.map(recipe => JSON.stringify(textureRecipe(recipe)));
            }""" % original, tried)
        for recipe, answer in zip(tried, expected, strict=True):
            with self.subTest(recipe=recipe):
                self.assertEqual(texture_recipe(recipe), json.loads(answer))

    def test_words_are_refused_early_only_when_the_drawing_refuses_them(self):
        texts = ["", " \t\x07\r\n\u2028\u00a0\ufeff", "x" * 120, "x" * 121, "ab " * 40 + "a", "1\n2\u20283\u20294\n\n5\n6",
                 "1\n2\n3\n4\n5\n6\n7", "x" * 60 + "\r\n" + "y" * 60, "e\u0301" * 120, "e\u0301" * 121]
        with page() as opened:
            expected = opened.evaluate("""async texts => {
                const { linesFor } = await import('./lettering/lettering.mjs');
                return texts.map(text => {
                    try { linesFor(text, s => s.length, () => 1); return null; } catch (error) { return error.message; }
                });
            }""", texts)
        for text, message in zip(texts, expected, strict=True):
            with self.subTest(text=text):
                try:
                    check_words(text)
                    early = None
                except NanoodleError as error:
                    early = str(error)
                self.assertEqual(early, message)

    def test_words_in_the_middle_or_without_a_place_are_the_same_picture_to_the_byte(self):
        plain, *others = (workflow({"id": "l", "type": "lettering", "fields": {"text": "I", **place}}).run()["l"].url
                          for place in ({}, {"x": "", "y": None}, {"x": 50, "y": "50"}, {"x": 50, "y": 51}))
        self.assertEqual([picture == plain for picture in others], [True, True, False])

    def test_a_page_that_chromium_drops_because_a_network_came_or_went_is_opened_again(self):
        from playwright.sync_api import Error, Page
        goto, opened = Page.goto, []

        def dropped_once(page, *args, **options):
            opened.append(args)
            if len(opened) == 1:
                raise Error("Page.goto: net::ERR_NETWORK_CHANGED at " + args[0])
            return goto(page, *args, **options)
        with patch.object(Page, "goto", dropped_once), page() as again:
            self.assertEqual(again.evaluate("1 + 1"), 2)
        self.assertEqual(len(opened), 2)

    @unittest.skipUnless(sys.platform == "linux", "reads /proc")
    def test_chromium_ends_by_itself_when_the_command_is_killed(self):
        def program(pid):
            with contextlib.suppress(FileNotFoundError, ProcessLookupError):
                return Path("/proc/%d/cmdline" % pid).read_text()
            return ""
        with tempfile.TemporaryDirectory() as folder:
            graph = Path(folder, "graph.json")
            graph.write_text(json.dumps({"nodes": [{"id": "n", "type": "lettering", "fields": {"text": "Hi"}}], "links": []}))
            command = subprocess.Popen(
                [sys.executable, "-m", "nanoodle", "run", str(graph), "--json"], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env={**os.environ, "TMPDIR": folder,
                                                "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
            try:
                until = time.monotonic() + 60
                while True:
                    programs = started_by(command.pid)
                    if any("--remote-debugging-pipe" in program(pid) for pid in programs):
                        break  # Keep the snapshot that actually contains Chromium.
                    self.assertIsNone(command.poll())
                    self.assertLess(time.monotonic(), until, "Chromium did not start within 60 seconds")
                    time.sleep(0.02)
            finally:
                command.kill()
                command.wait(timeout=20)
            until = time.monotonic() + 20
            while any(map(alive, programs)) and time.monotonic() < until:
                time.sleep(0.02)
            left = [pid for pid in programs if alive(pid)]
            for pid in left:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
        self.assertEqual(left, [])

    def test_draws_inside_an_asyncio_loop(self):
        async def main():
            return workflow({"id": "l", "name": "Sign", "type": "lettering", "fields": {"text": "Hi"}},
                            recipe_step("u", FIRST)).run()
        result = asyncio.run(main())
        for key in ("Sign", "u"):
            self.assertEqual(result[key].bytes()[:3], b"\xff\xd8\xff")
        self.assertEqual(result.cost_usd, 0)


@needs_browser
class EndedBrowserTest(unittest.TestCase):
    """Every step that draws here says why it failed, and none waits for a browser that has gone. test_makers.py has the
    steps with a chat model."""

    SVG = make_data_url(b'<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>', "image/svg+xml")
    STEPS = {
        "Render 3D": ({"type": "render3d", "fields": {}}, "mupload", "model",
                      make_data_url(b'{"asset":{"version":"2.0"}}', "model/gltf+json")),
        "Lettering": ({"type": "lettering", "fields": {"text": "Hi"}},),
        "Video lettering": ({"type": "vlettering", "fields": {"text": "Hi"}},),
        "QR code": ({"type": "qr", "fields": {"text": "Hi", "look": "moss"}},),
        "Texture recipe": (recipe_step("x", FIRST),),
        "SVG drawing": ({"type": "resize", "fields": {"width": 4}}, "upload", "image", SVG),
    }

    def failure(self, step, source=None, port=None, file=None):
        nodes, links = [{"id": "x", **step}], []
        if source:
            nodes.append({"id": "s", "type": source, "fields": {port: file}})
            links.append({"from": {"node": "s", "port": port}, "to": {"node": "x", "port": port}})
        with self.assertRaises(RunError) as caught:
            Workflow.from_dict({"nodes": nodes, "links": links}, api_key="").run()
        return caught.exception.result.nodes["x"]

    @unittest.skipIf(os.name == "nt", "a shell script stands in for Chromium")
    def test_one_that_does_not_start_or_cannot_be_reached_is_as_good_as_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            deaf = Path(folder, "chromium")     # it goes on, but not at the other end of the pipes
            deaf.write_text("#!/bin/sh\nexec sleep 20 3>&- 4>&-\n")
            deaf.chmod(0o755)
            for program in (shutil.which("false"), str(deaf)):
                for name, step in self.STEPS.items():
                    with self.subTest(name, program=program), patch.dict(os.environ, NANOODLE_CHROME=program):
                        failed = self.failure(*step)
                        self.assertEqual(failed.code, "missing-tool")
                        self.assertRegex(str(failed.error), "^%s: Chromium did not start. This step needs Chromium" % name)

    def test_one_that_ends_in_the_middle(self):
        def killed(answer):
            pid = main_process(answer)
            timer = threading.Timer(after, os.kill, (pid, signal.SIGKILL))
            self.addCleanup(timer.join)
            timer.start()
            return pid
        for name, step in self.STEPS.items():
            for after in (0, 0.05, 0.1):    # new_page() of Playwright would never return in some
                with self.subTest(name, after=after), patch("nanoodle.chromium.main_process", killed):
                    failed = self.failure(*step)
                    self.assertEqual((failed.code, str(failed.error)), ("media-failed", name + ": Chromium disconnected"))


@needs_browser
@unittest.skipIf(os.name == "nt", "a shell script stands in for Chromium")
class StoppedBrowserTest(unittest.TestCase):
    """The program never answers, so only the limit can end the step."""

    def setUp(self):
        folder = tempfile.mkdtemp(prefix="nanoodle-test-")
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.temp, self.log, program = (os.path.join(folder, name) for name in ("temp", "log", "chromium"))
        os.mkdir(self.temp)
        with open(program, "w", encoding="utf-8") as file:
            file.write("#!/bin/sh\necho $$ >> '%s'\nexec sleep 600\n" % self.log)
        os.chmod(program, 0o755)
        for change in (patch.dict(os.environ, {"NANOODLE_CHROME": program, "TMPDIR": self.temp}),
                       patch.object(tempfile, "tempdir", self.temp)):
            change.start()
            self.addCleanup(change.stop)

    def check(self, message, *nodes, **options):
        with self.assertRaises(RunError) as caught:
            workflow(*nodes).run(**options)
        failed = next(iter(caught.exception.result.nodes.values()))
        self.assertEqual((failed.status, failed.code), ("error", "timeout"))
        self.assertIn(message, str(failed.error))
        self.assert_gone()

    def assert_gone(self):
        with open(self.log, encoding="utf-8") as file:
            pids = [int(line) for line in file]
        self.assertEqual(len(pids), 1)
        with self.assertRaises(ProcessLookupError):
            os.kill(pids[0], 0)
        self.assertEqual(os.listdir(self.temp), [])

    def test_the_limit_of_the_step(self):
        self.check("5000", {"id": "l", "type": "lettering", "fields": {"text": "Hi", "timeoutMs": 5000}})

    def test_the_two_minute_limit(self):
        with patch("nanoodle.chromium.LIMIT_S", 5):
            self.check("Lettering exceeded the two-minute limit",
                       {"id": "l", "type": "lettering", "fields": {"text": "Hi"}})

    def test_the_two_minute_limit_of_a_recipe(self):
        with patch("nanoodle.chromium.LIMIT_S", 5):
            self.check("Texture recipe exceeded the two-minute limit", recipe_step("u", FIRST))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is not on PATH")
    def test_the_run_can_be_stopped_during_the_check_before_it(self):
        for code, limits in (("timeout", {"timeout_ms": 6000}), ("cancelled", {"cancel": threading.Event()})):
            if code == "cancelled":
                threading.Timer(6, limits["cancel"].set).start()
            began = time.monotonic()
            with self.subTest(code), self.assertRaises(RunError) as caught:
                workflow({"id": "l", "type": "vlettering", "fields": {"text": "[0:12] Hi"}}).run(**limits)
            self.assertEqual(caught.exception.code, code)
            self.assertLess(time.monotonic() - began, 20)
            if code == "timeout":       # a program that starts can't be interrupted, only given less time
                self.assert_gone()

    def test_the_two_minute_limit_of_an_svg(self):
        with patch("nanoodle.page_drawing.LIMIT_S", 1.5), self.assertRaises(NanoodleError) as caught:
            resize_crop_image(make_data_url(b"<svg/>", "image/svg+xml"), "fit", 10, 0)
        self.assertEqual((caught.exception.code, str(caught.exception)),
                         ("timeout", "SVG drawing exceeded the two-minute limit"))
        self.assert_gone()


if __name__ == "__main__":
    unittest.main()
