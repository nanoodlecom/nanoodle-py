"""How field and input values are read: one rule each, shared by every module.

A saved graph, a caller and a wire can all hand a step text, a number, a switch
or a whole object. The rules here are the JavaScript library's, so the same
graph sends the same request from either.
"""

import json
import math
import re

from .errors import NanoodleError
from .media import MediaRef
from .unset import js_number, js_string, js_trim, js_truthy

# The longest timer a JavaScript run accepts, kept so one graph works in both.
MAX_TIMEOUT_MS = 2147483647


def is_true(value):
    """A stored switch is on for True and "true" only (1 == True in Python, but not here)."""
    return value is True or value == "true"


def is_blank(value):
    return value is None or (isinstance(value, str) and js_trim(value) == "")


def is_scalar(value):
    return value is None or isinstance(value, (str, bool, int, float))


def is_filled(value):
    """Is this a text, number or yes/no value that is not blank?"""
    return is_scalar(value) and not is_blank(value)


# What a yes/no setting understands, in the spelling the steps compare.
BOOLEAN_WORDS = {**dict.fromkeys(("true", "1", "yes", "on"), "true"),
                 **dict.fromkeys(("false", "0", "no", "off"), "false")}


def _folded(value):
    return js_trim(js_string(value)).lower()


def known_word(words, value):
    """``value`` in the spelling the steps compare; ``words`` maps lower case to it. Blank is not
    set (None), and what fits nothing stays as it is."""
    if is_blank(value):
        return None
    if not is_scalar(value):
        return value
    return words.get(_folded(value), value)


def is_word(value, word):
    """Whether a saved choice, which may be in any case, is ``word``."""
    return is_scalar(value) and _folded(value) == word


def yes_no(value):
    """A yes/no value from the graph as True or False, None when it is neither."""
    word = known_word(BOOLEAN_WORDS, value)
    return word == "true" if word in ("true", "false") else None


def kind_name(value):
    """What a refused value is, in words for an error message."""
    if isinstance(value, (list, tuple, set)):
        return "a list"
    if isinstance(value, dict):
        return "an object"
    if isinstance(value, (bytes, bytearray, memoryview, MediaRef)):
        return "a media file"
    return "a value of type %s" % type(value).__name__


def text_of(value, what):
    """A single value as text, in JavaScript's spelling (true, 5 for 5.0); None stays None.

    Anything that is not a single value is refused: its Python spelling would
    otherwise reach a paid prompt.
    """
    if value is None or isinstance(value, str):
        return value
    if is_scalar(value):
        return js_string(value)
    raise NanoodleError("%s expects text — got %s" % (what, kind_name(value)), code="invalid-input")


def strict_json(text):
    """``text`` read as JSON. NaN and Infinity, which Python would take, are none."""
    def refuse(name):
        raise ValueError("%s is not valid JSON" % name)
    return json.loads(text, parse_constant=refuse)


def is_deep(value, levels=300):
    """Are more containers nested than the recursive readers can handle? Count a shared object once per level."""
    if not isinstance(value, (dict, list, tuple)):
        return False
    inside = [value]
    for _ in range(levels):
        items = (item for each in inside for item in (each.values() if isinstance(each, dict) else each))
        inside = list({id(item): item for item in items if isinstance(item, (dict, list, tuple))}.values())
        if not inside:
            return False
    return True


def safe_json(text):
    """Read text that a step can pass on as JSON, refusing very deeply nested values before use."""
    value = strict_json(text)
    if is_deep(value):
        raise ValueError("JSON nested too deeply")
    return value


def indented_json(value, indent=""):
    """JSON to read, exactly as JavaScript's JSON.stringify(value, null, 2) writes it."""
    if not value or not isinstance(value, (dict, list)):
        if isinstance(value, (bool, int, float)):
            return js_string(value) if math.isfinite(value) else "null"
        return json.dumps(value, ensure_ascii=False)
    inner = indent + "  "
    if isinstance(value, dict):
        rows = ["%s: %s" % (json.dumps(k, ensure_ascii=False), indented_json(v, inner)) for k, v in value.items()]
    else:
        rows = [indented_json(v, inner) for v in value]
    first, last = "{}" if isinstance(value, dict) else "[]"
    return "%s\n%s%s\n%s%s" % (first, inner, (",\n" + inner).join(rows), indent, last)


