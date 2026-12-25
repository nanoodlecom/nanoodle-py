"""Turning what a caller, a saved field or a wire supplies into the value a step runs with.

Everything here is decided before the step's request, so a value that cannot be
meant is an error and not a different, paid request.
"""

import base64
import binascii
import os
import re

from .errors import NanoodleError
from .fields import (color_of, is_blank, is_scalar, kind_name, number_of, shown, text_of, timeout_ms,
                     wired_text)
from .iodef import INPUT_SPECS, SETTING_SPECS
from .media import MEDIA_INLINE_MAX, MediaRef, is_media_link, make_data_url, media_from_file
from .models import current_model
from .unset import js_string, js_trim

MEDIA_KINDS = ("image", "audio", "video", "model3d")
_TRUE_WORDS = ("true", "1", "yes", "on")
_FALSE_WORDS = ("false", "0", "no", "off")


def _field_kinds():
    """(node type, field) -> kind, for every field that holds one text or one number."""
    kinds = {("inpaint", "prompt"): "textarea", ("model3d", "prompt"): "textarea",
             ("choice", "options"): "textarea", ("endpoint", "system"): "textarea"}
    for specs in (INPUT_SPECS, SETTING_SPECS):
        for ntype, rows in specs.items():
            kinds.update({(ntype, row[0]): row[2] for row in rows})
    return kinds


_FIELD_KINDS = _field_kinds()
_TEXT_KINDS = ("text", "textarea", "model")
# How each kind that not every text can be is read (None: it can't), and what messages call it.
_READERS = {"number": (number_of, "a number"), "color": (color_of, "a color such as #efe6d2")}
# Text arrives here and at every port called "text"; every other input port takes media.
_TEXT_PORTS = {"join": ("a", "b"), "endpoint": ("url", "mode")}
# These fields take an object or a list from a wire as it is. An effort that is one counts as none.
_OBJECT_FIELDS = ("modelOpts", "loras", "reasoningEffort")


# ---- run inputs ------------------------------------------------------------------

def _media_url(value, key):
    """The URL of a media input, whatever form the caller gave it in."""
    if isinstance(value, MediaRef):
        return value.url
    if isinstance(value, os.PathLike):
        try:
            return media_from_file(value).url
        except OSError as error:
            raise NanoodleError("input %s: could not read %s (%s)" % (key, value, error.strerror),
                                code="invalid-input") from error
    mime = None
    if isinstance(value, dict) and "data" in value:
        value, mime = value["data"], value.get("mime")
        if isinstance(value, str):
            try:
                value = base64.b64decode(value, validate=True)
            except (binascii.Error, ValueError):
                raise NanoodleError("input %s: 'data' must be bytes or base64 text" % key,
                                    code="invalid-input") from None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return make_data_url(bytes(value), mime)
    if not isinstance(value, str):
        raise NanoodleError(
            "input %s expects media: pass a data:/https URL string, bytes, "
            "{'data': bytes, 'mime': ...} or media_from_file(path)" % key, code="invalid-input")
    return js_trim(value)


def input_value(spec, value, sent_inline=False, options_known=True):
    """Check one run input and return the field value. None and "" leave it empty.

    ``sent_inline``: a step puts this very media into a request. ``options_known``: the
    options of a choice are those in the file.
    """
    if value is None:
        return None
    if spec.kind == "choice":
        choice = text_of(value, "input %s" % spec.key)
        if options_known and spec.options and choice not in spec.options:
            raise NanoodleError("invalid choice %r for %s — options: %s"
                                % (choice, spec.key, ", ".join(spec.options)), code="invalid-input")
        return choice
    if spec.kind not in MEDIA_KINDS:
        return text_of(value, "input %s" % spec.key)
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
        raise NanoodleError(
            "input %s: media is too large to send inline (~4 MB max). nanoodle "
            "sends media as base64 in the request body (NanoGPT has no upload "
            "endpoint) — use a smaller file." % spec.key, code="body-too-large")
    return url


# ---- settings --------------------------------------------------------------------

def fixed_setting_options(spec):
    """The listed options when they are the only values a setting accepts, else None."""
    return list(spec.options) if spec.kind == "select" and spec.options and not spec.open else None


