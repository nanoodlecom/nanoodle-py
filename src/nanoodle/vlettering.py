"""Video lettering. The website's own modules draw the pictures in Chromium (page_assets/vlettering.mjs), and
ffmpeg reads the clip behind the words and writes the film. Pictures only pass through, a few at a time.
"""
import contextlib
import os
import re
import subprocess

from .chromium import on_own_thread
from .errors import NanoodleError
from .fields import is_blank, number_of
from .iodef import SETTING_SPECS
from .local_media import (_AAC, _data_url_from_file, _end, _ffmpeg, _ffprobe, _measure_clip, _picture_duration,
                          _write_input, h264_args, work_folder)
from .page_drawing import NO_WORDS, drawing_page, two_minutes
from .page_film import FAST_START, PageFilm, pictures_for
from .steps import until
from .unset import js_string

_LONGEST_S = 180
# How far apart the sound and the picture of a clip may begin and still count as together: about two pieces of AAC.
_TOGETHER_S = 0.05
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
    stopped, cancel_check = until(deadline, cancel)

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

class _Film(PageFilm):
    """Video lettering also passes clip frames and sound between the browser and ffmpeg."""

    def __init__(self, folder, clip, alive):
        super().__init__(folder, alive, extra=("clip", "sound"))
        self._clip = clip
        self.song = os.path.join(folder, "song.f32")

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


def _with_sound(folder, film, seconds, clip, song, note, ra):
    """The path of the film with its sound in it: the silent one when the clip's own sound can't be read."""
    out = os.path.join(folder, "out.mp4")

    def add(sound, codec):
        _ffmpeg(["-i", film.silent, *sound, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", *codec,
                 "-t", str(seconds), *FAST_START, out], **ra)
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
        names = ("material",) if clip else ("background", "material")
        given.update(pictures_for(folder, files, wired, names, fetcher))
        film = _Film(folder, clip, alive)
        seconds = film.draw("Video lettering", "vlettering", given, files, cancel_check=cancel_check,
                            deadline=deadline, percent=percent)
        return _data_url_from_file(_with_sound(folder, film, seconds, clip, song, note, ra), "video/mp4")
