"""What page_assets/page.html makes in Chromium. With the website's own drawing modules: the words of a Lettering
step cut from cloth, a QR code grown from two materials, and the picture of a Texture maker recipe. By itself: an
SVG as pixels.
"""
import contextlib
import re
import time
from pathlib import Path

from .chromium import LIMIT_S, open_page
from .errors import NanoodleError
from .fields import json_text
from .local_media import work_folder
from .media import make_data_url, media_bytes, sniff_mime
from .qr_code import SIDE_FIELDS
from .unset import js_string, js_trim

ASSETS = Path(__file__).with_name("page_assets")
_MAX_PICTURE_BYTES = 64 * 1024 * 1024

NO_WORDS = "Type some words first."
TOO_MANY_LETTERS = "That’s too many letters. Use up to 120 on at most 6 lines."
_CODES = {NO_WORDS: "missing-input", TOO_MANY_LETTERS: "invalid-input"}
_LINE_END = re.compile("[\n\u2028\u2029]")
# Control characters and what JavaScript's \s matches, without line ends.
_SPACES = re.compile("[\x00-\x20\x7f-\xa0\u1680\u2000-\u200a\u202f\u205f\u3000\ufeff]+")
# The drawing counts composed letters. Leaving out everything that can join the character before it keeps
# this count from going higher. The list is in SPEC-engine.md.
_JOINING = re.compile(
    "[\u0300-\u036f\u0653-\u0655\u093c\u09be\u09d7\u0b3e\u0b56\u0b57\u0bbe\u0bd7\u0c56\u0cc2\u0cd5\u0cd6\u0d3e\u0d57"
    "\u0dca\u0dcf\u0ddf\u102e\u1160-\u11ff\u1b35\u3099\u309a\U000110ba\U00011127\U0001133e\U00011357\U000113b8"
    "\U000113bb\U000113c2\U000113c9\U000114b0\U000114ba\U000114bd\U000115af\U00011930\U0001611e-\U00016120"
    "\U00016129\U00016d67]")


def check_words(text):
    """Raise when these words can't be drawn, as far as that is known without a browser."""
    lines = [_SPACES.sub(" ", line).strip(" ") for line in _LINE_END.split(text or "")]
    lines = [line for line in lines if line]
    if not lines:
        raise NanoodleError(NO_WORDS, code="missing-input")
    if len(lines) > 6 or len(_JOINING.sub("", "".join(lines))) > 120:
        raise NanoodleError(TOO_MANY_LETTERS, code="invalid-input")


@contextlib.contextmanager
def drawing_page(step, files, temp, **limits):
    """The page as a function: run(job, given) is what that job makes."""
    def run(job, given):
        answer = page.ask("([job, given]) => { window.__nanoodle.run(job, given).then(answered); }", [job, given])
        if answer.get("error"):
            raise NanoodleError(answer["error"], code=answer.get("code") or _CODES.get(answer["error"], "media-failed"))
        return answer["value"]

    with open_page(step, ASSETS, "page.html", files, temp, **limits) as page:
        yield run


def _draw(step, job, given, files, temp, **limits):
    """The page's picture as a data URL."""
    with drawing_page(step, files, temp, **limits) as run:
        return run(job, given)


def two_minutes(step, cancel_check=None):
    """(check, deadline) for a drawing that is not a step of its own."""
    deadline = time.monotonic() + LIMIT_S

    def check():
        if cancel_check:
            cancel_check()
        if time.monotonic() >= deadline:
            raise NanoodleError("%s exceeded the two-minute limit" % step, code="timeout")
    return check, deadline


def option(fields, name):
    """A choice as the drawing modules spell it."""
    return js_trim(js_string(fields.get(name))).lower()


def read_picture(name, url, fetcher):
    """(bytes, type) of what is wired to the port ``name``."""
    data = media_bytes(url, fetcher)
    if len(data) > _MAX_PICTURE_BYTES:
        raise NanoodleError("the %s picture is too large (over 64 MiB)" % name, code="media-failed")
    return data, sniff_mime(data)


def draw_lettering(fields, pictures, *, fetcher, **limits):
    """The words in ``fields``, cut from the picture ``material`` and sewn on ``background`` when they are given. A PNG
    when backing is transparent and there is no background, else a JPEG."""
    given = {"text": fields["text"], "color": fields.get("color"), "backgroundColor": fields.get("backgroundColor"),
             "x": fields.get("x"), "y": fields.get("y"),
             **{name: option(fields, name) for name in ("font", "finish", "backing", "shape")}}
    with work_folder() as temp:
        files = {}
        for name, url in pictures.items():
            if not url:
                continue
            data, mime = read_picture(name, url, fetcher)
            # Chromium looks at the bytes of every picture but an SVG, which it knows by its name.
            files[name] = Path(temp) / (name + ".svg" if mime == "image/svg+xml" else name)
            files[name].write_bytes(data)
        return _draw("Lettering", "lettering", given, files, temp, **limits)


def draw_qr(fields, pictures, *, fetcher, **limits):
    """{"picture", "note"}: a JPEG of the QR code for ``fields``, and a remark on its colors when there is one.
    ``pictures``: ``material`` is what the code is made of, ``background`` what is behind it, and it lies on
    ``picture``. Each can be None."""
    given = {"text": fields["text"], "look": option(fields, "look"), "place": option(fields, "place"),
             "seed": fields.get("seed", 1), **{field: fields.get(field) for field in SIDE_FIELDS}}
    for name, url in pictures.items():
        if url:
            data, mime = read_picture("QR code" if name == "picture" else name, url, fetcher)
            # Chromium looks at the bytes of every picture but an SVG.
            given[name] = make_data_url(data, mime if mime.startswith("image/") else "image/png")
    with work_folder() as temp:
        return _draw("QR code", "qr", given, {}, temp, **limits)


def draw_texture(engine, recipe):
    """The picture of a valid recipe. Equal recipes in a run are drawn once."""
    def drawn():
        with work_folder() as temp, engine.drawing_turn("Texture recipe") as opts:
            return _draw("Texture recipe", "texture", recipe, {}, temp,
                         cancel_check=opts["cancel_check"], deadline=opts["deadline"])
    return engine.shared(engine.drawings, json_text(recipe), drawn)


def draw_svg(data, mime, plan, *, cancel_check=None, deadline=None):
    """An SVG as a data URL of type ``mime``. With None it is a PNG when some of the picture is see-through,
    else a JPEG.

    ``plan(width, height)`` gets the size a browser gives the SVG, and answers with a resize_plan: the
    size of the picture, and where on it the SVG goes.
    """
    check, limit = two_minutes("SVG drawing", cancel_check)
    svg = make_data_url(data, "image/svg+xml")
    with work_folder() as temp, drawing_page(
            "SVG drawing", {}, temp, cancel_check=check,
            deadline=limit if deadline is None else min(limit, deadline)) as run:
        p = plan(*run("svgSize", {"svg": svg}))
        return run("svgPicture", {"svg": svg, "type": mime, "canvas": [p["cw"], p["ch"]],
                                  "place": [p["dx"], p["dy"], p["dw"], p["dh"]]})