def setting_value(spec, value, stored):
    """Check one setting override before anything runs.

    Each runner reads a setting its own way: a switch is on only for True or
    "true", a mode it does not know falls back to the first mode, and a number
    it cannot read is dropped. A typo would therefore become a different run.
    Normalize what is clearly meant (True, "yes", "JSON" in any case) and refuse
    the rest before the first request. The ``stored`` value may always be sent back.
    """
    def refuse(message, *args):
        return NanoodleError("setting %r " % spec.key + message % args, code="invalid-setting")

    if isinstance(value, (dict, list, tuple, set, bytes, bytearray, MediaRef)):
        raise refuse("expects a single value — got %s", kind_name(value))
    if is_blank(value) or value == stored:
        return value
    if spec.kind == "boolean":
        word = js_trim(js_string(value)).lower()
        if word in _TRUE_WORDS + _FALSE_WORDS:
            return "true" if word in _TRUE_WORDS else "false"
        raise refuse("is a switch — use true or false, got %r", value)
    if spec.kind in _READERS:
        read, what = _READERS[spec.kind]
        number = read(value)
        if number is None:
            raise refuse("expects %s — got %r", what, value)
        if spec.min is not None and number < spec.min:
            raise refuse("must be at least %s — got %r", js_string(spec.min), value)
        if spec.max is not None and number > spec.max:
            raise refuse("must be at most %s — got %r", js_string(spec.max), value)
        return value
    options = fixed_setting_options(spec)
    if options:
        text = js_trim(js_string(value))
        for option in options:
            if text.lower() == option.lower():
                return option
        raise NanoodleError("invalid choice %r for setting %s — options: %s"
                            % (value, spec.key, ", ".join(options)), code="invalid-setting")
    return value


# ---- stored and wired fields -----------------------------------------------------

def tidy_fields(node, wires):
    """Read the stored fields the way every runner should see them.

    Text is text in JavaScript's spelling, a model id is trimmed, and a number
    or color is one; one that cannot be read counts as not set, so the step's default
    applies. A list or object where text belongs is refused, or counts as not set
    under a wire. The stored value is what is left when such a wire brings nothing.
    """
    for field, value in list(node.fields.items()):
        kind = _FIELD_KINDS.get((node.type, field))
        if value is None or kind is None:
            continue
        if kind in _TEXT_KINDS:
            if not is_scalar(value) and wires.fed(node.id, field):
                node.fields[field] = None
                continue
            text = text_of(value, "node %s: %s" % (node.id, field))
            node.fields[field] = current_model(node.type, text) if kind == "model" else text
        elif kind in _READERS:
            node.fields[field] = _READERS[kind][0](value)


def defaults_of(node, fields):
    """The defaults of those ``fields`` whose wire brings nothing and that hold nothing either."""
    return {row[0]: row[4] for row in INPUT_SPECS.get(node.type, ())
            if row[0] in fields and is_blank(node.fields.get(row[0])) and not is_blank(row[4])}


def wired_field(node, field, value):
    """The value a wire puts into ``field``. A number or color that cannot be read is an error here:
    the sender meant something, and the default would be a different paid request."""
    if field == "timeoutMs":
        return timeout_ms(wired_text(value), "node %s timeoutMs" % node.id)
    if field in _OBJECT_FIELDS:
        return value
    text = wired_text(value)
    kind = _FIELD_KINDS.get((node.type, field))
    if kind in _READERS and not is_blank(text):
        read, what = _READERS[kind]
        value = read(text)
        if value is None:
            raise NanoodleError("%s expects %s, got %s" % (field, what, shown(text)), code="invalid-setting")
        return value
    if kind == "model" and text:
        return current_model(node.type, text)
    return js_trim(text) if kind in MEDIA_KINDS and text else text


def wired_input(node, port, value):
    """The value a wire puts into an input port. An ``images`` output is a list. Edit sends every
    picture of it and a custom endpoint gets it as it is; any other step takes the first one."""
    if port == "text" or port in _TEXT_PORTS.get(node.type, ()):
        return wired_text(value)
    several = [v for v in (value if isinstance(value, list) else [value]) if not is_blank(v)]
    for v in several:
        if isinstance(v, MediaRef):     # a file step hands on whatever its own wire brought
            v = v.url
        # A path is a link on the provider's site; the step reads it, or refuses it, itself.
        if not isinstance(v, str) or not (is_media_link(v) or js_trim(v).startswith("/")):
            raise NanoodleError("the %s input takes media — the wire brings %s" % (
                port, "text that is neither a link nor a file" if isinstance(v, str) else kind_name(v)),
                code="invalid-input")
    if isinstance(value, list) and node.type in ("edit", "endpoint") and len(several) > 1:
        return several
    return several[0] if several else ""
