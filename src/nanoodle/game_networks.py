"""Local Game recipes. Only the shared maker page needs the trained networks."""

import re

from .errors import NanoodleError
from .fields import is_blank, number_of
from .graph import GAME_NETWORKS, NODE_TYPES
from .iodef import SETTING_SPECS
from .unset import js_string, js_trim


def network_recipe(node, pending=()):
    """Validate every known control, skipping only fields a wire has yet to decide."""
    if GAME_NETWORKS[node.type] == "voice":
        return _voice_recipe(node, pending)
    title = NODE_TYPES[node.type]["title"]
    recipe = {"version": 1, "kind": GAME_NETWORKS[node.type]}
    for key, _, kind, default, options, *extra in SETTING_SPECS[node.type]:
        if key in pending:
            continue
        value = node.fields.get(key)
        if is_blank(value):
            value = default
        if isinstance(value, str):
            value = js_trim(value)
        if kind == "select":
            if value not in options:
                choices = ", ".join(options[:-1]) + " or " + options[-1]
                raise NanoodleError(f"{title}: choose {choices}", code="invalid-input")
        else:
            # An integer written as text must use ASCII decimal digits.
            high = extra[0]["max"]
            if isinstance(value, str) and not (value.isascii() and value.isdecimal()):
                value = None
            value = number_of(value)
            if type(value) is not int or not 0 <= value <= high:
                raise NanoodleError(f"{title}: {key} must be a whole number from 0 to {high}", code="invalid-input")
        recipe[key] = value
    return recipe


def _voice_recipe(node, wired=()):
    """A versioned reference to built-in weights. Preview text is never part of a job."""
    def setting(key, default):
        value = node.fields.get(key)
        if key in wired or value is None:
            return default
        if type(value) not in (str, float, int):
            raise NanoodleError(f"Check the Voice Network {key}.", code="invalid-setting")
        return js_trim(js_string(value)) or default

    speaker, delivery = setting("speaker", "bright"), setting("delivery", "natural")
    pace = number_of(setting("pace", "100"))
    profiles = ("bright", "warm", "clear", "deep")
    if speaker not in profiles:
        raise NanoodleError("Choose Bright, Warm, Clear or Deep in Voice Network.", code="invalid-setting")
    if delivery not in ("natural", "upbeat", "gentle"):
        raise NanoodleError("Choose Natural, Upbeat or Gentle in Voice Network.", code="invalid-setting")
    if pace not in range(75, 126):
        raise NanoodleError("Set Voice Network pace to a whole number from 75 to 125.", code="invalid-setting")
    voice = {"version": 1, "kind": "voice", "speaker": speaker, "delivery": delivery, "pace": int(pace)}
    readings = {}
    for row in re.split(r"[\r\n]", setting("pronunciations", "")):
        if not js_trim(row):
            continue
        left, _, right = row.partition("=")
        word = js_trim(left)
        words = re.split(r"[ \t]+", js_trim(right))
        if len(words) > 4 or not all(re.fullmatch("[A-Za-z]{1,24}", w) for w in [word, *words]):
            raise NanoodleError("Write one pronunciation per line, like Nyx = nicks. "
                                "Use one to four words with English letters only.", code="invalid-setting")
        if len(readings) >= 8 or word.lower() in readings:
            raise NanoodleError("Use up to eight different names in Pronunciations.", code="invalid-setting")
        readings[word.lower()] = " ".join(words)
    if readings:
        voice["pronunciations"] = "\n".join(f"{name} = {words}" for name, words in readings.items())
    cast = {}
    for row in re.split(r"[\r\n]", setting("cast", "")):
        if not js_trim(row):
            continue
        left, _, right = row.partition("=")
        name, profile = js_trim(left), js_trim(right).lower()
        if not re.fullmatch("[A-Za-z][A-Za-z0-9_-]{0,23}", name) or profile not in profiles:
            raise NanoodleError("Write one character per line, like Pip = bright. "
                                "Choose Bright, Warm, Clear or Deep.", code="invalid-setting")
        if name.lower() in cast or len(cast) == 4:
            raise NanoodleError("Use up to four different names in Cast.", code="invalid-setting")
        cast[name.lower()] = profile
    if cast:
        voice["cast"] = "\n".join(f"{name} = {profile}" for name, profile in cast.items())
    return voice
