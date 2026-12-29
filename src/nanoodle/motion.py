"""Particle backdrop, Animate 2D, Particle morph and Ink transition. Check settings without opening a browser.
The packaged editor modules (page_assets/motion/) draw the frames, as they do on the website.
"""
import math
import re
from functools import partial

from .errors import NanoodleError
from .fields import json_text, number_of
from .graph import IMAGE_TRANSITIONS, NODE_TYPES
from .local_media import _data_url_from_file, h264_args, work_folder
from .motion_plan import INVALID_TARGET, PLAN_CONTROLS, SCENES, read_json, read_plan
from .page_film import PageFilm, pictures_for
from .prompt_caps import utf16_len
from .unset import js_keys, js_number, js_string, js_trim, js_truthy

# Each scene also accepts the name on its card.
_LABELS = ("fireflies", "silk current", "star trails", "aurora lake", "cherry blossoms", "spiral galaxy", "neon rain")
_DURATION = "Set the animation length from 1 to 30 seconds."
_SEED = "Set the pattern seed to a whole number from 0 to 9999."
# These are also the lines, in order, of motion.json that a director can edit.
_TRANSITIONS = {
    "particlemorph": {"scatter": 83, "duration": 8, "playback": "loop", "hold": 10, "seed": 1},
    "inktransition": {"detail": 74, "direction": "right", "duration": 8, "playback": "loop", "hold": 6, "seed": 42},
}


def _particles(fields, standalone, planned, effect):
    """An explicit None in the menu turns off even the particles in the plan."""
    if effect is None or isinstance(effect, str):
        effect = js_trim(effect or "").lower() or ("fireflies" if standalone else "plan")
    if effect == "plan" and not standalone:
        effect = planned
    if effect == "none" and not standalone:
        return
    if effect not in SCENES and effect not in _LABELS:
        raise NanoodleError("Choose fireflies, current, stars, aurora, petals, galaxy or rain for the particles.",
                            code="invalid-setting")
    if fields.get("density") not in (None, "", "light", "medium", "dense"):
        raise NanoodleError("Choose light, medium or dense for the particles.", code="invalid-setting")
    for key, low, high, message in (
            ("seed", 0, 9999, _SEED),
            ("cycles", 1, 4, "Choose 1 to 4 whole particle loops.")):
        value = fields.get(key)
        if value not in (None, ""):
            n = number_of(value)
            if not isinstance(n, int) or not low <= n <= high:
                raise NanoodleError(message, code="invalid-setting")


def _movie(fields):
    """The card reads duration with Number(), but aspect and backdrop as exact menu ids."""
    aspect, duration = fields.get("aspect"), fields.get("duration")
    backdrop, color = fields.get("backdrop"), fields.get("color")
    if js_truthy(aspect) and aspect not in ("16:9", "9:16", "1:1"):
        raise NanoodleError("Choose a landscape, portrait or square frame.", code="invalid-setting")
    if duration not in (None, "") and not 1 <= js_number(duration) <= 30:
        raise NanoodleError(_DURATION, code="invalid-setting")
    if js_truthy(backdrop) and backdrop not in ("auto", "sea", "solid"):
        raise NanoodleError("Choose Auto, Sea or Solid for the background.", code="invalid-setting")
    if js_truthy(color) and not re.fullmatch("#[a-fA-F0-9]{6}", js_string(color)):
        raise NanoodleError("Choose a six-digit background color.", code="invalid-setting")


def _whole(value, low, high):
    return type(value) in (int, float) and low <= value <= high and int(value) == value


