"""Video lettering. The conformance kit checks the films themselves.

What its cases can't see: that the checks made before a run agree with the packaged modules, who the page's server
answers, how the two-minute limit moves, that a film that is stopped at any moment leaves nothing, and that a
longer film takes no more memory.
"""
import asyncio
import contextlib
import hashlib
import http.client
import io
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
import tracemalloc
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qsl

from nanoodle import NanoodleError, RunError, Workflow
from nanoodle.chromium import LIMIT_S, PageServer, _PageRequest
from nanoodle.engine import Engine
from nanoodle.iodef import SETTING_SPECS
from nanoodle.media import make_data_url
from nanoodle.page_drawing import ASSETS, drawing_page
from nanoodle.preflight import TIME_RE
from nanoodle.vlettering import _Film, check_film_words, check_finish

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_browser = unittest.skipUnless(os.environ.get("NANOODLE_TEST_RENDER3D") and HAS_FFMPEG,
                                    "requires Chromium and ffmpeg")
SRC = str(Path(__file__).resolve().parents[1] / "src")


def graph(video=None, **fields):
    nodes = [{"id": "x", "name": "Film", "type": "vlettering", "fields": {"text": "I", "aspect": "1:1", **fields}}]
    if not video:
        return {"nodes": nodes, "links": []}
    nodes.append({"id": "v", "type": "vupload", "fields": {"video": video}})
    return {"nodes": nodes, "links": [
        {"id": "l", "from": {"node": "v", "port": "video"}, "to": {"node": "x", "port": "video"}}]}


def film(**fields):
    return Workflow.from_dict(graph(**fields), api_key="")


def clip(seconds=1):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "clip.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:r=10:d=%s" % seconds,
                        "-pix_fmt", "yuv420p", str(path)], check=True, timeout=60)
        return make_data_url(path.read_bytes(), "video/mp4")


def refusal(check, value):
    try:
        check(value)
    except NanoodleError as error:
        return error.code


@needs_browser
class ChecksBeforeTheRunTest(unittest.TestCase):
    def ask(self, script, arg):
        """What a script on the drawing page returns."""
        with tempfile.TemporaryDirectory() as temp, patch("nanoodle.chromium._Page.ask", lambda page, _s, _a: {
                "value": page.evaluate(script, arg)}), drawing_page(
                "Test", {}, temp, cancel_check=lambda: None, deadline=time.monotonic() + 60) as run:
            return run(None, None)

    def test_the_finishes_are_the_websites_and_are_read_as_it_reads_them(self):
        names = ["", None, "  ", "42", 42, "Candy cane", "NORTHERN-LIGHTS", " light pen!", "velvet", "patchwork",
                 "gold leaf", "né on"]
        living, read = self.ask("""async names => {
            const { LIVING, finishKey } = await import('./lettering/card.mjs');
            return [[...LIVING], names.map(finishKey)];
        }""", names)
        known = ["patch", "thread", "inlay", *living]
        self.assertEqual(next(spec[4] for spec in SETTING_SPECS["vlettering"] if spec[0] == "finish"), known)
        for name, key in zip([*names, *known], [*read, *known], strict=True):
            with self.subTest(name=name):
                self.assertEqual(refusal(check_finish, name), None if key in known else "invalid-setting")

    def test_words_are_refused_early_only_when_the_film_refuses_them(self):
        texts = ["", None, " \n\t\u00a0\ufeff\u2028", "\u0007", "Hi", "[0:12] Hi", "0:12 a\n0:14 b",
                 "1:02:03,5 --> 1:02:04\nHi", "7:30 pm", "a\n\nb", "\u0661:\u0662 a"]
        for text, pages in zip(texts, self.ask("""async texts => {
            const { pagesFrom } = await import('./lettering/film.mjs');
            return texts.map(pagesFrom);
        }""", texts), strict=True):
            timed = bool(TIME_RE.search(text or ""))
            with self.subTest(text=text):
                if not timed:
                    self.assertEqual(refusal(check_film_words, text), None if pages else "missing-input")
                if any(one.get("from") is not None for one in pages):
                    self.assertTrue(timed)

    def test_late_words_are_refused_inside_an_asyncio_loop(self):
        async def main():
            film(text="[0:12] Hi", duration="3").run()
        with self.assertRaises(NanoodleError) as caught:
            asyncio.run(main())
        self.assertEqual(caught.exception.code, "invalid-input")


