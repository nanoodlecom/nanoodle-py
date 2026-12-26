"""The sounds of a request, made small enough to go out. What a Trim or Extract audio step cut has the full sound, and a
step that hears speech gets a copy in mono at 16 kHz. All other steps get the best copies that fit into one request
together, next to their pictures.
"""

from typing import NamedTuple

from . import wav
from .audio_nodes import remix_track
from .catalog import catalog_item
from .errors import NanoodleError
from .fields import json_text
from .inline_images import INLINE_IMAGE_BUDGET, inline_length
from .local_media import sound_seconds, trim_audio_to_wav
from .long_recording import check_held_recording
from .media import (MEDIA_INLINE_MAX, TRANSCRIBE_MAX_BYTES, as_url, is_data_url, media_bytes, request_too_large,
                    sound_format)
from .prompt_caps import utf16_len
from .sound_files import LONGEST_SOUND, fits_alone, least_sound
from .steps import as_dict, model_of
from .video_reference import video_entry, video_filled, video_job_opts, video_wires

_HEARS_SPEECH, _SENDS_SOUND = ("transcribe", "llm", "lipsync"), ("remix", "tvideo", "ivideo", "vedit", "endpoint")
# A Transcribe step sends a longer cut in parts, from its full sound (long_recording.py).
_PARTS_SECONDS = TRANSCRIBE_MAX_BYTES / (wav.SPEECH_RATE * 2) - 1
# Enough characters for one sharp picture. Asking for less gains nothing worth having.
_SHARP_PICTURE = 400000


class _Files(NamedTuple):
    """The ports of the sounds that a step sends, and the characters of its pictures and of its other files."""

    sounds: list
    pictures: list
    others: int


def _inline(value):
    return sum(inline_length(as_url(one)) for one in (value if isinstance(value, list) else [value]) if one)


def _files_of(node, inp, catalog):
    if node.type == "remix":    # a link in its extraJson can take the place of the sound
        sends = is_data_url(as_url(inp.get("audio"))) and "audio" in remix_track(
            node, "data:audio/wav,", catalog_item(catalog, "audio", model_of(node)))
        return _Files(["audio"] if sends else [], [], 0)
    if node.type == "endpoint":
        return _Files(["audio"], [], _inline(inp.get("image")) + _inline(inp.get("video")))
    entry = video_entry(catalog, model_of(node))
    options = video_job_opts(node.type, entry, as_dict(node.fields.get("modelOpts")), video_filled(inp))
    wires = video_wires(node.type, entry, options, inp, lambda message: None)
    own = {"tvideo": (), "vedit": ("image", "keyframe")}.get(node.type, ("image",))
    pictures = [_inline(inp.get(port)) for port in own] + [_inline(w.value) for w in wires if w.kind == "image"]
    return _Files([wire.port for wire in wires if wire.kind == "audio"], [size for size in pictures if size],
                  (_inline(inp.get("video")) if node.type == "vedit" else 0)
                  + sum(_inline(wire.value) for wire in wires if wire.kind == "video"))


def sent_sounds(node, inp, catalog):
    """The ports of a video step whose sound goes out."""
    return _files_of(node, inp, catalog).sounds


class Held(NamedTuple):
    """The sounds that a graph holds for a step, and the characters of the other files of its request."""

    sounds: list
    others: int


def held_too_large(node, media, catalog):
    """What a step holds when that is too large for its request and has a sound that only ffmpeg reads, which is any but a
    WAV, else None. ``media``: what the wires bring, where that is known."""
    held = {port: url for port, url in media.items() if is_data_url(url)}
    hears = node.type == "transcribe"
    if not hears and (node.type == "endpoint" or node.type not in _SENDS_SOUND):
        return None
    files = _Files(["audio"], [], 0) if hears else _files_of(node, held, catalog)
    sounds = [held[port] for port in files.sounds if port in held]
    most = TRANSCRIBE_MAX_BYTES * 4 / 3 if hears else MEDIA_INLINE_MAX
    if sum(map(len, sounds)) + files.others <= most or all(sound_format(url) == "wav" for url in sounds):
        return None
    return Held(sounds, files.others)


