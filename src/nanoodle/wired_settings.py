"""A text that a wire brings to a setting becomes a value that the editor's control for it could hold: "about 8
seconds" is the length 8, "portrait" the upright size of the list.

The texts come from models. So every pattern here takes time in proportion to the length of the text, also when it
was made to be slow.
"""

import math
import re
from collections import namedtuple

from .errors import NanoodleError
from .fields import number_of, round_half_up, tidy_number, yes_no
from .image_options import suits_step
from .media import holds_file
from .model_settings import choices_of
from .setting_kit import Setting
from .setting_ports import OPTION_STEPS, option_key
from .source_shape import shape_of, sides_of
from .steps import as_dict
from .unset import _JS_SPACE, js_number, js_string, js_trim, js_truthy

_I = re.I | re.A


def _refusal(message):
    return NanoodleError(message, code="invalid-setting")


def unread():
    return _refusal("This model’s settings are not known, so the value from the wire can’t be used. Check your "
                    "connection or pick another model.")


# ---- what a text says. White space is one blank here, never more -------------------

_CLOCK = re.compile(r" ?([0-9]{1,2})(?::([0-5][0-9])| ?m(?:in[a-z]*)?\.? ?([0-9]+) ?s?(?:ec[a-z]*)?\.?) ?")
_NUMBER = re.compile(r"[0-9]+(?:[.,][0-9]+)*")


def number_in(text, time=False, percent=False):
    """The one number in a text: "8", "8 seconds", "about 8s", ".5". With ``time``, minutes count too ("1:30", "2 min").
    None when there is none, more than one, or one of something else: "3 shots" is no length. "30%" counts with
    ``percent`` only."""
    text = text.lower()
    clock = _CLOCK.fullmatch(text) if time else None
    if clock:
        return float(clock[1]) * 60 + float(clock[2] or clock[3])
    numbers = _NUMBER.finditer(text)
    found = next(numbers, None)
    if not found or next(numbers, None):
        return None
    digits, rest = found[0], text[found.end():]
    # What stands right before the digits. Three characters hold a point, a sign, and what is before those.
    before = text[max(0, found.start() - 3):found.start()]
    head = re.sub(r"(^|[^\w.,])[.,]\Z", r"\1", before, flags=re.A)
    whole = re.fullmatch("[0-9]{1,3}(?:,[0-9]{3})+", digits)
    x = js_number("." + digits if head != before else digits.replace(",", "") if whole else digits.replace(",", ".", 1))
    if not math.isfinite(x):
        return None
    if re.search(r"(?:^|[^\w.])[-−–]\Z", head, re.A):
        x = -x
    if re.match(" ?%", rest):
        return x if percent else None
    unit = re.match(" ?-?([a-zà-ÿ秒分]+)", rest) if time else None
    unit = unit[1] if unit else "s"
    if re.fullmatch("s|se[ckg].*|秒.*", unit):
        return x
    if re.fullmatch("m|min.*|分.*", unit):
        return x * 60
    return x / 1000 if re.fullmatch("ms|milli.*", unit) else None


_SHAPE_WORDS = {"landscape": 16 / 9, "horizontal": 16 / 9, "wide": 16 / 9, "widescreen": 16 / 9,
                "portrait": 9 / 16, "vertical": 9 / 16, "tall": 9 / 16, "square": 1}
_SIDES = re.compile(r"(?<![0-9])([0-9]+(?:\.[0-9]+)?) ?([:/x×*]) ?([0-9]+(?:\.[0-9]+)?)")

# A shape that a text or a choice names. ``pixels`` is None without a size. ``word``: a word named it. ``tier`` is the
# resolution in "720p_9:16". ``exact``: the choice is written as pixels.
_Shape = namedtuple("_Shape", "ratio pixels word tier exact", defaults=(None, False, "", False))


def _shape_in(text):
    """The _Shape that a text names, "9:16", "1080 x 1920" or "portrait mode". None when it names none, or more
    than one."""
    text = text.lower()
    named = _SIDES.finditer(text)
    first = next(named, None)
    if first:
        width, height = float(first[1]), float(first[3])
        ratio = width / height if height else math.inf
        if next(named, None) or not 0.25 <= ratio <= 4:
            return None
        return _Shape(ratio, width * height if first[2] in "x×*" and min(width, height) >= 64 else None)
    words = re.findall("[a-z]+", text)
    ratios = {_SHAPE_WORDS[word] for word in words if word in _SHAPE_WORDS}
    return _Shape(ratios.pop(), word=True) if len(ratios) == 1 and len(words) < 4 else None


# ---- the choice that it means ------------------------------------------------------

