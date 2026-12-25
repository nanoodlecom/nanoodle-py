"""Video lettering. The website's own modules draw the pictures in Chromium (page_assets/vlettering.mjs), and
ffmpeg reads the clip behind the words and writes the film. Pictures only pass through, a few at a time.
"""
import contextlib
import math
import os
import re
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from .chromium import PageServer, on_own_thread
from .errors import NanoodleError
from .fields import is_blank, number_of
from .iodef import SETTING_SPECS
from .local_media import (_AAC, _QUIET, _data_url_from_file, _end, _exit_error, _ffmpeg, _ffprobe, _measure_clip,
                          _picture_duration, _start, _write_input, h264_args, work_folder)
from .media import make_data_url
from .page_drawing import ASSETS, NO_WORDS, drawing_page, read_picture, two_minutes
from .unset import js_string

_LONGEST_S = 180
# How far apart the sound and the picture of a clip may begin and still count as together: about two pieces of AAC.
_TOGETHER_S = 0.05
_TO_BT709 = "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"
_BT709 = ("-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709")
_FAST_START = ("-movflags", "+faststart")
_FINISHES = next(options for field, _label, _kind, _default, options, *_more in SETTING_SPECS["vlettering"]
                 if field == "finish")


# ---- before the run ---------------------------------------------------------------

def check_film_words(text):
    """Raise when a film with these words can't be made. An empty line starts a page, and a film may have many."""
    if is_blank(text):
        raise NanoodleError(NO_WORDS, code="missing-input")


def check_finish(finish):
    """Raise when this is no finish of a film. Case, spaces and signs don't count, and blank is Patch."""
    key = "" if finish is None else re.sub("[^a-z]", "", js_string(finish).lower())
    if key and key != "northernlights" and key not in _FINISHES:
        raise NanoodleError("This finish isn’t known. Pick another one: %s." % ", ".join(_FINISHES),
                            code="invalid-setting")


def check_film(fields, wired, deadline=None, cancel=None):
    """Ask the website's modules whether a film can be made, as the editor does before a run.

    ``fields`` are the settings that are known by now, and ``wired`` the ports that a wire fills later. What
    the page refuses is wrong with the step. What Chromium itself fails at is left to the run, and so is the
    end of the run, at ``deadline`` or when ``cancel`` is set.
    """
    def stopped():
        return (deadline is not None and time.monotonic() >= deadline) or (cancel is not None and cancel.is_set())

    def cancel_check():
        if stopped():
            raise NanoodleError("nobody waits for this check", code="cancelled")

    def ask():
        check, limit = two_minutes("Video lettering", cancel_check)
        with work_folder() as temp, drawing_page(
                "Video lettering", {}, temp, cancel_check=check,
                deadline=limit if deadline is None else min(limit, deadline)) as run:
            run("vletteringCheck", {"fields": fields, "wired": wired})
    try:
        on_own_thread(ask, stopped)
    except NanoodleError as error:
        if error.code in ("missing-input", "invalid-setting", "invalid-input"):
            raise


# ---- what is wired ----------------------------------------------------------------

@contextlib.contextmanager
def _reading(what):
    try:
        yield
    except NanoodleError as error:
        if error.code != "media-failed":
            raise
        raise NanoodleError("Couldn’t read the connected %s. Try another one." % what, code="media-failed") from error


class _Clip(object):
    """A clip in ``folder``, and how its own sound gets into the film. ``facts`` is what the page must know."""

    def __init__(self, folder, url, fetcher, ra):
        self.path = _write_input(folder, "clip", url, fetcher)
        with _reading("video"):
            clip = _measure_clip(self.path, ra)
            found = _ffprobe(["-show_entries", "stream=codec_type,codec_name,pix_fmt,start_time,color_space,"
                              "color_primaries,color_transfer:stream_disposition=attached_pic:format=start_time"],
                             self.path, **ra)
            seconds = clip["duration"] if clip["duration"] > 0 else _picture_duration(self.path, False, ra)
        streams = found["streams"]
        picture = next(s for s in streams if s["codec_type"] == "video" and not s["disposition"].get("attached_pic"))
        sound = next((s for s in streams if s["codec_type"] == "audio"), None)

        def begins(stream):
            return (number_of(stream.get("start_time")) or 0) - (number_of(found["format"].get("start_time")) or 0)

        self.rgb = re.search("rgb|bgr|gbr|pal", picture.get("pix_fmt", "")) is not None
        self.begins = begins(picture)
        self.copy_sound = (sound is not None and sound.get("codec_name") in ("aac", "mp3", "opus")
                           and abs(begins(sound) - self.begins) <= _TOGETHER_S)
        self.facts = {"width": clip["width"], "height": clip["height"], "fps": clip["fps"], "seconds": seconds,
                      "sound": sound is not None,
                      "colors": {"matrix": picture.get("color_space"), "primaries": picture.get("color_primaries"),
                                 "transfer": picture.get("color_transfer")}}

    def as_pictures(self, fps):
        """The arguments that write it as raw pictures at an even rate: each time the one on screen, with half
        a millisecond of slack."""
        return ["-i", self.path, "-map", "0:V:0", "-vf",
                "scale=%d:%d:out_range=tv%s,format=yuv420p,setpts=PTS-STARTPTS,settb=1/1000000,setpts=PTS-500,"
                "fps=%s:round=up" % (self.facts["width"], self.facts["height"],
                                     ":out_color_matrix=bt709" if self.rgb else "", fps), "-f", "rawvideo", "pipe:1"]