def read_transition_plan(ntype, value=None, fields=None, *, code="invalid-setting"):
    """Fill a partial plan from the step's controls, then the editor defaults. Only controls accept numeric text."""
    if not isinstance(ntype, str) or ntype not in _TRANSITIONS:
        raise NanoodleError(INVALID_TARGET, code=code)
    defaults = _TRANSITIONS[ntype]
    if value is None:
        value = {}
    elif isinstance(value, str):
        text = js_trim(value)
        value = read_json(text, "The motion plan", code=code) if text else {}
    if not isinstance(value, dict) or value.keys() - defaults.keys():
        message = ("Use scatter, duration, playback, hold or seed for Particle morph." if ntype == "particlemorph"
                   else "Use detail, direction, duration, playback, hold or seed for Ink transition.")
        raise NanoodleError(message, code=code)

    plan = defaults.copy()
    for name, default in defaults.items():
        if name in value:
            plan[name] = value[name]
        elif fields and (v := fields.get(name)) not in (None, ""):
            plan[name] = js_number(v) if isinstance(default, int) and isinstance(v, str) and js_trim(v) else v

    def in_range(key, low, high):
        return type(plan[key]) in (int, float) and low <= plan[key] <= high

    if not in_range("duration", 1, 30):
        raise NanoodleError(_DURATION, code=code)
    if plan["playback"] not in ("loop", "once"):
        raise NanoodleError("Choose one way or a return loop.", code=code)
    if not in_range("hold", 0, 40):
        raise NanoodleError("Set the hold at each end from 0 to 40 percent.", code=code)
    if not _whole(plan["seed"], 0, 9999):
        raise NanoodleError(_SEED, code=code)
    if ntype == "particlemorph":
        if not in_range("scatter", 0, 150):
            raise NanoodleError("Set scatter from 0 to 150 percent.", code=code)
    else:
        if not in_range("detail", 0, 150):
            raise NanoodleError("Set edge detail from 0 to 150 percent.", code=code)
        if plan["direction"] not in ("right", "left", "up", "down", "center"):
            raise NanoodleError("Choose an ink direction or spread from the center.", code=code)
    return plan


def _all_directors(writers):
    return bool(writers) and all(kind == "motiondirector" for _, _, kind in writers)


def _check_director_controls(ntype, fields, known, has, sources, sure):
    """A director emits JSON object text. Use the normal setting checks on that shape before buying the edit."""
    def check(*controls):
        for name in controls:
            if not known(name) and _all_directors(sources(name)) and sure(name):
                fields[name] = "{}"

    check("aspect")
    if ntype in _TRANSITIONS:
        check("color")
        if known("plan"):
            check(*_TRANSITIONS[ntype])
        if ntype == "inktransition":
            check("fit")
        else:
            check("mode", "backdrop")
            if not known("morphFit") and has("image2") and sure("image2"):
                check("morphFit")
        return

    check("duration")
    if ntype == "animate2d":
        check("backdrop", "color")
        if known("plan"):
            check(*PLAN_CONTROLS)
        # The particle layer can still be switched off by a pending effect or plan.
        effect = fields.get("effect")
        explicit = isinstance(effect, str) and js_trim(effect).lower() not in ("", "plan")
        if not known("effect") or (not explicit and not known("plan")):
            return
    check("density", "cycles", "seed")


def _transition(ntype, fields, *, known, has, complete):
    plan = read_transition_plan(ntype, fields.get("plan"), None if complete else fields)
    _movie({"aspect": fields.get("aspect"), "color": fields.get("color"), "duration": plan["duration"]})
    if ntype == "inktransition":
        fit = fields.get("fit")
        if js_truthy(fit) and fit not in ("cover", "contain"):
            raise NanoodleError("Choose Fill frame or Fit picture.", code="invalid-setting")
        return

    mode = fields.get("mode")
    if not js_truthy(mode):
        mode = "morph"
    if mode not in ("morph", "scatter", "gather"):
        raise NanoodleError("Choose Morph, Scatter or Gather.", code="invalid-setting")
    if has("image2"):
        if mode != "morph":
            raise NanoodleError("Only Morph uses an end image. Choose Morph or disconnect that picture.",
                                code="invalid-setting")
        fit = fields.get("morphFit")
        if js_truthy(fit) and fit not in ("auto", "original"):
            raise NanoodleError("Choose Auto-fit both or Original.", code="invalid-setting")
    elif known("mode") and mode == "morph" and (word := fields.get("word")) is not None:
        if (not isinstance(word, str) or utf16_len(word) > 256 or len(js_trim(word)) > 64
                or re.search(r"[\r\n]", js_trim(word))):
            raise NanoodleError("Use one line of up to 64 characters for the end word.", code="invalid-setting")
    backdrop = fields.get("backdrop")
    if js_truthy(backdrop) and backdrop not in ("night", "solid"):
        raise NanoodleError("Choose Night sky or Solid.", code="invalid-setting")


def _text(value):
    return "" if value is None else js_trim(js_string(value))


