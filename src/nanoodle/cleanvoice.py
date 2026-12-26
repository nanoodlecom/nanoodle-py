"""🎧 Clean voice — strip background noise and music, keep the voice.

Twin of the editor/play clean-voice block (nanoodle #709). NanoGPT's
noise_reduction models (ElevenLabs Audio Isolation, VEED Clean Audio) take
POST /api/v1/audio/speech with ``{model, input, audio:<public URL>, duration}``
and answer 202 + runId, then /api/tts/status returns a hosted audio file.

The source MUST be a public http(s) URL. data: and blob: clips are refused
before any request: NanoGPT downloads the file itself and rejects inline
bytes, and this library has no file host. ``duration`` is only a quote, always
CLEANVOICE_QUOTED_SECS: the server measures the file and bills that, so
the run does not download it to find out.
"""

import re

from .errors import NanoodleError
from .unset import js_trim

CLEANVOICE_DEFAULT_MODEL = "elevenlabs/audio-isolation"
CLEANVOICE_QUOTED_SECS = 60
CLEANVOICE_FILE = (
    "Clean voice needs a hosted file — NanoGPT downloads it from a public link, and a clip uploaded or made in your "
    "browser has none. Wire a generated video or track, or paste a public https link to the recording.")
_VIDEO_EXT = re.compile(r"\.(mp4|m4v|mov|webm|mkv|avi)(\?|#|$)", re.I)
_HTTP = re.compile(r"^https?://", re.I)


def _text(v):
    if v is None:
        return ""
    url = getattr(v, "url", None)
    if isinstance(url, str):
        return js_trim(url)
    if isinstance(v, str):
        return js_trim(v)
    return ""


def clean_voice_source(inp, fields):
    """Wired audio, else wired video, else the pasted public link.

    Returns ``{"url", "video"}``. Raises before any request when nothing is
    hosted.
    """
    inp = inp or {}
    audio = _text(inp.get("audio"))
    video = _text(inp.get("video"))
    link = _text((fields or {}).get("url"))
    url = audio or video or link
    is_video = False if audio else (True if video else bool(_VIDEO_EXT.search(link)))
    if not url:
        raise NanoodleError(
            "no audio — wire audio or a video in, or paste a public link to the recording", code="missing-input")
    if not _HTTP.match(url):
        raise NanoodleError(CLEANVOICE_FILE, code="invalid-input")
    return {"url": url, "video": is_video}


def clean_voice_extra(url):
    return {"audio": url, "duration": CLEANVOICE_QUOTED_SECS}


# What NanoGPT answers, and what to do about it.
_PROVIDER_WORDS = (
    (re.compile(r"verify the source (audio )?duration", re.I),
     "NanoGPT couldn't read this file's length — use MP3, WAV, M4A/AAC or MP4 (OGG isn't accepted)."),
    (re.compile(r"unable to download", re.I),
     "NanoGPT couldn't download the file — the link must be public (no sign-in, not expired)."),
    (re.compile(r"public http\(?s?\)? source", re.I),
     "Clean voice needs a public https link — clips uploaded in the browser can't reach it."),
)


def clean_voice_error(exc):
    """Reword NanoGPT's 400s. Anything else, including a cancelled run, passes through."""
    if getattr(exc, "code", None) == "cancelled" or type(exc).__name__ == "NodeCancelled":
        return exc
    message = str(exc or "")
    for pattern, fix in _PROVIDER_WORDS:
        if pattern.search(message):
            return NanoodleError(fix, code=getattr(exc, "code", None), status=getattr(exc, "status", None))
    return exc
