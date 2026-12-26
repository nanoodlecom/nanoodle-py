"""Split text: takes fields out of a JSON answer, or lines out of a list. The rules are in SPEC-engine, "Split text".

The texts come from models, so every pattern here takes time in proportion to the length of the text.
"""

import json
import re
from itertools import islice

from .errors import NanoodleError
from .fields import json_text
from .unset import _JS_SPACE, js_string, js_trim

# What a step takes when its file does not say, and how many things at most.
SPLIT_NAMES = "title\nprompt"
SPLIT_MAX = 8
# An answer never holds JSON as deep as this.
_DEEPEST = 100
# Brackets of a text that may be the start of JSON.
_MAX_TRIES = 100


def split_names(fields):
    """What the step takes, which is also what its outputs are called."""
    saved = fields.get("names")
    lines = (SPLIT_NAMES if saved is None else js_string(saved)).split("\n")
    names = (js_trim(re.sub(r'["\\]', "", line)) for line in lines)
    return list(dict.fromkeys(filter(None, names)))[:SPLIT_MAX]


def _stop(message, code="invalid-input"):
    return NanoodleError(message, code=code)


def check_names(fields):
    """Refuse a step that has nothing to take."""
    if not split_names(fields):
        raise _stop("Type at least one name.", "invalid-setting")


# ---- the rows of the answer --------------------------------------------------------

_WS = "[%s]" % re.escape(_JS_SPACE)
_FENCE = re.compile(_WS + r"*`{3,}[^`{[]*")
_MARKER = re.compile(_WS + r"*(?:[-*•]|[0-9]{1,3}[.)])" + _WS + "+")


def _filled(rows):
    return [row for row in rows if js_trim(row) and not _FENCE.fullmatch(row)]


def _without_marker(row):
    marker = _MARKER.match(row)
    return row[marker.end():] if marker else row


def _before_closing(row):
    """The row without the three or more backticks at its end, or None."""
    text = row.rstrip(_JS_SPACE)
    before = text.rstrip("`")
    return before if len(text) - len(before) >= 3 else None


def _answer_rows(rows):
    """The rows that hold the answer: those between the fences, when there are any."""
    fence = next((i for i, row in enumerate(rows) if _FENCE.fullmatch(row)), None)
    if fence is None or any(map(_MARKER.match, rows[:fence])):
        return rows
    inside = []
    for row in rows[fence + 1:]:
        last = _before_closing(row)
        inside.append(row if last is None else last)
        if last is not None:
            break
    return inside if _filled(inside) else rows


# ---- the JSON in it ----------------------------------------------------------------

_BRACKET = re.compile(r"[{[]")
# A whole string, also one that is never closed, or a bracket outside of strings.
_TOKEN = re.compile(r'"(?:[^"\\]+|\\.)*+(?:"|\\?\Z)|[\[\]{}]', re.S)
_JSON_START = re.compile(
    r"""[\[{0}]{{0,99}}(?:["']|/[/*]|\{{[{0}]{{0,99}}(?:["']|/[/*]|[\w$-]{{1,99}}[{0}]{{0,9}}:))""".format(
        re.escape(_JS_SPACE)), re.A)
_WHOLE = re.compile("[0-9]+")
_BROKEN = object()      # JSON that no step can use


def _object(pairs):
    """A JSON object with its keys in JavaScript's order: whole numbers come first."""
    found = dict(pairs)
    whole = sorted((key for key in found if re.fullmatch("0|[1-9][0-9]{0,9}", key) and int(key) < 2 ** 32 - 1), key=int)
    return {**{key: found[key] for key in whole}, **found} if whole else found


def _refuse(name):
    raise ValueError("%s is not valid JSON" % name)


def _read(text):
    return json.loads(text, object_pairs_hook=_object, parse_int=float, parse_constant=_refuse)


def _is_json(text):
    """Is this JSON, however deep it goes? Every hundred levels are read by themselves, from the inside out."""
    parts, depth, last = [[]], 0, 0
    try:
        for token in _TOKEN.finditer(text):
            at = token.start()
            if text[at] in "[{":
                depth += 1
                if depth % _DEEPEST == 0:
                    parts[-1].append(text[last:at])
                    parts.append([])
                    last = at
            elif text[at] in "]}":
                if depth % _DEEPEST == 0 and len(parts) > 1:
                    _read("".join(parts.pop()) + text[last:at + 1])
                    parts[-1].append("0")
                    last = at + 1
                depth -= 1
        _read("".join(parts[0]) + text[last:])
    except ValueError:
        return False
    return len(parts) == 1


def _items(value):
    return value.values() if isinstance(value, dict) else value


def _is_deep(value):
    level = [value]
    for _ in range(_DEEPEST):
        level = [item for found in level for item in _items(found) if isinstance(item, (dict, list))]
    return bool(level)


def _parsed(text):
    """The object or list that a text is, None when it is none, _BROKEN when it is too deep."""
    try:
        value = _read(text)
    except ValueError:
        return None
    except RecursionError:
        return _BROKEN if _is_json(text) else None
    if not isinstance(value, (dict, list)):
        return None
    return _BROKEN if _is_deep(value) else value


