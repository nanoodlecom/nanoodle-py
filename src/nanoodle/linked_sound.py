"""Split song and Sound for video. The provider opens the song or the video itself, so only a public link will do, and it
bills the whole seconds that it is told, so the length has to be known.
"""

import math

from . import mp4cat
from .cleanvoice import clean_voice_error
from .errors import NanoodleError
from .media import is_data_url, make_data_url, media_bytes
from .sound_files import stated_seconds
from .steps import as_dict

# The other model that takes a song apart gives a ZIP.
SONG_SPLITTER = "demucs"
# The others that take a video refuse a link from elsewhere.
VIDEO_SOUND_MODEL = "mmaudio-v2"
SONG_PARTS = ("vocals", "drums", "bass", "guitar", "piano", "other")
NO_SONG, NO_CLIP = "Connect a song to split.", "Connect a video first."
_SONG_SECONDS, _CLIP_SECONDS = 60 * 60, 30
_NO_FILE = {
    "audio": "Split song needs a public link to the song. A file from your device has none, and neither has a sound that "
             "was cut or mixed here. Paste a link into the Audio input, or connect a Music step.",
    "video": "Sound for video needs a public link to the video. A file from your device has none, and neither has a video "
             "that was cut or joined here. Paste a link into the Video input, or connect a step that makes a video.",
}


def check_public_link(port, held):
    """Refuse a file for a step that needs a link. ``held`` is what the wire brings, where that is known."""
    if is_data_url(held):
        raise NanoodleError(_NO_FILE[port], code="invalid-input")


def video_sound_seconds(seconds):
    """The seconds that a video is billed for. It gives back up to 0.08 s more than it is told, and cuts the rest off."""
    return min(_CLIP_SECONDS, max(1, math.ceil(seconds - 0.08)))


def song_seconds(seconds):
    return max(1, math.ceil(seconds))


def linked_seconds(engine, url, message):
    """The length of what a link leads to. Raises ``message`` when nobody can tell."""
    from .local_media import sound_seconds
    lost = None
    try:
        data = engine.local_fetcher()(url)
        seconds = stated_seconds(data) or sound_seconds(data, url, engine.program_limits())
    except NanoodleError as error:
        seconds, lost = None, error
    engine.check_cancel()
    if seconds and seconds > 0:
        return seconds
    refusal = NanoodleError(message, code="download" if lost else "invalid-input")
    if lost:
        refusal.url = url
    raise refusal from lost


def split_song(engine, url, send):
    """{part of the song: its link}. ``send(extra)`` buys them: (the job's own link, [{"stem", "url"}, ...])."""
    check_public_link("audio", url)
    seconds = linked_seconds(engine, url, "The length of this song can’t be read. Check that its link opens in a new tab, "
                                          "or use a link to an MP3 or WAV file.")
    if seconds > _SONG_SECONDS:
        raise NanoodleError("This recording is too long. Split song takes up to 60 minutes.", code="invalid-input")
    try:
        first, files = send({"audio": url, "duration": song_seconds(seconds)})
    except NanoodleError as error:
        reworded = clean_voice_error(error)
        raise reworded from (None if reworded is error else error)
    links = {part: next((file.get("url") for file in map(as_dict, files) if file.get("stem") == part), None)
             for part in SONG_PARTS}
    found = {part: link for part, link in links.items() if link and isinstance(link, str)}
    return found or {"vocals": first}       # the job's own link is the voice


def video_sound(engine, node, url, send):
    """A video with sound that fits it, and that sound alone. ``send(extra)`` buys it and gives its link."""
    from .local_media import extract_audio_to_wav
    check_public_link("video", url)
    seconds = linked_seconds(engine, url, "The length of this video can’t be read. Check that its link opens in a new tab, "
                                          "or use a link to an MP4 file.")
    told = video_sound_seconds(seconds)
    if told < seconds - 0.5:
        raise NanoodleError("This video is %d s long. Sound for video takes up to %d s."
                            % (math.ceil(seconds), _CLIP_SECONDS), code="invalid-input")
    made = send({"video_url": url, "duration": told})
    file = engine.open_file(made)
    if file is None:
        return {"video": made}      # a link that cannot be read here still plays
    data = media_bytes(file)
    if not mp4cat.is_mp4(data):
        return {"audio": file}      # the sound alone
    video = make_data_url(data, "video/mp4")
    try:
        return {"video": video, "audio": extract_audio_to_wav(video, 0, 0, "full", **engine.program_limits())}
    except NanoodleError as error:
        engine.check_cancel()
        engine.sent_changed(node, "output-missing", "the sound alone could not be cut out of the video (%s)" % error)
        return {"video": video}
