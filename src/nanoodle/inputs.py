"""Turning what a caller, a saved field or a wire supplies into the value a step runs with.

Everything here is decided before the step's request, so a value that cannot be
meant is an error and not a different, paid request.
"""

import base64
import binascii
import os
import re

from .atelier import design_target
from .documents import check_document, store_document
from .errors import NanoodleError
from .fields import (BOOLEAN_WORDS, color_of, is_blank, is_scalar, kind_name, known_word, number_of, shown,
                     safe_json, text_of, timeout_ms, wired_text)
from .graph import ART_GENERATORS, GAME_NETWORKS, MOTION_FILMS, NETWORK_PORTS, NODE_TYPES, TRAINED_PORT_RE
from .iodef import INPUT_SPECS, SETTING_SPECS
from .media import (MEDIA_INLINE_MAX, MediaRef, as_url, is_data_url, kind_of_file, make_data_url, media_from_file,
                    request_too_large)
from .models import current_model
from .motion_plan import director_target
from .unset import js_string, js_trim
from .video_reference import JSON_PORTS

MEDIA_KINDS = ("image", "audio", "video", "model3d", "document")


def _field_kinds():
    """(node type, field) -> kind, for every field that holds one text or one number."""
    kinds = {("inpaint", "prompt"): "textarea", ("model3d", "prompt"): "textarea",
             ("choice", "options"): "textarea", ("choice", "selected"): "textarea", ("endpoint", "system"): "textarea",
             ("upload", "url"): "textarea", ("aupload", "url"): "textarea", ("vupload", "url"): "textarea",
             ("split", "names"): "textarea",
             ("edit", "negativePrompt"): "textarea", ("inpaint", "negativePrompt"): "textarea",
             ("inpaint", "image"): "image", ("inpaint", "mask"): "image", ("model3d", "image"): "image"}
    for specs in (INPUT_SPECS, SETTING_SPECS):
        for ntype, rows in specs.items():
            if ntype in (*MOTION_FILMS, *GAME_NETWORKS, "transitionvideo"):   # these steps validate raw settings
                continue
            kinds.update({(ntype, row[0]): row[2] for row in rows})
    return kinds


def _option_words(options):
    return {option.lower(): option for option in options}


def _field_words():
    """(node type, field) -> the words of every yes/no field and closed list of choices, for known_word."""
    words = {(ntype, field): BOOLEAN_WORDS if kind == "boolean" else _option_words(options)
             for ntype, rows in SETTING_SPECS.items() if ntype not in (*MOTION_FILMS, *GAME_NETWORKS, "transitionvideo")
             for field, _label, kind, _default, options, *more in rows
             if kind == "boolean" or (kind == "select" and options and not (more and more[0].get("open")))}
    del words["decide", "gate"]     # it stops everything below it, so only true and "true" switch it on
    return words


_FIELD_KINDS = _field_kinds()
_FIELD_WORDS = _field_words()
_TEXT_KINDS = ("text", "textarea", "model")
# How each kind that not every text can be is read (None: it can't), and what messages call it.
_READERS = {"number": (number_of, "a number"), "color": (color_of, "a color such as #efe6d2")}
# Text arrives here, at every port called "text" and where a video step takes a list as JSON; every
# other input port takes media. A document is always the file itself.
_TEXT_PORTS = {"join": ("a", "b"), "endpoint": ("url", "mode"), "llm": ("document",), "game": tuple(NETWORK_PORTS),
               "trainnet": ("network",)}


def _json_of(kind):
    def read(text):
        try:
            value = safe_json(text)
        except (ValueError, RecursionError):
            return None
        return value if isinstance(value, kind) else None
    return read


# Fields that hold an object or a list. By wire they arrive as JSON text.
_WIRED_JSON = {"modelOpts": (_json_of(dict), "a JSON object"), "loras": (_json_of(list), "a JSON list")}


def may_misread(ntype, field):
    """Could the step refuse the text of a wire before any paid request?"""
    return (_FIELD_KINDS.get((ntype, field)) in _READERS or field in _WIRED_JSON
            or (ntype, field) in (("transcribe", "output"), ("tts", "instructions"))
            or field in ("extraJson", "timeoutMs") or (field == "url" and ntype != "endpoint"))


# ---- run inputs ------------------------------------------------------------------

def _opened(value, key):
    """The file behind a path as a MediaRef. Any other value as it is."""
    if not isinstance(value, os.PathLike):
        return value
    try:
        return media_from_file(value)
    except OSError as error:
        raise NanoodleError("input %s: could not read %s (%s)" % (key, value, error.strerror),
                            code="invalid-input") from error