def _choice_shape(value):
    """The _Shape of a choice: "9:16", "1024x1536", "portrait_16_9", "720p_9:16" (tier 720p). 1k and 2k are sizes, not
    shapes."""
    found = re.fullmatch("([0-9]+p|)_?(.*)", js_trim("" if value is None else js_string(value)).lower())
    tier, rest = found.groups() if found else ("", "")
    if not rest or re.fullmatch("[0-9.]+k", rest):
        return None
    ratio = re.fullmatch("([0-9.]+):([0-9.]+)", rest)
    if ratio:
        width, height = js_number(ratio[1]), js_number(ratio[2])
        shape = (width / height if height else math.inf, None)
    else:
        shape = shape_of(rest)
    if not shape or not 0 < shape[0] < math.inf:
        return None
    sides = sides_of(rest)
    return _Shape(*shape, tier=tier, exact=sides is not None and not sides[2])


def _lists_shapes(options):
    shapes = filter(None, (_choice_shape(value) for value, _label in options or ()))
    return len({round_half_up(shape.ratio * 100) for shape in shapes}) > 1


def _shaped_choice(options, want, saved):
    """The choice nearest to a shape, always on its own side: a portrait never becomes a landscape or a square. Of
    those with that shape, the largest that is no bigger than the size asked for, else than the saved one. A word such
    as "landscape" never makes the picture bigger than the saved one while a smaller landscape is listed: bigger often
    costs more. That goes by listed pixels only, because how big "portrait_4_3" is differs from model to model."""
    def side(ratio):
        return 0 if abs(ratio - 1) < 0.02 else 1 if ratio > 1 else -1

    def off(shape):
        return abs(math.log(shape.ratio / want.ratio))
    was = _choice_shape(saved) or _Shape(None)
    pixels = want.pixels or was.pixels
    fit = [(value, shape) for value, _label in options if (shape := _choice_shape(value))
           and side(shape.ratio) == side(want.ratio)]
    if any(shape.tier == was.tier for _value, shape in fit):
        fit = [(value, shape) for value, shape in fit if shape.tier == was.tier]    # the same resolution, so the price stays
    if want.word and fit and all(shape.exact for _value, shape in fit):
        most = max(was.pixels or 1024 * 1024, min(shape.pixels for _value, shape in fit)) * 1.05
        fit = [(value, shape) for value, shape in fit if shape.pixels <= most]
    if not fit:
        return None
    best = min(off(shape) for _value, shape in fit)

    def grown(shape):
        if not pixels or not shape.pixels:
            return 0
        return pixels / shape.pixels if shape.pixels <= pixels * 1.05 else 100 * shape.pixels / pixels
    near = [(value, shape) for value, shape in fit if off(shape) <= best + 0.03]
    return min(near, key=lambda found: (grown(found[1]), off(found[1])))[0]


def _size_step(options, pixels):
    """The step nearest to a number of pixels, a tie to the smaller: "1k", "1.5K", "4mp", or "1080p", which is a wide
    frame."""
    wide = 9 / 16 if any(re.fullmatch("[0-9]+p", value, re.I) for value, _label in options) else 1
    steps = []
    for value, _label in options:
        found = re.fullmatch(r"([0-9.]+)(k|p|mp)", value, _I)
        x = js_number(found[1]) if found else 0
        if x > 0:
            own = {"p": x * x * 16 / 9, "k": (x * 1024) ** 2 * wide, "mp": x * 2 ** 20}[found[2].lower()]
            steps.append((abs(math.log(pixels / own)), x, value))
    return min(steps, key=lambda step: step[:2])[2] if steps else None


def _flat(text):
    return re.sub(r"[%s_]+|-(?![0-9])" % re.escape(_JS_SPACE), "", re.sub("[×*]", "x", text.lower()))


def _named_choice(text, options):
    """The choice that a text names word for word, in any case, or None."""
    flat = _flat(text)
    tests = (lambda value, label: value == text, lambda value, label: _flat(value) == flat,
             lambda value, label: _flat(label) == flat)
    return next((option[0] for test in tests for option in options if test(*option)), None)


def _number_of_choice(value):
    found = re.fullmatch(r"(-?[0-9]+(?:\.[0-9]+)?)[%s]*(?:s|sec|x|fps)?" % re.escape(_JS_SPACE), value, _I)
    return found and float(found[1])


