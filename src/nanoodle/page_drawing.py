"""What the website's own drawing modules make for a step: the words of a Lettering step cut from
cloth, and the picture of a Texture maker recipe. page_assets/page.html runs them in Chromium.
"""
import base64
import re
from concurrent.futures import Future, wait
from pathlib import Path

from .chromium import open_page
from .errors import NanoodleError
from .fields import json_text
from .local_media import work_folder
from .media import b64_image_mime, media_bytes
from .unset import js_string, js_trim

_ASSETS = Path(__file__).with_name("page_assets")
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


def _draw(step, job, given, files, temp, **limits):
    """The page's picture as a data URL."""
    with open_page(step, _ASSETS, "page.html", files, temp, **limits) as page:
        page.evaluate("""([job, given]) => {
            window.__nanoodle.run(job, given).then(answer => { window.answer = answer; });
        }""", [job, given])
        answer = page.wait_for("window.answer ?? null")
    if answer.get("error"):
        raise NanoodleError(answer["error"], code=_CODES.get(answer["error"], "media-failed"))
    return answer["value"]


def draw_lettering(fields, pictures, *, fetcher, **limits):
    """The words in ``fields``, cut from the picture ``material`` and sewn on ``background`` when they are given."""
    option = lambda name: js_trim(js_string(fields.get(name))).lower()  # noqa: E731
    given = {"text": fields["text"], "font": option("font"), "finish": option("finish"),
             "color": fields.get("color"), "backgroundColor": fields.get("backgroundColor")}
    with work_folder() as temp:
        files = {}
        for name, url in pictures.items():
            if not url:
                continue
            data = media_bytes(url, fetcher)
            if len(data) > _MAX_PICTURE_BYTES:
                raise NanoodleError("the %s picture is too large (over 64 MiB)" % name, code="media-failed")
            # Chromium looks at the bytes of every picture but an SVG, which it knows by its name.
            vector = b64_image_mime(base64.b64encode(data[:6144]).decode()) == "image/svg+xml"
            files[name] = Path(temp) / (name + ".svg" if vector else name)
            files[name].write_bytes(data)
        return _draw("Lettering", "lettering", given, files, temp, **limits)


def draw_texture(engine, recipe):
    """The picture of a valid recipe. Equal recipes in a run are drawn once.

    The drawing belongs to the step that asked first. When that one is stopped, a step that still waits draws it.
    """
    key, mine = json_text(recipe), Future()
    while (drawing := engine.drawings.setdefault(key, mine)) is not mine:
        while not drawing.done():
            engine.check_cancel()
            wait([drawing], timeout=0.1)
        error = drawing.exception()
        if error is None:
            return drawing.result()
        if engine.drawings.get(key) is drawing:
            raise NanoodleError(str(error), code=getattr(error, "code", None))
    try:
        with work_folder() as temp, engine.chromium_opts("Texture recipe") as opts:
            mine.set_result(_draw("Texture recipe", "texture", recipe, {}, temp,
                                  cancel_check=opts["cancel_check"], deadline=opts["deadline"]))
    except BaseException as error:
        if engine.cancelled():
            del engine.drawings[key]
        mine.set_exception(error)
        raise
    return mine.result()