class PageServerTest(unittest.TestCase):
    def serve(self, **answers):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        song = Path(folder.name, "song")
        song.write_bytes(b"la")
        server = PageServer(ASSETS, {"/song": (song, "audio/wav")}, {"/" + name: answers[name] for name in answers})
        self.enterContext(server)
        return server

    def send(self, server, method, address, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
        self.addCleanup(connection.close)
        connection.request(method, address, body, headers)
        return connection.getresponse()

    def test_only_the_page_itself_may_send(self):
        got = []
        server = self.serve(film=lambda query, pieces: got.append((query, b"".join(pieces))))
        strangers = ({}, {"Origin": "null"}, {"Origin": "https://other.example"}, {"Origin": server.origin + "0"},
                     {"Origin": server.origin.replace("127.0.0.1", "localhost")}, {"Referer": server.origin + "/"})
        for headers in strangers:
            with self.subTest(headers=headers):
                self.assertEqual(self.send(server, "POST", "/film?width=2", b"x" * 100000, **headers).status, 404)
        self.assertEqual(got, [])
        self.assertEqual(self.send(server, "POST", "/other", b"x", Origin=server.origin).status, 404)
        self.assertEqual(self.send(server, "POST", "/film?width=2", b"picture", Origin=server.origin).status, 204)
        self.assertEqual(got, [({"width": "2"}, b"picture")])

    def test_only_the_files_of_the_page_can_be_read(self):
        server = self.serve()
        self.assertEqual(self.send(server, "GET", "/song").read(), b"la")
        page = self.send(server, "GET", "/page.html")
        self.assertEqual((page.status, page.getheader("Content-Type")), (200, "text/html"))
        for address in ("/", "/README.md", "/../vlettering.py", "/%2e%2e/vlettering.py", "//etc/passwd", "/film"):
            with self.subTest(address=address):
                self.assertEqual(self.send(server, "GET", address).status, 404)

    def test_requests_are_answered_at_the_same_time(self):
        together = threading.Barrier(4, timeout=10)     # nobody passes before all four are here

        def clip(_query, _pieces):
            yield b"begin"
            together.wait()
            yield b"end"
        server = self.serve(clip=clip, film=lambda _query, pieces: list(pieces) and together.wait() and None)
        streams = [self.send(server, "POST", "/clip", b"", Origin=server.origin) for _ in range(2)]
        for _ in range(2):
            threading.Thread(target=self.send, args=(server, "POST", "/film", b"x"),
                             kwargs={"Origin": server.origin}, daemon=True).start()
        self.assertEqual([stream.read() for stream in streams], [b"beginend"] * 2)

    def test_the_end_closes_what_is_still_being_sent(self):
        closed = threading.Event()

        def clip(_query, _pieces):
            try:
                while True:
                    yield b"x" * 65536
            finally:
                closed.set()
        with PageServer(ASSETS, {}, {"/clip": clip}) as server:
            self.send(server, "POST", "/clip", b"", Origin=server.origin)     # and nobody reads the answer
        self.assertTrue(closed.is_set())


class LimitTest(unittest.TestCase):
    """Each picture gives two more minutes. A quarter of a second stands in for them here."""

    def setUp(self):
        change = patch("nanoodle.chromium.LIMIT_S", 0.25)
        change.start()
        self.addCleanup(change.stop)
        self.engine = Engine("", "http://127.0.0.1:9", None)

    def ends(self, message):
        with self.assertRaises(NanoodleError) as caught:
            for _ in range(100):
                time.sleep(0.02)
                self.engine.check_cancel()
        self.assertEqual((caught.exception.code, str(caught.exception)), ("timeout", message))

    def test_every_sign_of_life_restarts_the_clock(self):
        with self.engine.drawing_limit("Video lettering") as alive:
            for _ in range(10):
                one = threading.Thread(target=alive)
                one.start()
                one.join()
                time.sleep(0.05)
                self.engine.check_cancel()
            self.ends("Video lettering: no new picture for two minutes")

    def test_without_one_it_is_the_limit_of_every_drawing(self):
        with self.engine.drawing_limit("Video lettering"):
            self.ends("Video lettering exceeded the two-minute limit")


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class FilmTest(unittest.TestCase):
    """What the page sends its requests to, without a page."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="nanoodle-test-")
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.film = self.enterContext(contextlib.closing(_Film(self.folder, None, lambda: None)))
        self.sent = 0

    def picture(self, size=64):
        row = bytes(range(4)) * size
        self.film.film({"width": str(size), "height": str(size), "fps": "30", "picture": str(self.sent)},
                       (row for _ in range(size)))
        self.sent += 1

    def test_an_older_request_for_a_picture_adds_nothing(self):
        def request(first):
            query = {"width": "4", "height": "4", "fps": "30", "picture": "0"}
            return self.film.film(query, first())

        def older():
            yield b"\1" * 40
            request(lambda: iter([b"\1" * 30, b"\1" * 34]))
            yield b"\2" * 24
        with patch.object(_Film, "_begin", lambda film, *_: setattr(film, "_encoder", Mock(stdin=io.BytesIO()))):
            request(older)
        self.assertEqual(self.film._encoder.stdin.getvalue(), b"\1" * 64)
        self.assertEqual(self.film._pictures, 1)

    def test_the_encoder_dies_in_the_middle(self):
        for _ in range(3):
            self.picture()
        self.film.check()
        self.film._encoder.kill()
        with self.assertRaises(OSError):
            for _ in range(200):
                self.picture()
        with self.assertRaises(NanoodleError) as caught:
            self.film.check()
        self.assertEqual(caught.exception.code, "media-failed")

    def test_a_longer_film_takes_no_more_memory(self):
        def most(pictures):
            tracemalloc.reset_peak()
            for _ in range(pictures):
                self.picture(512)       # 1 MB
            return tracemalloc.get_traced_memory()[1]
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        most(5)
        self.assertLess(max(most(5), most(100)), 1_000_000)
        self.assertEqual(self.film.finish(lambda: None), 110 / 30)

    def test_no_program_starts_after_the_end(self):
        self.film._clip = Mock(as_pictures=lambda fps: ["-f", "lavfi", "-i", "testsrc", "-f", "null", "-"])
        self.film.close()
        list(self.film.clip({"fps": "30"}, ()))
        self.assertEqual([p.poll() is None for p in self.film._programs], [False])


def listens(pid):
    """Has the program come so far that it answers a stop? On a busy computer that alone takes a second."""
    caught = re.search(r"SigCgt:\s*(\w+)", Path("/proc/%d/status" % pid).read_text())
    return int(caught[1], 16) >> (signal.SIGTERM - 1) & 1


def alive(pid):
    try:
        return Path("/proc/%d/stat" % pid).read_text().rpartition(")")[2].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


def started_by(pid):
    """The programs that ``pid`` started, and those that they started."""
    try:
        threads = list(Path("/proc/%d/task" % pid).iterdir())
    except (FileNotFoundError, ProcessLookupError):
        return []  # The process itself exited.
    found = []
    for thread in threads:
        try:
            children = (thread / "children").read_text().split()
        except (FileNotFoundError, ProcessLookupError):
            continue  # Only this thread exited. Check its siblings too.
        for child in map(int, children):
            found += [child, *started_by(child)]
    return found


class ProcessTreeTest(unittest.TestCase):
    def test_a_vanished_thread_does_not_hide_a_sibling_or_its_children(self):
        threads = [Path("exiting"), Path("live")]
        with (patch.object(Path, "iterdir", side_effect=[threads, threads, FileNotFoundError, []]),
              patch.object(Path, "read_text", side_effect=[FileNotFoundError, "2 3", ProcessLookupError, "4"])):
            self.assertEqual(started_by(1), [2, 4, 3])

    def test_inaccessible_processes_are_not_mistaken_for_exited_ones(self):
        with patch.object(Path, "iterdir", side_effect=PermissionError), self.assertRaises(PermissionError):
            started_by(1)


@needs_browser
class DrawnFilmTest(unittest.TestCase):
    def ends(self, wf, code, message):
        with self.assertRaises(RunError) as caught:
            wf.run(timeout=100)
        failed = caught.exception.result.nodes["x"]
        self.assertEqual((failed.code, str(failed.error)), (code, message))

    @contextlib.contextmanager
    def picture_limit(self, name, handler, seconds):
        """Shorten the picture deadline only after the browser reaches the chosen request."""
        step_limit, arrivals = Engine._step_limit_now, []

        def shortened(engine):
            limit = step_limit(engine)
            return (limit[0] - LIMIT_S + seconds, limit[1]) if limit and arrivals else limit

        def receive(*args):
            arrivals.append(time.monotonic())
            return handler(*args)

        with patch.object(Engine, "_step_limit_now", shortened), patch.object(_Film, name, receive):
            yield arrivals
        self.assertTrue(arrivals)

    def test_a_film_that_takes_longer_than_the_limit(self):
        real = _Film.film

        def slow(self, query, pieces):
            time.sleep(1)
            real(self, query, pieces)
        events = []
        with self.picture_limit("film", slow, 9) as arrivals:
            result = film(duration="0.4").run(on_progress=events.append)
        self.assertGreater(arrivals[-1] - arrivals[0], 9)
        self.assertGreater(time.monotonic() - arrivals[0], 12)
        self.assertEqual(result["Film"].bytes()[4:8], b"ftyp")
        self.assertTrue(all(event["message"] == "drawing… %d%%" % event["percent"]
                            for event in events if event["type"] == "node-note"))

    def test_a_stuck_film_ends(self):
        def block(page, *_):
            end = time.monotonic() + 60  # Bound cleanup even if closing the film breaks.
            while not page._closed and time.monotonic() < end:
                time.sleep(0.02)

        for name in ("film", "clip"):
            with self.subTest(name), self.picture_limit(name, block, 0):
                self.ends(film(video=clip() if name == "clip" else None, duration="1"), "timeout",
                          "Video lettering: no new picture for two minutes")

    def test_the_encoder_dies_while_the_page_draws(self):
        real = _Film.film

        def dying(self, query, pieces):
            real(self, query, pieces)
            if self._pictures == 3:
                self._encoder.kill()
        with patch.object(_Film, "film", dying):
            with self.assertRaises(RunError) as caught:
                film(duration="3").run()
        self.assertEqual(caught.exception.result.nodes["x"].code, "media-failed")

    def test_a_picture_whose_request_breaks_off_is_sent_again_and_the_film_is_the_same(self):
        # The connection is cut once for each of these pictures: before its first byte, when all of it is there, and
        # in the middle. The first pictures of this finish differ enough to tell them apart in the film.
        def drawn():
            return hashlib.sha256(film(duration="0.2", finish="marquee").run()["Film"].bytes()).hexdigest()
        whole, cuts, broken = drawn(), {"0": "before", "1": "after", "3": "between"}, []
        answer, head, pieces = _PageRequest.do_POST, _PageRequest._head, _PageRequest._pieces

        def hang_up(request):
            request.close_connection = True
            request.connection.shutdown(socket.SHUT_RDWR)

        def cut_answer(request):
            number = dict(parse_qsl(request.path.partition("?")[2])).get("picture")
            request.cut = cuts.pop(number, None)
            if request.cut:
                broken.append(number)
            if request.cut == "before":
                return hang_up(request)
            answer(request)

        def cut_head(request, *args, **more):
            if getattr(request, "cut", None) == "after":
                hang_up(request)
            head(request, *args, **more)

        def cut_pieces(request):
            for piece in pieces(request):
                yield piece
                if request.cut == "between":
                    hang_up(request)
        with patch.multiple(_PageRequest, do_POST=cut_answer, _head=cut_head, _pieces=cut_pieces):
            self.assertEqual(drawn(), whole)
        self.assertEqual(broken, ["0", "1", "3"])

    @unittest.skipUnless(sys.platform == "linux", "reads /proc")
    def test_the_browser_keeps_no_picture(self):
        # Playwright used to keep a copy of every picture that the page sent, in its own program too.
        sizes, done = [], threading.Event()

        def look():
            while not done.wait(0.2):
                total = 0
                for pid in started_by(os.getpid()):
                    with contextlib.suppress(OSError):
                        if "ffmpeg" not in Path("/proc/%d/cmdline" % pid).read_text():
                            total += int(Path("/proc/%d/statm" % pid).read_text().split()[1]) * 4096
                sizes.append(total)
        watching = threading.Thread(target=look)
        seen = []

        def event(event):
            if "percent" in event:
                seen.append(len(sizes))
        watching.start()
        try:
            film(duration="5").run(on_progress=event)       # 150 pictures of 4.7 MB
        finally:
            done.set()
            watching.join()
        self.assertLess(max(sizes[seen[1]:]) - max(sizes[:seen[1]]), 200_000_000)


@needs_browser
@unittest.skipUnless(sys.platform == "linux", "reads /proc")
class StoppedFilmTest(unittest.TestCase):
    """Whenever a film is stopped, no program of it goes on and no file of it stays."""

    def stop(self, seconds, how):
        with tempfile.TemporaryDirectory(prefix="nanoodle-test-") as folder:
            temp, path = Path(folder, "temp"), Path(folder, "graph.json")
            temp.mkdir()
            limit = {"timeoutMs": round(seconds * 1000)} if how == "step limit" else {}
            path.write_text(json.dumps(graph(video=self.clip, text="Hi\n\nyou", finish="neon", **limit)), "utf-8")
            program = subprocess.Popen(
                [sys.executable, "-m", "nanoodle", "run", str(path), "--json", "--out", str(Path(folder, "out")),
                 *(("--timeout-ms", str(round(seconds * 1000))) if how == "run limit" else ())],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
                env={**os.environ, "PYTHONPATH": SRC, "TMPDIR": str(temp)})
            self.addCleanup(program.kill)
            seen, began, ready = set(), time.monotonic(), None
            while program.poll() is None and time.monotonic() < began + 60:
                seen.update(started_by(program.pid))
                ready = ready or (listens(program.pid) and time.monotonic())
                if isinstance(how, signal.Signals) and ready and time.monotonic() > ready + seconds:
                    # A terminal sends Ctrl-C to every program that the command started too.
                    (os.killpg if how == signal.SIGINT else os.kill)(program.pid, how)
                    how = "sent"
                time.sleep(0.02)
            answer = json.loads(program.communicate(timeout=20)[0])
            code = answer["errors"][0]["code"]
            self.assertEqual(code, "cancelled" if how == "sent" else "timeout")
            self.assertEqual([pid for pid in seen if alive(pid)], [])
            self.assertEqual(os.listdir(temp), [])
            return len(seen)

    def test_nothing_is_left(self):
        type(self).clip = clip()
        for how in (signal.SIGINT, signal.SIGTERM, "step limit", "run limit"):
            started = 0
            for seconds in (0.8, 2, 3.5, 5):
                with self.subTest(how=how, seconds=seconds):
                    started = max(started, self.stop(seconds, how))
            self.assertGreater(started, 5)      # else it never came to a drawing


if __name__ == "__main__":
    unittest.main()
