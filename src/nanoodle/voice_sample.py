"""The voice sample of a Speech step: some models copy the voice of a recording that is wired in. The key it goes out
under is in the catalog row, or known from live runs (VOICE_SAMPLES in models.py).
"""

import re

from .catalog import catalog_item
from .errors import NanoodleError
from .inline_images import INLINE_IMAGE_BUDGET
from .media import is_data_url, sound_format
from .models import VOICE_SAMPLES
from .steps import as_dict, model_of
from .unset import js_truthy
from .wired_settings import unread

# Plenty to copy a voice. More only makes the request larger.
SAMPLE_SECONDS = 30
# Nothing says whether the model copies voices.
UNKNOWN = object()


def _row_of(catalog, model):
    return catalog_item(catalog, "audio", model)


def _sample_key(model, row):
    """How a model takes the recording, as in VOICE_SAMPLES. None when it copies no voice, UNKNOWN when nothing
    says."""
    listed = as_dict((row or {}).get("supported_parameters"))
    key = next((key for key, value in listed.items()
                if re.fullmatch("ref(?:erence)?_audio(?:_url)?", key) and isinstance(value, (dict, list))), None)
    if key:
        return {"key": key, "link": key.endswith("_url"), "only": as_dict(listed[key]).get("required") is True}
    return VOICE_SAMPLES.get(model) or (None if row else UNKNOWN)


def is_unknown_sampler(model, catalog):
    """Does the list of models have to say whether this one takes a sample?"""
    return _sample_key(model, _row_of(catalog, model)) is UNKNOWN


def check_voice_sample(model, catalog, wired, sound=None, extra=None):
    """Refuse a sample that this model cannot use, or its absence where the model has no other voice. ``sound`` is what
    the wire brings, where that is known. ``extra()`` gives the advanced parameters, which can hold a sample too. None
    when they are not known."""
    row = _row_of(catalog, model)
    sample, name = _sample_key(model, row), (row or {}).get("name") or model
    if wired and sample is UNKNOWN:
        raise unread()
    if wired and not sample:
        raise NanoodleError("%s can’t use a voice sample. Pick another model." % name, code="unsupported-model-input")
    if wired and sample["link"] and sound and not re.match("https:", sound, re.I):
        raise NanoodleError("%s only takes a voice sample by public link. Give the Audio input a link instead of a file, "
                            "or pick another model." % name, code="unsupported-model-input")
    if not wired and sample and sample is not UNKNOWN and sample["only"] and extra and not js_truthy(
            extra().get(sample["key"])):
        raise NanoodleError("%s needs a voice sample. Connect an Audio input with a public link to a recording." % name,
                            code="missing-input")


def needs_converting(model, sound, catalog):
    """Is this sound a file that goes out itself and is no WAV? Then it is measured first, and most are converted."""
    sample = _sample_key(model, _row_of(catalog, model)) if is_data_url(sound) else None
    return bool(sample) and sample is not UNKNOWN and not sample["link"] and sound_format(sound) != "wav"


def with_voice_sample(engine, node, sound, params):
    """The request keys of a Speech step with its sample: a link, or the file as bare base64. It takes the place of the
    voice, also when the advanced parameters hold it."""
    model = model_of(node)
    sample = _sample_key(model, _row_of(engine.catalog, model))
    if sound:
        check_voice_sample(model, engine.catalog, True, sound)
    elif not sample or sample is UNKNOWN:
        return params
    if sound and not sample["link"]:
        from .local_media import sample_file
        file, is_cut = sample_file(sound, SAMPLE_SECONDS, INLINE_IMAGE_BUDGET, **engine._local_opts())
        if is_cut:
            engine.sent_changed(node, "audio-trimmed", "only the first %d s of the voice sample were used: that is enough "
                                                       "to copy a voice" % SAMPLE_SECONDS)
        sound = file.partition(",")[2]
    out = {**params, sample["key"]: sound} if sound else dict(params)
    if js_truthy(out.get(sample["key"])):
        out.pop("voice", None)
    return out
