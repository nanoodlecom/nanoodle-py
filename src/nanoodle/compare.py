"""Compare: yes or no without a model. Is the number in a text high enough, or is a word in it? The rules are in
docs/SPEC-engine.md, "Compare".
"""

import re

from .errors import NanoodleError
from .unset import _JS_SPACE, js_string, js_trim
from .wired_settings import MARKS, number_in, short_text, without


def _way_of(fields):
    way = fields.get("op")
    return way if way in ("at most", "equals", "contains") else "at least"


def _needs_numbers(way):
    return way.startswith("at ")


def _number_of(text):
    """Read as a setting reads one, but 85% counts as 85."""
    return number_in(text.replace("%", ""))


def _value_of(fields):
    value = fields.get("value")
    return "" if value is None else js_trim(js_string(value))


def _flat(text):
    return re.sub("[%s]+" % re.escape(_JS_SPACE), " ", text.lower())


def _bare(text):
    """"**Yes.**" is the word yes."""
    flat = _flat(text)
    return without(MARKS + " ", flat) or flat


def check_compare_value(fields):
    """Raise when the value of a Compare fits no text."""
    value = _value_of(fields)
    if not value:
        raise NanoodleError("Type what to compare with.", code="invalid-setting")
    if _needs_numbers(_way_of(fields)) and _number_of(value) is None:
        raise NanoodleError("“%s” is not one number. Type one number to compare with." % short_text(value),
                            code="invalid-setting")


def compare_text(fields, text):
    """The outputs of a Compare whose value was checked: the text on the side of the answer, or the answer itself when
    the text is blank."""
    way, value, text = _way_of(fields), _value_of(fields), js_trim(text)
    by_number = _needs_numbers(way) or (way == "equals" and re.fullmatch("[-−–]?[0-9.,]+ ?%?", value))
    got = _number_of(text) if by_number else None
    limit = None if got is None else _number_of(value)
    if got is None and _needs_numbers(way):
        if not text:
            raise NanoodleError("There is no text to compare.", code="missing-input")
        raise NanoodleError("“%s” is not one number, so it can’t be compared. Have the step before answer with a "
                            "number only." % short_text(text), code="invalid-input")
    if way == "at least":
        is_yes = got >= limit
    elif way == "at most":
        is_yes = got <= limit
    elif way == "contains":
        is_yes = _flat(value) in _flat(text)
    else:
        is_yes = (got is not None and got == limit) or _bare(text) == _bare(value)
    branch = "yes" if is_yes else "no"
    return {branch: text or branch, "decision": {"branch": branch, "bare": not text,
                                                 "saw": short_text(text) if got is None else js_string(got)}}