def _held_bytes(value, key):
    """The ``data`` of a dict, which can be base64 text."""
    data = value["data"]
    try:
        return base64.b64decode(data, validate=True) if isinstance(data, str) else bytes(memoryview(data))
    except (binascii.Error, ValueError, TypeError):
        raise NanoodleError("input %s: 'data' must be bytes or base64 text" % key, code="invalid-input") from None


def _document_url(value, key):
    """A document as a graph keeps it. Its name says what kind it is, so bytes alone will not do."""
    value, held = _opened(value, key), None
    url = as_url(value)
    if isinstance(value, MediaRef) and value.name and is_data_url(url):
        held = {"data": value.bytes(), "name": value.name, "mime": value.mime}
    elif isinstance(value, dict) and value.get("data") is not None:
        held = {**value, "data": _held_bytes(value, key)}
    try:
        if held:
            return store_document(held["data"], js_string(held.get("name") or ""), held.get("mime"))
        if not is_data_url(url):
            raise NanoodleError('expected a file with its name, as media_from_file("report.pdf") or {"data": bytes, '
                                '"name": "report.pdf"} gives it, or --input KEY=@report.pdf does', code="invalid-input")
        check_document(url)
        return url
    except NanoodleError as error:
        raise NanoodleError("input %s: %s" % (key, error), code=error.code) from error


def _media_url(value, key):
    """The URL of a media input, whatever form the caller gave it in."""
    value, mime = _opened(value, key), None
    if isinstance(value, MediaRef):
        return value.url
    if isinstance(value, dict) and "data" in value:
        value, mime = _held_bytes(value, key), value.get("mime")
    if isinstance(value, (bytes, bytearray, memoryview)):
        return make_data_url(bytes(value), mime)
    if not isinstance(value, str):
        raise NanoodleError(
            "input %s expects media: pass a data:/https URL string, bytes, "
            "{'data': bytes, 'mime': ...} or media_from_file(path)" % key, code="invalid-input")
    return js_trim(value)


def input_value(spec, value, sent_inline=False):
    """Check one run input and return the field value. None and "" leave it empty.

    ``sent_inline``: it has to fit into a request, unless it is a picture.
    """
    if value is None:
        return None
    if spec.kind == "choice":
        choice = text_of(value, "input %s" % spec.key)
        if spec.options and choice not in spec.options:
            raise NanoodleError("invalid choice %r for %s — options: %s"
                                % (choice, spec.key, ", ".join(spec.options)), code="invalid-input")
        return choice
    if spec.kind not in MEDIA_KINDS:
        return text_of(value, "input %s" % spec.key)
    if spec.kind == "document":
        return "" if is_blank(value) else _document_url(value, spec.key)
    url = _media_url(value, spec.key)
    if not url:
        return url
    # a bare filename/path would ride verbatim into a PAID request body —
    # refuse anything that isn't a data:/http(s) URL before spending
    if not re.match(r"^(data:|https?:)", url, re.I):
        raise NanoodleError(
            "input %s: expected a data: URL, an http(s) URL, bytes, or "
            "media_from_file(path) — got a plain string. For a local file use "
            "media_from_file(%r)." % (spec.key, url[:60]), code="invalid-input")
    # Pictures are made smaller before they are sent; sound and clips cannot be.
    if sent_inline and spec.kind != "image" and url[:5].lower() == "data:" and len(url) > MEDIA_INLINE_MAX:
        raise NanoodleError("input %s: %s" % (spec.key, request_too_large({kind_of_file(url): len(url)})),
                            code="body-too-large")
    return url


# ---- settings --------------------------------------------------------------------

def fixed_setting_options(spec):
    """The listed options when they are the only values a setting accepts, else None."""
    return list(spec.options) if spec.kind == "select" and spec.options and not spec.open else None