def _ends(text, starts):
    """Where the bracket at each of these places is closed, 0 when it never is. Brackets in strings do not count."""
    ends = {}
    for start in starts:
        if start in ends:
            continue
        opened, depth = [], 0       # one pass answers for every bracket that it does not see inside a string
        for token in _TOKEN.finditer(text, start):
            at = token.start()
            if text[at] in "[{":
                depth += 1
                if at <= starts[-1]:
                    ends[at] = 0
                    opened.append((depth, at))
            elif text[at] in "]}":
                if opened and opened[-1][0] == depth:
                    ends[opened.pop()[1]] = at + 1
                depth -= 1
                if not opened and at > starts[-1]:
                    break
    return ends


class _Json(object):
    """The first JSON in a text. ``value`` is _BROKEN when it is cut off, broken or too deep. ``whole``: there is
    nothing else in the text. ``own_line``: it starts a line."""

    def __init__(self, value, whole=False, own_line=True):
        self.value, self.whole, self.own_line = value, whole, own_line


def _holds_data(value):
    return any(isinstance(item, (dict, list, str)) for item in value) if isinstance(value, list) else bool(value)


def _find_json(text):
    whole = _parsed(text)
    if whole is not None:
        return _Json(whole, whole=True)
    starts = [bracket.start() for bracket in islice(_BRACKET.finditer(text), _MAX_TRIES)]
    ends = _ends(text, starts)
    for start in starts:
        value = _parsed(text[start:ends[start]]) if ends[start] else None
        if value is None and _JSON_START.match(text, start):
            value = _BROKEN
        if value is _BROKEN or (value is not None and _holds_data(value)):
            return _Json(value, own_line=not js_trim(text[text.rfind("\n", 0, start) + 1:start]))
    return None


# ---- what it has under a name --------------------------------------------------------

def _entries(value):
    return value.items() if isinstance(value, dict) else ((str(i), item) for i, item in enumerate(value))


def _paths(value, at="", out=None):
    """The names of what a JSON answer holds, one more than a message shows."""
    out = [] if out is None else out
    for key, item in _entries(value):
        if len(out) > 12:
            break
        if isinstance(item, (dict, list)):
            _paths(item, at + key + ".", out)
        elif item is not None:
            out.append(at + key if at or isinstance(value, dict) else str(int(key) + 1))
    return out


def _index(digits):
    """These digits as a number. There can be thousands of them, and no list is that long."""
    return int(digits[:10])


def _own(value, key):
    if isinstance(value, dict):
        return value.get(key)
    if isinstance(value, list) and re.fullmatch("0|[1-9][0-9]*", key) and _index(key) < len(value):
        return value[_index(key)]
    return None


def _at_path(value, name):
    for key in name.split("."):
        value = _own(value, key)
    return value


def _find(found, lines, name):
    """What the text has under this name. A number counts the items of a list, or the lines when there is none."""
    items = None
    if _WHOLE.fullmatch(name):
        if found is None:
            items = lines
        elif isinstance(found.value, list):
            items = found.value
        elif not found.whole and _own(found.value, name) is None:
            items = lines
    if items is not None:
        line = _index(name.lstrip("0") or "0")
        value = items[line - 1] if 0 < line <= len(items) else None
    else:
        value = _own(found.value, name) if found else None
        if value is None and found:
            value = _at_path(found.value, name)
    if value is not None:
        return json_text(value) if isinstance(value, (dict, list)) else js_string(value)
    if items is not None:
        raise _stop("There is no line %s in this list of %d." % (name, len(items)))
    if not found:
        raise _stop("This text has no JSON in it, so there is no “%s”. Set the LLM’s output format to JSON, or type "
                    "line numbers." % name)
    has = _paths(found.value)
    raise _stop("There is no “%s” in this text. It has: %s" % (
        name, ", ".join(has[:12]) + (" …" if len(has) > 12 else "") if has else "{}"))


def split_text(fields, text):
    """The outputs of the step by name. Raises when the text does not hold one, unless the step gives an empty text
    for it."""
    check_names(fields)
    leaves_empty = fields.get("missing") == "empty"
    rows = ("" if text is None else js_string(text)).replace("\r\n", "\n").split("\n")
    if not _filled(rows) and not leaves_empty:
        raise _stop("There is no text to split.", "missing-input")
    inside = _answer_rows(rows)
    marked = [row for row in _filled(inside) if _MARKER.match(row)]
    lines = [js_trim(_without_marker(row)) for row in (marked if len(marked) > 1 else _filled(inside))]
    near = _find_json(js_trim("\n".join(inside)))
    found = near or (None if inside is rows else _find_json("\n".join(rows)))
    # A list that quotes some JSON in its items is still a list.
    in_item = near and not near.whole and not near.own_line and len(marked) > 1 and (
        near.value is _BROKEN or isinstance(near.value, list))
    out = {}
    for name in split_names(fields):
        source = found if not _WHOLE.fullmatch(name) else None if in_item else near
        if source and source.value is _BROKEN:
            raise _stop("The JSON in this text is cut off or broken. Run the step it comes from again, or ask for a "
                        "shorter answer.")
        try:
            out[name] = _find(source, lines, name)
        except NanoodleError:
            if not leaves_empty:
                raise
            out[name] = ""
    return out