def _layout(value, name):
    """Check every row. Whether the sheet is large enough is known only once Chromium opens it."""
    raw = json_text(value) if isinstance(value, dict) else _text(value)
    clip = _text(name)
    if not raw:
        if clip:
            raise NanoodleError("Connect the Draw 2D layout to choose a clip.", code="missing-input")
        return False
    parsed = read_json(raw, "The sprite layout")
    cell, clips = (parsed.get("cell"), parsed.get("clips")) if isinstance(parsed, dict) else (None, None)
    if (not isinstance(cell, list) or len(cell) != 2 or not all(_whole(side, 1, 8192) for side in cell)
            or not isinstance(clips, dict) or not 1 <= len(clips) <= 16):
        raise NanoodleError("Use the layout output from Draw 2D with its sprite sheet.", code="invalid-setting")
    for key in js_keys(clips):
        c = clips[key]
        if (not isinstance(c, dict) or not _whole(c.get("row"), 0, 15) or not _whole(c.get("frames"), 1, 32)
                or type(c.get("seconds")) not in (int, float) or not math.isfinite(c["seconds"]) or c["seconds"] < .05
                or not isinstance(c.get("loop", True), bool)):
            raise NanoodleError("Check the row, frames, seconds and loop values in the sprite layout.",
                                code="invalid-setting")
        if cell[0] * c["frames"] > 8192 or cell[1] * (c["row"] + 1) > 8192:
            raise NanoodleError("The layout doesn’t fit the picture. Connect the sprite sheet and layout "
                                "from the same Draw 2D step.", code="invalid-setting")
    if clip and clip not in clips:
        raise NanoodleError("Clip not found. Use a clip name from the layout or leave it blank for the first row.",
                            code="invalid-setting")
    return True


def check_motion(ntype, fields, *, known, has, sources, sure=lambda port: True):
    """Check just the fields known so far. A plan or effect on its way may still switch on particles."""
    f = {key: value for key, value in fields.items() if known(key)}
    complete = not known("plan") and _all_directors(sources("plan"))
    if ntype == "particlemorph" and "fit" in f:
        f.setdefault("morphFit", f["fit"])

    def check_effect(effect):
        controls = f.copy()
        _check_director_controls(effect, controls, known, has, sources, sure)
        return _transition(effect, controls, known=known, has=has, complete=complete)

    if ntype == "transitionimage":
        if not known("effect"):
            # A dynamic effect can choose either set of controls.
            try:
                return check_effect("particlemorph")
            except NanoodleError:
                return check_effect("inktransition")
        ntype = f.get("effect")
        if ntype is None or ntype == "":
            ntype = "particlemorph"
        if ntype not in IMAGE_TRANSITIONS:
            raise NanoodleError("Choose Particle morph or Ink transition.", code="invalid-setting")
    if ntype in _TRANSITIONS:
        return check_effect(ntype)
    _check_director_controls(ntype, f, known, has, sources, sure)
    standalone = ntype == "particles"
    planned = "fireflies"
    if not standalone and not complete:
        plan = read_plan(f.get("plan"), f, path_pending=not known("path") and "path" not in f)
        if known("plan"):
            planned = plan["effect"]
    _particles(f, standalone, planned, f.get("effect") if known("effect") else "fireflies")
    _movie(f)
    if standalone:
        return

    drawn = [(node, port, NODE_TYPES[kind]["title"]) for node, port, kind in sources("image")
             if kind in ("draw2d", "spellforge")]
    still = next(((node, title) for node, port, title in drawn if port == "image"), None)
    if still is not None and any(node == still[0] for node, _, _ in sources("layout")):
        raise NanoodleError("Connect the sprite sheet output of %s to the cutout or sheet input." % still[1],
                            code="missing-input")
    if not known("layout") or _layout(f.get("layout"), f.get("clip")):
        if not has("image"):
            raise NanoodleError("Connect a sprite sheet with its layout.", code="missing-input")
    elif title := next((name for _, port, name in drawn if port == "sheet"), None):
        raise NanoodleError("Connect the layout output from %s as well as the sprite sheet." % title, code="missing-input")


def draw_motion(engine, node, inp, on_cost):
    """Draw the checked film to a silent MP4. Every frame extends the browser's inactivity deadline."""
    step = NODE_TYPES[node.type]["title"]
    with engine.drawing_limit(step) as alive, work_folder() as folder:
        h264_args(cancel_check=engine.check_cancel)
        files = {}
        ports = ("image", "image2") if node.type == "transitionimage" else ("image", "background")
        pictures = pictures_for(folder, files, inp, ports, engine.local_fetcher())
        film = PageFilm(folder, alive)
        film.draw(step, "motion", {"type": node.type, "fields": node.fields, **pictures}, files,
                  percent=partial(engine.note_percent, node), **engine.program_limits())
        return {"video": engine._media_ref(_data_url_from_file(film.silent, "video/mp4"))}
