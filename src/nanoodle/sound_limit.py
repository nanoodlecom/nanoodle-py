"""The longest sound that a video model takes. A longer one is refused by the provider, so it is not sent."""

import math
import re

from .catalog import catalog_item
from .errors import NanoodleError
from .fields import number_of
from .fitted_sound import sent_sounds
from .linked_sound import linked_seconds
from .local_media import sound_seconds
from .media import as_url, is_data_url, media_bytes
from .model_settings import fabric_version
from .sound_length import held_seconds
from .steps import as_dict, model_of
from .unset import js_string, js_truthy
from .video_jobs import described, is_sound_job, params_of, video_job_row

# Encoders round a length up a little.
_SPARE_SECONDS = 0.2
_LENGTH = re.compile(r"(?:up to|at most|\d\s*[–-]|\bto)\s*(\d+)\s*(second|minute)s?\b", re.I | re.A)
_LIMIT_KEY = re.compile("max(?:imum)?_.*audio.*(?:seconds|duration)", re.I)


def _lengths_in(text):
    """The lengths in seconds that a text names as an upper limit."""
    return [int(count) * (60 if unit[0] in "mM" else 1) for count, unit in _LENGTH.findall(text)]


def _text(value):
    return js_string(value) if js_truthy(value) else ""


def _longest_sound(row):
    """The limit in seconds that a catalog row states, or None. maximum_billable_duration is none for a plain avatar: a longer
    sound runs and costs no more. A model that also makes plain clips refuses it."""
    row = as_dict(row)
    if not js_truthy(as_dict(row.get("capabilities")).get("audio_input")):
        return None
    listed = as_dict(row.get("supported_parameters"))
    params, job = params_of(row), video_job_row("lipsync", row, {})
    if job is not row:
        billed = number_of(as_dict(job.get("pricing")).get("maximum_billable_duration"))
        if (billed or 0) > 0:
            return billed
    for key, value in (*as_dict(row.get("pricing")).items(), *listed.items()):
        if _LIMIT_KEY.fullmatch(key) and (number_of(value) or 0) > 0:
            return number_of(value)
    named = next((params[key] for key in ("audio", "audio_url", "audioUrl") if js_truthy(params.get(key))), None)
    own = _lengths_in(_text(as_dict(named).get("description")))
    if own:
        return own[0]
    # One sentence can name a length for a clip and a greater one for the sound.
    about = [line for line in re.sub(r"\.\s+", ".\n", _text(row.get("description"))).split("\n")
             if re.search("audio|voice", line, re.I)]
    limit = max((length for line in about for length in _lengths_in(line)), default=None)
    # LongCat trims longer recordings to its billable clip length. An explicit input cap above still applies.
    pricing = as_dict(row.get("pricing"))
    if (row.get("id") == "longcat-avatar-1.6" and limit and limit == pricing.get("maximum_billable_duration")
            and any("longer audio is trimmed" in _text(text).lower()
                    for text in (row.get("description"), pricing.get("billing")))):
        return None
    return limit


def _limited(node, inp, catalog, pending=()):
    """(the limit for this step, the sounds that it holds for): the voices of an avatar and the sound of a video, but no
    references. New lips for a clip end with the shorter of the two, so their sound can be longer."""
    row = (catalog_item(catalog, "video", model_of(node))
           if node.type in ("tvideo", "ivideo", "vedit", "lipsync") else None)
    options = as_dict(node.fields.get("modelOpts"))
    if node.type == "vedit" and is_sound_job(options, described(row)):
        return None, []
    version = fabric_version(node, row, options)
    if version is not None:
        # A pending writer can pick any version unless a known version wire wins.
        # A recording that exceeds every listed limit cannot be saved by that choice.
        open_version = "modelOpts.version" in pending or ("modelOpts" in pending and "version" not in options)
        choices = row["pricing"]["versions"].values() if open_version else (version,)
        limits = [as_dict(choice).get("maximum_duration") for choice in choices]
        if any(type(value) not in (int, float) or not 0 < value < math.inf for value in limits):
            return None, []
        limit = max(limits)
    else:
        limit = _longest_sound(row)
    if not limit:
        return None, []
    ports = dict.fromkeys([*(["audio"] if node.type == "lipsync" else []), *sent_sounds(node, inp, catalog)])
    return limit, [as_url(inp[port]) for port in ports if port in ("audio", "audio2") and inp.get(port)]


def _check(seconds, limit):
    if seconds is not None and seconds > limit + _SPARE_SECONDS:
        raise NanoodleError("This audio is %d s long. The model takes up to %s s. Trim the audio or pick another model."
                            % (math.ceil(seconds), js_string(limit)), code="unsupported-model-input")


def check_held_length(node, media, catalog, pending=()):
    """Before the run: the files that the graph holds, as long as their bytes say."""
    limit, sounds = _limited(node, {port: url for port, url in media.items() if is_data_url(url)}, catalog, pending)
    for url in sounds:
        _check(held_seconds(url), limit)


def check_sound_length(engine, node, inp):
    """In the step: all of them. One that cannot be measured goes out, and the provider decides."""
    limit, sounds = _limited(node, inp, engine.catalog)
    for url in sounds:
        try:
            if is_data_url(url):
                seconds = sound_seconds(media_bytes(url), url, engine.program_limits())
            else:
                seconds = linked_seconds(engine, url, "")
        except NanoodleError:
            engine.check_cancel()
            seconds = None
        _check(seconds, limit)