def _open_song(folder, url, fetcher, ra):
    """A wired song as the page can read it: WAV, and only a little more than the longest film needs."""
    path, out = _write_input(folder, "song", url, fetcher), os.path.join(folder, "song-out.wav")
    with _reading("sound"):
        _ffmpeg(["-i", path, "-map", "0:a:0", "-t", str(_LONGEST_S + 1), "-af", "aformat=channel_layouts=mono|stereo",
                 "-ar", "48000", "-c:a", "pcm_f32le", "-f", "wav", out], **ra)
    return out


# ---- the film ---------------------------------------------------------------------

class _Film(object):
    """What the page sends its requests to, on several threads at once. page_assets/README.md describes them."""

    def __init__(self, folder, clip, alive):
        self.silent, self.song = os.path.join(folder, "silent.mp4"), os.path.join(folder, "song.f32")
        self._errors = Path(folder, "encoder.txt")
        self._clip = clip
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
        self.answers = {"/" + name: living(getattr(self, name)) for name in ("alive", "clip", "sound", "film")}

    def _run(self, args, **pipes):
        p = _start("ffmpeg", [*_QUIET, *args], **pipes)
        self._programs.append(p)
        if self._closed:
            p.kill()
        return p

    def alive(self, query, _pieces):
        if "percent" in query:
            self.percents.append(int(query["percent"]))

    def clip(self, query, _pieces):
        p = self._run(self._clip.as_pictures(number_of(query["fps"])), stdin=subprocess.DEVNULL,
                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        def pictures():
            try:
                while piece := p.stdout.read(65536):
                    yield piece
            finally:
                _end(p)
        return pictures()

    def sound(self, _query, pieces):
        with open(self.song, "wb") as file:
            file.writelines(pieces)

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
                 "-i", "pipe:0", "-vf", _TO_BT709, *h264_args((width, height), fps), *_BT709, *_FAST_START, self.silent],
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


def _with_sound(folder, film, seconds, clip, song, note, ra):
    """The path of the film with its sound in it: the silent one when the clip's own sound can't be read."""
    out = os.path.join(folder, "out.mp4")

    def add(sound, codec):
        _ffmpeg(["-i", film.silent, *sound, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", *codec,
                 "-t", str(seconds), *_FAST_START, out], **ra)
        return out

    if song:
        return add(["-f", "f32le", "-ar", "48000", "-ac", "2", "-i", film.song], _AAC)
    if not (clip and clip.facts["sound"]):
        return film.silent
    again = ("-af", "asetpts=PTS-%s/TB,aresample=async=1:first_pts=0" % clip.begins, *_AAC)
    for codec in (("-c:a", "copy"), again) if clip.copy_sound else (again,):
        try:
            return add(["-i", clip.path], codec)
        except NanoodleError as error:
            if error.code != "media-failed":
                raise
    note("the sound of this clip can't be read, so the film has none")
    return film.silent


def draw_film(fields, wired, *, fetcher, cancel_check, deadline, alive, note, percent):
    """The film of a Video lettering step, as an MP4 data: URL.

    ``wired`` holds what came by wire: video, background, audio and material. ``alive`` moves the limit
    that ``cancel_check`` knows, and ``deadline`` is the first one. ``note`` and ``percent`` report.
    """
    ra = {"cancel_check": cancel_check}
    with work_folder() as folder:
        h264_args(**ra)     # said before anything is drawn
        clip = _Clip(folder, wired["video"], fetcher, ra) if wired.get("video") else None
        song = wired.get("audio")
        given, files = {"fields": fields, **({"clip": clip.facts} if clip else {})}, {}
        if song:
            given["audio"] = "/audio"
            files["/audio"] = _open_song(folder, song, fetcher, ra), "audio/wav"
        for name in ("material",) if clip else ("background", "material"):
            if wired.get(name):
                data, mime = read_picture(name, wired[name], fetcher)
                # From an address an SVG with HTML inside makes the drawing unreadable.
                given[name] = make_data_url(data, mime) if mime == "image/svg+xml" else "/" + name
                files["/" + name] = Path(folder, name), mime
                files["/" + name][0].write_bytes(data)

        film = _Film(folder, clip, alive)

        def check():
            cancel_check()
            while film.percents:
                percent(film.percents.popleft())
            film.check()

        with PageServer(ASSETS, files, film.answers) as server, contextlib.closing(film):
            try:
                with drawing_page("Video lettering", {}, folder, cancel_check=check, deadline=deadline,
                                  server=server) as run:
                    run("vlettering", given)
            except NanoodleError:
                check()     # the encoder's own words come first
                raise
            seconds = film.finish(cancel_check)
        return _data_url_from_file(_with_sound(folder, film, seconds, clip, song, note, ra), "video/mp4")
