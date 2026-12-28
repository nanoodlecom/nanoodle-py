"""Particle backdrop and Animate 2D. Check the settings before a run without opening a browser.
The packaged editor modules (page_assets/motion/) draw the frames, as they do on the website.
"""
import math
import re
from functools import partial

from .errors import NanoodleError
from .fields import is_blank, json_text, number_of
from .graph import NODE_TYPES
from .local_media import _data_url_from_file, h264_args, work_folder
from .motion_plan import SCENES, read_json, read_plan
from .page_film import PageFilm, pictures_for
from .unset import js_keys, js_number, js_string, js_trim, js_truthy

# Each scene also accepts the name on its card.
_LABELS = ("fireflies", "silk current", "star trails", "aurora lake", "cherry blossoms", "spiral galaxy", "neon rain")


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
            ("seed", 0, 9999, "Set the pattern seed to a whole number from 0 to 9999."),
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
        raise NanoodleError("Set the animation length from 1 to 30 seconds.", code="invalid-setting")
    if js_truthy(backdrop) and backdrop not in ("auto", "sea", "solid"):
        raise NanoodleError("Choose Auto, Sea or Solid for the background.", code="invalid-setting")
    if js_truthy(color) and not re.fullmatch("#[a-fA-F0-9]{6}", js_string(color)):
        raise NanoodleError("Choose a six-digit background color.", code="invalid-setting")


def _whole(value, low, high):
    return type(value) in (int, float) and low <= value <= high and int(value) == value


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


def check_motion(ntype, fields, *, known, has, sources):
    """Check just the fields known so far. A plan or effect on its way may still switch on particles."""
    f = {key: value for key, value in fields.items() if known(key)}
    standalone = ntype == "particles"
    planned = "fireflies"
    if not standalone and known("plan"):
        plan = f.get("plan")
        planned = read_plan(f.get("path") if is_blank(plan) else plan)["effect"]
    _particles(f, standalone, planned, f.get("effect") if known("effect") else "fireflies")
    _movie(f)
    if standalone:
        return

    drawn = [(node, port) for node, port, kind in sources("image") if kind == "draw2d"]
    still = next((node for node, port in drawn if port == "image"), None)
    if still is not None and any(node == still for node, _, _ in sources("layout")):
        raise NanoodleError("Connect the sprite sheet output of Draw 2D to the cutout or sheet input.",
                            code="missing-input")
    if not known("layout") or _layout(f.get("layout"), f.get("clip")):
        if not has("image"):
            raise NanoodleError("Connect a sprite sheet with its layout.", code="missing-input")
    elif any(port == "sheet" for _, port in drawn):
        raise NanoodleError("Connect the layout output from Draw 2D as well as the sprite sheet.", code="missing-input")


def draw_motion(engine, node, inp, on_cost):
    """Draw the checked film to a silent MP4. Every frame extends the browser's inactivity deadline."""
    step = NODE_TYPES[node.type]["title"]
    with engine.drawing_limit(step) as alive, work_folder() as folder:
        h264_args(cancel_check=engine.check_cancel)
        files = {}
        pictures = pictures_for(folder, files, inp, ("image", "background"), engine.local_fetcher())
        film = PageFilm(folder, alive)
        film.draw(step, "motion", {"type": node.type, "fields": node.fields, **pictures}, files,
                  percent=partial(engine.note_percent, node), **engine.program_limits())
        return {"video": engine._media_ref(_data_url_from_file(film.silent, "video/mp4"))}