def check_held(node, held, catalog, run_args):
    """Refuse it when its sounds cannot be made small enough. Their bytes do not always say how long they are, so they are
    measured."""
    audio = 0
    for url in held.sounds:
        seconds = sound_seconds(media_bytes(url), url, run_args)
        if node.type == "transcribe":
            check_held_recording(url, model_of(node), catalog_item(catalog, "audio", model_of(node)), seconds)
            return
        audio += len(url) if seconds is None else least_sound(url, seconds)
    if audio + held.others > MEDIA_INLINE_MAX:
        raise request_too_large({"audio": audio, "video": held.others})


def _text_weight(fields):
    """The characters of the step's own texts. A picture that is saved in it counts as a picture."""
    return utf16_len(json_text({name: "" if name in ("image", "mask", "endframe") and is_data_url(as_url(value)) else value
                                for name, value in fields.items()}))


class Sound(NamedTuple):
    """``full``: its characters as it is."""

    port: str
    seconds: float
    rate: int
    channels: int
    full: int

    def copies(self):
        return wav.copies(self.seconds, self.rate, self.channels)


def share_room(sounds, room, pictures):
    """The rate in mono for each sound, or 0 for as it is. A sound that fits alone keeps its size and any other starts at
    the smallest. When that is too much, all of them start there. The pictures come next, and what they leave is shared by
    the sounds, so a better sound never costs a picture its detail."""
    def least(sound):
        return min(sound.full, sound.copies()[-1].chars) if fits_alone(sound.seconds) else sound.full
    need = [sound.full if sound.full <= INLINE_IMAGE_BUDGET else least(sound) for sound in sounds]
    if sum(need) + min(sum(pictures), len(pictures) * _SHARP_PICTURE / 4) > room:
        need = [least(sound) for sound in sounds]
    spare = max(0, room - sum(need))
    spare -= min(spare, sum(pictures))
    rates = []
    for i, sound in enumerate(sounds):
        share = need[i] + spare / (len(sounds) - i)
        if sound.full <= share or not fits_alone(sound.seconds):
            spare -= sound.full - need[i]
            rates.append(0)
            continue
        copy = wav.that_fits(sound.copies(), share)
        spare -= copy.chars - need[i]
        rates.append(copy.rate)
    return rates


def with_fitted_sounds(engine, node, inp):
    """The step's inputs with every sound it sends made small enough. What cannot get that small stays as it is, and the
    result says so."""
    speech, cuts = node.type in _HEARS_SPEECH, engine.cuts(node.id)
    if not speech and node.type not in _SENDS_SOUND:
        return inp
    ports = [port for port, value in inp.items() if "audio" in port and is_data_url(as_url(value))
             and (port in cuts or (not speech and node.type != "endpoint"))]
    if not ports:
        return inp
    out = dict(inp)

    def reduce(port, rate):
        url = as_url(out[port])
        try:
            made = trim_audio_to_wav(url, 0, None, rate, whole_if_blank=True, **engine.program_limits())
        except NanoodleError as error:
            if error.code != "missing-tool" or len(url) > MEDIA_INLINE_MAX:
                raise
            return      # it goes out as it is
        out[port] = engine._media_ref(made)
    files = _Files([], [], 0) if speech else _files_of(node, inp, engine.catalog)
    if not speech:
        ports = [port for port in ports if port in files.sounds]
    sounds = []
    for port in ports:
        url = as_url(inp[port])
        data = media_bytes(url)
        about = wav.about(data)
        seconds = about[0] if about else sound_seconds(data, url, engine.program_limits())
        if node.type == "transcribe" and (seconds or 0) > _PARTS_SECONDS:
            continue
        if speech:
            if not (about and about[1] <= wav.SPEECH_RATE and about[2] == 1):
                reduce(port, wav.SPEECH_RATE)
        elif port in cuts and (seconds or 0) > LONGEST_SOUND:      # a server of your own may take it
            reduce(port, wav.SPEECH_RATE)
        else:
            sounds.append(Sound(port, seconds, *(about[1:] if about else (48000, 2)), len(url)))
    if not sounds:
        return out
    beside = files.others + sum(_inline(out[port]) for port in ports if all(sound.port != port for sound in sounds))
    rates = share_room(sounds, INLINE_IMAGE_BUDGET - _text_weight(node.fields) - beside, files.pictures)
    for sound, rate in zip(sounds, rates):
        if rate:
            reduce(sound.port, rate)
    told = list(dict.fromkeys(filter(None, rates)))
    if told:
        engine.sent_changed(node, "sound-reduced", "Sound sent in mono at %s kHz to fit the size limit."
                            % " / ".join("%g" % (rate / 1000) for rate in told))
    return out
