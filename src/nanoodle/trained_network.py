"""Check saved Train Network records before a writer starts, without opening the maker page.

Keep these checks in step with readTrained and sourceOf in nanoodle-js/src/trainnet/network.mjs.
The maker still reads the original text. Only an edit needs the program that made the examples.
"""

import base64
import re
import struct

from .errors import NanoodleError
from .fields import strict_json
from .graph import TRAINED_PORT_RE
from .media import as_url, is_data_url, parse_data_url
from .prompt_caps import utf16_len
from .unset import _JS_SPACE

TRAINED_MAX = 4
FROM_TRAINER = object()  # A guaranteed network output whose weights are not known until the run.
_INVALID = ("this is not a network from Train Network, or it was changed. "
            "Connect the network output of Train Network")
_NAME = re.compile("[a-z][a-z0-9_]{0,19}")
_COLOR = re.compile("#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})", re.I | re.ASCII)
_SAVED_MARKERS = ('<script id="nanoodle-files-networks">', ";const trained=")
_UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069<>\x60"
                     + re.escape(_JS_SPACE.replace(" ", "")) + r"]|  ")


def _require(ok):
    if not ok:
        raise ValueError


def _integer(value, low, high):
    _require(type(value) in (int, float) and low <= value <= high and int(value) == value)
    return int(value)


def _words(text, limit):
    _require(isinstance(text, str) and utf16_len(text) <= limit and text.strip(" ") == text and not _UNSAFE.search(text))


def _names(values):
    for word in values:
        _require(isinstance(word, str) and _NAME.fullmatch(word) and word not in ("seed", "constructor", "prototype"))
    _require(len(set(values)) == len(values))


def _bytes(text, count, *, floats=False):
    if floats:
        count *= 4
    _require(isinstance(text, str) and len(text) == ((count + 2) // 3) * 4)
    raw = base64.b64decode(text, validate=True)
    _require(len(raw) == count)
    if floats:
        _require(all(abs(value) < 10_000 for value, in struct.iter_unpack("<f", raw)))


def _table(data, rows, width, *, bias=False):
    _bytes(data["data"], rows * width)
    _bytes(data["scale"], rows, floats=True)
    if bias:
        _bytes(data["bias"], rows, floats=True)


def _check_record(text, editing):
    _require(isinstance(text, str) and utf16_len(text) < 1_200_000)
    net = strict_json(text)
    _require(net["nanoodle"] == "trained-network")
    _integer(net["version"], 1, 1)
    _integer(net["size"], 32, 32)
    frames = _integer(net["frames"], 1, 8)
    _require(frames in (1, 8))
    rows, code = _integer(net["rows"], 8, 1024), _integer(net["code"], 4, 48)
    _require(type(net["seconds"]) in (int, float) and .1 <= net["seconds"] <= 20)
    _require(isinstance(net["wrap"], list) and len(net["wrap"]) == 2)
    _require(all(type(value) is bool for value in [*net["wrap"], net["loop"], net["smooth"]]))
    for key, limit in (("title", 60), ("summary", 300), ("use", 900)):
        _words(net[key], limit)
    _require(net["title"])
    if editing:
        _require(isinstance(net["source"], str) and 0 < utf16_len(net["source"]) <= 60_000)

    values, colors, traits = net["values"], net["colors"], net["traits"]
    _require(isinstance(values, list) and 1 <= len(values) <= 4)
    _names(values)
    _require(isinstance(colors, list) and all(isinstance(c, str) and _COLOR.fullmatch(c) for c in colors))
    if values[0] == "red":
        _require(values in (["red", "green", "blue"], ["red", "green", "blue", "alpha"]) and not colors)
    else:
        _require(2 <= len(colors) <= 8)
    _require(isinstance(traits, list) and len(traits) <= 4)
    _names([trait["name"] for trait in traits])
    for trait in traits:
        _words(trait["about"], 120)

    # A 4 by 4 projection, three 3 by 3 convolutions and the output layer.
    _require(isinstance(net["widths"], list) and len(net["widths"]) == 4)
    widths = [_integer(width, 4, 96) for width in net["widths"]]
    shapes = [(16 * widths[0], code), *((b, 9 * a) for a, b in zip(widths, widths[1:])),
              (frames * len(values), 9 * widths[-1])]
    _require(isinstance(net["layers"], list) and len(net["layers"]) == len(shapes))
    for layer, shape in zip(net["layers"], shapes):
        _table(layer, *shape, bias=True)
    _table(net["particles"], rows, code)
    _bytes(net["known"], rows * len(traits))


def check_trained(kind, inputs):
    """Only nonempty, distinct trained ports count. Built-in network recipes are separate."""
    editing = kind == "trainnet"
    records = [text for port, text in inputs.items() if text and trained_port(kind, port)]
    if len(records) > TRAINED_MAX:
        raise NanoodleError(f"A game takes at most {TRAINED_MAX} trained networks.", code="invalid-input")
    for text in records:
        if text is not FROM_TRAINER:
            try:
                _check_record(text, editing)
            except (ValueError, TypeError, KeyError, RecursionError):
                raise NanoodleError(_INVALID, code="invalid-input") from None


def trained_port(kind, port):
    return port == "network" if kind == "trainnet" else bool(TRAINED_PORT_RE.fullmatch(port))


def has_saved_networks(value):
    """A cheap filter for local pages. Only the shared Game unpacker reads the records."""
    page = as_url(value)
    if is_data_url(page):
        try:
            data = parse_data_url(page)[1]
        except (NanoodleError, UnicodeError):
            return False
        return all(marker.encode() in data for marker in _SAVED_MARKERS)
    return (isinstance(page, str) and page.lstrip(_JS_SPACE).startswith("<")
            and all(marker in page for marker in _SAVED_MARKERS))
