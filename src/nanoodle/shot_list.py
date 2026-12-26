"""A list of shots for a video, as JSON text on the input multi_prompt. Some models take it in place of the prompt. Then
shots that say how long they are make a clip as long as all of them together.
"""

import math
import re
from decimal import ROUND_HALF_UP, Context, Decimal
from functools import reduce

from .errors import NanoodleError
from .fields import strict_json
from .steps import as_dict
from .unset import js_number, js_parse_float, js_string, js_trim, js_truthy
from .video_jobs import option_values


def json_list(text):
    """The list in a JSON text, or None. An LLM may fence its answer."""
    text = re.sub(r"^```[A-Za-z0-9_]*|```\Z", "", js_trim(js_string(text)))
    try:
        found = strict_json(js_trim(text))
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, list) and found else None


def _param(entry, key):
    return as_dict((entry.params or {}).get(key))


def instead_of_prompt(entry, key):
    """"Use either prompt or multi_prompt": the list goes out in place of the prompt."""
    said = _param(entry, key).get("description")
    return js_truthy(said) and re.search(r"\beither prompt or\b", js_string(said), re.I | re.A) is not None


def shots_secs(entry, shots):
    """The seconds of the clip that these shots set, as the model lists them, or None where the length of the step
    counts."""
    if not shots or not instead_of_prompt(entry, "multi_prompt") or not option_values(_param(entry, "duration")):
        return None
    # NaN when one shot does not say. Not sum(), which rounds better than JavaScript does.
    secs = reduce(lambda secs, shot: secs + js_parse_float(as_dict(shot).get("duration")), shots, 0)
    if not secs > 0:
        return None
    # As JavaScript's toFixed: a half goes away from zero.
    return js_string(secs if math.isinf(secs) else float(
        Decimal(secs).quantize(Decimal("0.001"), ROUND_HALF_UP, Context(prec=400))))


def makes_clip(entry, secs):
    """Does the model make a clip of this length?"""
    return secs in option_values(_param(entry, "duration"))


def check_shots(entry, shots):
    """Raise when the model makes no clip as long as these shots."""
    secs, lengths = shots_secs(entry, shots), option_values(_param(entry, "duration"))
    if not secs or makes_clip(entry, secs):
        return
    in_row = len(lengths) > 2 and all(js_number(b) == js_number(a) + 1 for a, b in zip(lengths, lengths[1:]))
    raise NanoodleError("The shots add up to %s s. This model makes clips of %s s. Change their durations." % (
        secs, "%s–%s" % (lengths[0], lengths[-1]) if in_row else ", ".join(lengths)), code="invalid-input")