def setting_value(spec, value, stored, *, node_type=None):
    """Check one setting override before anything runs.

    Each runner reads a setting its own way: a switch is on only for True or
    "true", a mode it does not know falls back to the first mode, and a number
    it cannot read is dropped. A typo would therefore become a different run.
    Normalize what is clearly meant (True, "yes", "JSON" in any case) and refuse
    the rest before the first request. Both directors must choose a valid target even on a repeated override.
    """
    def refuse(message, *args):
        return NanoodleError("setting %r " % spec.key + message % args, code="invalid-setting")

    if spec.field == "target":  # Both directors require a valid target even on a repeated override.
        read_target = design_target if node_type == "artdirector" else director_target
        return read_target({"target": value})
    if isinstance(value, (dict, list, tuple, set, bytes, bytearray, MediaRef)):
        raise refuse("expects a single value — got %s", kind_name(value))
    if is_blank(value):
        return value
    # Normalize even a repeated override. Motion films read the stored fields verbatim.
    # A saved list or object can stringify to the same text as an invalid override.
    same = is_scalar(stored) and js_trim(js_string(value)) == js_trim(js_string("" if stored is None else stored))
    if spec.kind == "boolean":
        word = known_word(BOOLEAN_WORDS, value)
        if same or word in ("true", "false"):
            return js_string(word)
        raise refuse("is a switch — use true or false, got %r", value)
    if spec.kind in _READERS:
        read, what = _READERS[spec.kind]
        parsed = read(value)
        if same:
            return parsed if spec.kind == "color" and parsed else js_string(value)
        if parsed is None:
            raise refuse("expects %s — got %r", what, value)
        if spec.min is not None and parsed < spec.min:
            raise refuse("must be at least %s — got %r", js_string(spec.min), value)
        if spec.max is not None and parsed > spec.max:
            raise refuse("must be at most %s — got %r", js_string(spec.max), value)
        return parsed if spec.kind == "color" else value
    options = fixed_setting_options(spec)
    if options:
        option = known_word(_option_words(options), value)
        if same or option in options:
            return js_string(option)
        raise NanoodleError("invalid choice %r for setting %s — options: %s"
                            % (value, spec.key, ", ".join(options)), code="invalid-setting")
    return js_string(value)     # as the editor saves it


# ---- stored and wired fields -----------------------------------------------------

def _read_field(node, field):
    """A stored value the way every runner should see it.

    Text is text in JavaScript's spelling, a model id and a link are trimmed, and a number
    or color is one; one that cannot be read counts as not set, so the step's default
    applies. A yes/no value and a choice get the spelling the steps compare. A list or
    object where text belongs is refused.
    """
    value = node.fields.get(field)
    kind, words = _FIELD_KINDS.get((node.type, field)), _FIELD_WORDS.get((node.type, field))
    if value is None or kind is None:
        return value
    if words:
        return known_word(words, value)
    if kind in _TEXT_KINDS:
        text = text_of(value, "node %s: %s" % (node.id, field))
        return current_model(node.type, text) if kind == "model" else text
    if kind in _READERS:
        read = _READERS[kind][0](value)
        if node.type in (*ART_GENERATORS, "moveset", "animated", "lipsync3d") and read is None and not is_blank(value):
            raise NanoodleError("%s needs a number for %s." % (NODE_TYPES[node.type]["title"], field),
                                code="invalid-setting", node_id=node.id)
        return read
    return js_trim(value) if kind in MEDIA_KINDS and isinstance(value, str) else value


def tidy_fields(node, wired):
    """Read the stored fields, but none of the ``wired`` ones: see ``stored_field``."""
    # This setting cannot be wired. Check it after overrides, even on a conditional or skippable step.
    if node.type == "motiondirector" and "target" in node.fields:
        node.fields["target"] = director_target(node.fields, node_id=node.id)
    if node.type == "artdirector":
        node.fields["target"] = design_target(node.fields, node_id=node.id)
    for field in node.fields:
        if field not in wired:
            node.fields[field] = _read_field(node, field)


def stored_field(node, field):
    """What is stored below a wire that brought nothing, read as it is without the wire: with the default of an input
    when it is unset. What cannot be read counts as unset too, because the run may be under way."""
    try:
        value = _read_field(node, field) if field != "timeoutMs" else timeout_ms(node.fields.get(field), field)
    except NanoodleError:
        value = None
    default = next((row[4] for row in INPUT_SPECS.get(node.type, ()) if row[0] == field), None)
    return default if value in (None, "") and not is_blank(default) else value


def wired_field(node, field, value):
    """The value a wire puts into ``field``. A number, color or JSON that cannot be read is an error
    here: the sender meant something, and the default would be a different paid request."""
    if field == "timeoutMs":
        return timeout_ms(wired_text(value), "node %s timeoutMs" % node.id)
    if field == "reasoningEffort" and not is_scalar(value):
        return None
    kind, words = _FIELD_KINDS.get((node.type, field)), _FIELD_WORDS.get((node.type, field))
    text = wired_text(value[0] if kind in MEDIA_KINDS and isinstance(value, list) and value else value)
    if words:
        return known_word(words, text)
    if kind in _READERS or field in _WIRED_JSON:
        if is_blank(text):
            return None
        read, what = _READERS.get(kind) or _WIRED_JSON[field]
        value = read(text)
        if value is None:
            raise NanoodleError("%s expects %s — got %s" % (field, what, shown(text[:60])), code="invalid-setting")
        return value
    if kind == "model" and text:
        return current_model(node.type, text)
    return js_trim(text) if kind in MEDIA_KINDS and text else text


def takes_text(node, port):
    return (port == "text" or port in JSON_PORTS or port in _TEXT_PORTS.get(node.type, ())
            or node.type == "game" and bool(TRAINED_PORT_RE.fullmatch(port)))