def json_text(value):
    """Compact JSON, as JavaScript's JSON.stringify(value) writes it, also its numbers. Media is its URL."""
    if isinstance(value, MediaRef):
        value = value.url
    if isinstance(value, dict):
        return "{%s}" % ",".join("%s:%s" % (json_text(js_string(k)), json_text(v)) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return "[%s]" % ",".join(map(json_text, value))
    if isinstance(value, float):
        return js_string(value) if math.isfinite(value) else "null"
    text = json.dumps(value, ensure_ascii=False)
    # Half a surrogate pair, which a model can answer with, has no UTF-8 form: it stays an escape.
    return text if text.isascii() else re.sub("[\ud800-\udfff]", lambda m: "\\u%04x" % ord(m[0]), text)


def wired_text(value):
    """A value arriving by wire at a text port or field: objects and lists travel as JSON."""
    if isinstance(value, MediaRef):
        return value.url
    if isinstance(value, (dict, list, tuple)):
        return json_text(value)
    return value if value is None or isinstance(value, str) else js_string(value)


def tidy_number(n):
    """A float as JSON numbers are written: a whole one is an int."""
    return int(n) if n == int(n) and abs(n) < 1e21 else n


def round_half_up(n):
    """The nearest whole number as JavaScript finds it: 2.5 is 3 (Python's own round makes it 2)."""
    return math.floor(n + 0.5) if math.isfinite(n) else n


def number_of(value):
    """``value`` as a finite number in JavaScript's syntax, or None when it is blank or not one."""
    if is_blank(value) or isinstance(value, bool) or not is_scalar(value):
        return None
    n = js_number(value)
    return tidy_number(n) if math.isfinite(n) else None


def color_of(value):
    """``value`` as #rrggbb, or None. The # may be missing, so 336699 may have been saved as a number."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    digits = re.fullmatch("#?([0-9a-fA-F]{6})", js_trim(js_string(value)))
    return digits and "#" + digits[1].lower()


def number_within(fields, key, default, low, high, integer=False):
    """A numeric field, ``default`` when it is blank, refused outside its limits."""
    if is_blank(fields.get(key)):
        return default
    value = number_of(fields[key])
    if value is None or not low <= value <= high or (integer and not isinstance(value, int)):
        raise NanoodleError("%s must be %sbetween %s and %s — got %s" % (
            key, "an integer " if integer else "", low, high, shown(fields[key])), code="invalid-setting")
    return value


def choice_options(value):
    """The options of a Choice step: its non-empty lines, trimmed."""
    lines = js_string(value).split("\n") if js_truthy(value) and is_scalar(value) else ()
    return [line for line in map(js_trim, lines) if line]


def chosen_option(options, selected):
    """The saved choice (2 picks "2"), else the first option, else None."""
    if selected is not None and is_scalar(selected) and js_string(selected) in options:
        return js_string(selected)
    return options[0] if options else None


def shown(value):
    """A refused value as it reads in an error message."""
    return json.dumps(value, ensure_ascii=False) if isinstance(value, str) else js_string(value)


def timeout_ms(value, what):
    """A stored or passed limit in milliseconds, or None for no limit (missing, blank or 0)."""
    n = 0 if is_blank(value) else math.nan
    if not isinstance(value, bool) and is_scalar(value) and not is_blank(value):
        n = js_number(value)
        # "1e-999" is a limit someone wrote, but reads as 0, which would mean none.
        if n == 0 and isinstance(value, str) and re.search("[1-9]", re.split("[eE]", value, maxsplit=1)[0]):
            n = math.nan
    if not 0 <= n <= MAX_TIMEOUT_MS:
        raise NanoodleError("%s expects milliseconds between 0 and %d" % (what, MAX_TIMEOUT_MS),
                            code="invalid-timeout")
    return tidy_number(n) or None