def _choice_for(text, setting):
    """The choice that a text means, or None. A number between two of them goes to the nearest, a tie to the lower."""
    options = setting.options
    named = _named_choice(text, options)
    if named is not None:
        return named
    numbers = [(number, value) for value, _label in options if (number := _number_of_choice(value)) is not None]
    others = [value for value, _label in options if _number_of_choice(value) is None]
    if numbers and all(re.fullmatch("auto|source|original|default", value, _I) for value in others):
        x = number_in(text, setting.time)
        return None if x is None else min(numbers, key=lambda found: (abs(found[0] - x), found[0]))[1]
    want = _shape_in(text)
    shaped = _shaped_choice(options, want, setting.saved) if want and _lists_shapes(options) else None
    if shaped is not None:
        return shaped
    words = set(re.split("[^a-z0-9.:]+", text.lower()))      # "720", "in 720p"
    said = [value for value, _label in options
            if re.search("[0-9]", value) and not words.isdisjoint((value.lower(), re.sub(r"p\Z", "", value.lower())))]
    if len(said) == 1:
        return said[0]
    return _size_step(options, want.pixels) if want and want.pixels else None


# ---- the settings of a step ---------------------------------------------------------

# Options that have a port of their own, or that follow from what is wired in. In the table of image_options.py, such a name
# is something else.
_NO_OPTION_WIRE = re.compile(
    r"(?:task|duration|seconds|aspect_ratio|resolution|resolution_ratio|size|orientation|fps|frames_per_second"
    r"|num_frames)\Z|lora(?:_|\Z)")


def _option_setting(kit, key, port=None, saved=None):
    """What a wire can put into an option of the model, as a Setting: its choices, a number, or on and off. None for a
    set, a free text and those above."""
    param = kit.entry.params.get(key)
    if (not isinstance(param, dict) or js_truthy(param.get("hidden"))
            or (_NO_OPTION_WIRE.match(key) and not param.get("more"))
            or key in (kit.entry.pricing.get("multiplier_parameter"), kit.job_key)):
        return None
    setting, kind = Setting(port, _option_label(kit, key), saved=saved), param.get("type")
    if kind in ("number", "integer"):
        return setting._replace(low=param.get("min"), high=param.get("max"), whole=kind == "integer")
    if kind in ("switch", "boolean"):
        return setting._replace(onoff=True)
    options = choices_of(param) if kind in ("select", "string", "text") else None
    return setting._replace(options=options, numeric=bool(param.get("numeric"))) if options else None


def option_choices(port, kit):
    """The texts that a wire can choose from at an option of the model. A number has none, and nothing about the inputs
    depends on one."""
    setting = _option_setting(kit, option_key(port)) or Setting(port, "")
    return ["yes", "no"] if setting.onoff else [value for value, _label in setting.options or () if value]


def _option_label(kit, key):
    label = as_dict(kit.entry.params.get(key)).get("label")
    return js_string(label) if js_truthy(label) else key


def check_option_wire(port, kit):
    """Refuse a wire into an option of the model that no wire can fill, or that no model has. One that only other
    models have is left out of the run, so that changing the model does not break the wire."""
    key = option_key(port)
    if key and not (_option_setting(kit, key) if key in kit.entry.params else kit.elsewhere(key)):
        raise _refusal("A wire can’t set “%s” on this model. Remove that wire from the workflow." % _option_label(kit, key))


def check_switch_wire(ntype, port, kit, fields):
    """Refuse a wire from the yes or no of a step into a switch, before anything is paid. It brings the text that was
    judged, and on the other answer the step does not run at all."""
    key = option_key(port)
    setting = _option_setting(kit, key) if key else next(
        (own for own in kit.settings(fields) if own.port == port), None)
    if setting and setting.onoff and (not key or suits_step(kit.entry.params[key], ntype)):
        raise _refusal("A yes or no only decides whether a step runs, so it can’t turn “%s” on or off. Connect it to "
                       "“run only if” instead." % setting.label)


def short_text(text):
    """The start of a long text for a message, never with half an emoji at its end."""
    units = text.encode("utf-16-le", "surrogatepass")
    return text if len(units) <= 120 else units[:120].decode("utf-16-le", "ignore") + "…"


def _misfit(setting, text):
    """What stops the step when the text of a wire fits nothing."""
    def says(what):
        return _refusal("%s got “%s” from its wire. Use %s." % (
            setting.label[:1].upper() + setting.label[1:], short_text(text), what))
    if setting.onoff:
        return says("yes or no")
    values = [value for value, _label in setting.options or () if value]
    numbers = list(map(js_number, values))
    is_row = len(values) > 8 and all(map(math.isfinite, numbers)) and len(
        {b - a for a, b in zip(numbers, numbers[1:])}) == 1
    if values and not is_row:
        return says("one of these: %s%s" % (", ".join(values[:24]), " …" if len(values) > 24 else ""))
    low, high = (numbers[0], numbers[-1]) if is_row else (number_of(setting.low), number_of(setting.high))
    known = low is not None and high is not None
    return says("one number from %s to %s" % (js_string(low), js_string(high)) if known else "one number")


