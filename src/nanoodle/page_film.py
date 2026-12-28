"""Stream the frames from page_assets/film-out.mjs to ffmpeg, one raw picture at a time.
Video lettering also reads a clip and writes a soundtrack through its own two requests.
"""
import contextlib
import math
import os
import subprocess
import threading
from collections import deque
from pathlib import Path

from .chromium import PageServer
from .errors import NanoodleError
from .fields import number_of
from .local_media import _QUIET, _end, _exit_error, _start, h264_args
from .media import make_data_url
from .page_drawing import ASSETS, drawing_page, read_picture

_TO_BT709 = "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"
_BT709 = ("-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709")
FAST_START = ("-movflags", "+faststart")


def pictures_for(folder, files, wired, names, fetcher):
    """The addresses of the wired pictures on the page's server."""
    pictures = {}
    for name in names:
        if wired.get(name):
            data, mime = read_picture(name, wired[name], fetcher)
            # From an address an SVG with HTML inside makes the canvas unreadable.
            if mime == "image/svg+xml":
                pictures[name] = make_data_url(data, mime)
            else:
                path = Path(folder, name)
                path.write_bytes(data)
                pictures[name] = "/" + name
                files[pictures[name]] = path, mime
    return pictures


class PageFilm(object):
    """What the page sends its requests to, on several threads at once. page_assets/README.md describes them."""

    def __init__(self, folder, alive, *, extra=()):
        self.folder = folder
        self.silent = os.path.join(folder, "silent.mp4")
        self._errors = Path(folder, "encoder.txt")
        self._programs = []
        self._closed = False
        self._encoder = None
        self._fps = self._pictures = 0
        self._taken = 0             # bytes of the next picture that ffmpeg has already
        self._request = None        # the newest one with a picture
        self._writing = threading.Lock()
        self.percents = deque()     # what the page says of its progress, for the step's own thread

        def living(answer):
            def answered(query, pieces):
                alive()
                return answer(query, pieces)
            return answered
        self.answers = {"/" + name: living(getattr(self, name)) for name in ("alive", "film", *extra)}

    def _run(self, args, **pipes):
        p = _start("ffmpeg", [*_QUIET, *args], **pipes)
        self._programs.append(p)
        if self._closed:
            p.kill()
        return p

    def alive(self, query, _pieces):
        if "percent" in query:
            self.percents.append(int(query["percent"]))

    def film(self, query, pieces):
        """Take one picture. When its request breaks off, it comes again in another one, and goes on after the
        bytes that ffmpeg has."""
        picture, request = int(query["picture"]), object()
        self._request = request
        with self._writing:
            if self._encoder is None:
                self._begin(*(number_of(query[name]) for name in ("width", "height", "fps")))
            skip = math.inf if picture < self._pictures else self._taken
        # One piece after the other: the page draws no faster than ffmpeg writes.
        for piece in pieces:
            with self._writing:
                if self._request is not request:
                    return
                self._write(piece[min(skip, len(piece)):])
            skip = max(0, skip - len(piece))
        with self._writing:
            if picture == self._pictures:
                self._pictures, self._taken = picture + 1, 0

    def _write(self, piece):
        try:
            self._encoder.stdin.write(piece)
            self._encoder.stdin.flush()
        except OSError:
            self._encoder.wait()    # so that check() knows why
            raise
        self._taken += len(piece)

    def _begin(self, width, height, fps):
        self._fps = fps
        with open(self._errors, "wb") as errors:
            self._encoder = self._run(
                ["-f", "rawvideo", "-pix_fmt", "rgba", "-video_size", "%dx%d" % (width, height), "-framerate", str(fps),
                 "-i", "pipe:0", "-vf", _TO_BT709, *h264_args((width, height), fps), *_BT709, *FAST_START, self.silent],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors)

    def check(self):
        """Raise when the encoder has given up."""
        if self._encoder and self._encoder.poll() is not None:
            raise _exit_error("ffmpeg", self._encoder, self._errors.read_text("utf-8", "replace").strip())

    def finish(self, cancel_check):
        """The length of the film in seconds, once ffmpeg has written it."""
        with contextlib.suppress(OSError):
            self._encoder.stdin.close()
        while self._encoder.poll() is None:
            cancel_check()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._encoder.wait(0.05)
        if self._encoder.returncode:
            self.check()
        return self._pictures / self._fps

    def close(self):
        """From here on it has no program, and gets none."""
        self._closed = True
        for p in list(self._programs):
            _end(p)

    def draw(self, step, job, given, files, *, cancel_check, deadline, percent):
        """Run the page, close the encoder and give the duration of the silent film in seconds."""
        def check():
            cancel_check()
            while self.percents:
                percent(self.percents.popleft())
            self.check()

        with PageServer(ASSETS, files, self.answers) as server, contextlib.closing(self):
            try:
                with drawing_page(step, {}, self.folder, cancel_check=check, deadline=deadline,
                                  server=server) as run:
                    run(job, given)
            except NanoodleError:
                check()     # the encoder's own words come first
                raise
            return self.finish(cancel_check)