def _within_limits(x, setting):
    """A number within the limits of a setting."""
    low, high = number_of(setting.low), number_of(setting.high)
    if setting.whole and math.isfinite(x):
        x = round_half_up(x)
    x = min(math.inf if high is None else high, max(-math.inf if low is None else low, x))
    return tidy_number(x) if math.isfinite(x) else x


MARKS = "\"'*_`"


def without(marks, text):
    """A text without the characters of ``marks`` around it, and without .,;! at its end."""
    return text.lstrip(marks).rstrip(marks + ".,;!")


_FROM_SOURCE = re.compile("(?:auto|match|(?:match|same|same as|as)?[ _]?(?:the )?(?:source|input|input image|picture))", _I)
_SHAPE_PORTS = ("size", "aspect")


def fill_wired_settings(ntype, saved, texts, kit):
    """The fields of a step with the texts of its setting wires put in: ``texts`` is {port: text}, ``saved`` the
    fields without these wires, fitted to the model that runs. Raises ``invalid-setting`` for the first text that fits
    nothing. A blank text clears the setting, but leaves a switch as it is. One for a setting that the model does not
    have is left out. ``kit`` is what the model takes (setting_kit.py), None when nobody knows."""
    if not texts:
        return saved
    if not kit:
        raise unread()
    fields, opts = dict(saved), dict(as_dict(saved.get("modelOpts")))
    if ntype in OPTION_STEPS:
        fields["modelOpts"] = opts      # filled in place, so that kit.settings sees each one

    def show_when(key):
        return as_dict(kit.entry.params.get(key)).get("showWhen")

    def rank(port):
        """The shape and size first, because other settings depend on them. Options that need another choice come
        last."""
        if port in (*_SHAPE_PORTS, "resolution"):
            return 0
        key = option_key(port)
        return 1 if not key else 3 if js_truthy(show_when(key)) else 2
    for port in sorted(texts, key=rank):
        check_option_wire(port, kit)
        key, raw = option_key(port), js_trim(re.sub("[%s]+" % re.escape(_JS_SPACE), " ", texts[port]))
        text = js_trim(without(MARKS, raw))
        settings = kit.settings(fields)
        if key:
            setting = _option_setting(kit, key, port, opts.get(key))
            if setting and (len(setting.options or ()) == 1 or not suits_step(kit.entry.params[key], ntype)
                            or not kit.applies(show_when(key), fields)):
                setting = None
        else:
            setting = next((found for found in settings if found.port == port), None)
        from_source, step = _FROM_SOURCE.fullmatch(text), None
        # The shape goes by another name on some models: a wire names one, or the model was changed after the wire was
        # drawn. A size that lists steps such as 1k and 2k keeps the step that a text names, or the one nearest to its
        # pixels.
        if port in _SHAPE_PORTS and not (setting and _lists_shapes(setting.options)) and (
                not setting or ((from_source or _shape_in(text)) and _named_choice(text, setting.options) is None)):
            other = next((found for found in settings if found.port in (*_SHAPE_PORTS, "resolution")
                          and _lists_shapes(found.options) and found.port not in texts), None)
            if other and (not setting or not from_source or other.match is not None):
                step = _choice_for(text, setting) if setting else None
                setting = other
        if not setting or setting.locked:
            continue
        if holds_file(raw):     # a file is no text, but its base64 can hold a number or a shape by chance
            raise _misfit(setting, raw)
        if setting.match is not None and from_source:
            fields["matchSource"] = True
            if setting.match:
                fields[setting.port] = setting.match
            continue
        value = ""
        if setting.onoff:
            if not text:
                continue
            value = yes_no(text)
        elif text and setting.options:
            value = raw if any(raw == option for option, _label in setting.options) else _choice_for(text, setting)
            if value is None and (setting.free or (setting.own and setting.own(text))):
                value = text
        elif text:
            value = number_in(text, setting.time, setting.percent)
            if value is not None:
                value = _within_limits(value, setting)
        if value is None:
            raise _misfit(setting, raw)
        if setting.match is not None and text:
            fields["matchSource"] = False
        if not key:
            fields[setting.port] = value if setting.onoff else js_string(value)
        elif value == "":
            opts.pop(key, None)
        else:
            opts[key] = number_of(value) if setting.numeric else value
        if setting.port == "language":
            fields["languagePicked"] = value        # a wired language is a choice (audio_settings)
        if step is not None:
            fields[port] = step
    # An option that does not apply beside the others that are now set stays out, as when they are picked by hand.
    idle = kit.entry and opts
    while idle:
        idle = [key for key in opts if not kit.applies(show_when(key), fields)]
        for key in idle:
            del opts[key]
    return fields
