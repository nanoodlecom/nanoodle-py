"""Pictures as a request carries them: small enough to send, and masks that fit their source.

Pillow does this work, so a paid request never fails for want of ffmpeg. Only an SVG needs Chromium.
"""

import io
import math
import re

from .errors import NanoodleError
from .fields import json_text, round_half_up
from .media import MEDIA_INLINE_MAX, is_data_url, make_data_url, media_bytes, request_too_large, sniff_mime
from .picture_size import header_size, picture_limit
from .steps import model_of

# Room for the pictures of a request, less some for the rest of it (model id, prompt, options).
INLINE_IMAGE_BUDGET = MEDIA_INLINE_MAX - 128 * 1024
# Long sides to try after the picture's own size. Each step halves the pixels.
FIT_SIDES = (4096, 2896, 2048, 1448, 1024, 724, 512)
MAX_SIDE = 8192     # the largest picture any step works on
_JPEG_QUALITIES = (92, 80)      # to try at each size
_MIN_SHARE = 16 * 1024          # a picture is not worth sending in fewer characters than this
SVG = "image/svg+xml"
# The kinds that models read.
_READ_BY_MODELS = ("image/png", "image/jpeg", "image/webp")
# A picture of another kind is drawn with at most this long a side, a vector drawing also with at least that.
_DRAWN_MOST, _DRAWN_LEAST = 4096, 1024


def inline_length(url):
    """The characters a file takes in a request. A link takes next to none."""
    return len(url) if is_data_url(url) else 0


def text_length(text):
    """The bytes a text takes in a request."""
    return len(json_text(text).encode("utf-8"))


# ---- one picture ------------------------------------------------------------------

def open_shown(data):
    """A picture turned and cut as a browser shows it. Its pixels may not be decoded yet."""
    from PIL import Image, ImageOps
    image = Image.open(io.BytesIO(data))
    if image.format == "AVIF":
        from .sprite_avif import present_avif
        return present_avif(image, data)
    # Browsers ignore the rotation that a camera stored in a WebP.
    return image if image.format == "WEBP" else ImageOps.exif_transpose(image)


class _Redrawn(object):
    """A picture that can be written again at another size: a JPEG, or a PNG when parts of it
    are see-through. A file with an alpha channel that hides nothing is opaque."""

    def __init__(self, url, **limits):
        from .pictures import open_upright
        image = open_upright(media_bytes(url), **limits)
        if image.mode == "RGBA" and image.getextrema()[3][0] < 255:
            self.image, self.qualities = image, (None,)
        else:
            self.image, self.qualities = image.convert("RGB"), _JPEG_QUALITIES
        # A JPEG keeps the profile that its colours are meant in, as a PNG does by itself.
        profile = image.info.get("icc_profile") or b""
        self.profile = profile if profile[16:20] == b"RGB " else None

    def sizes(self):
        """The sizes to try, largest first."""
        from .pictures import resize_plan
        own = min(MAX_SIDE, max(self.image.size))
        for side in (own, *(side for side in FIT_SIDES if side < own)):
            plan = resize_plan(*self.image.size, "fit", side, side)
            yield plan["cw"], plan["ch"]

    def at(self, size):
        from PIL import Image
        return self.image if size == self.image.size else self.image.resize(size, Image.Resampling.LANCZOS)

    def written(self, image, quality):
        out = io.BytesIO()
        if quality is None:
            image.save(out, "PNG")
            return make_data_url(out.getvalue(), "image/png")
        image.save(out, "JPEG", quality=quality, icc_profile=self.profile)
        return make_data_url(out.getvalue(), "image/jpeg")


class _Unreadable(NanoodleError):
    """A picture over the limit that nothing here can open."""


def fit_picture(url, budget=INLINE_IMAGE_BUDGET, check_cancel=lambda: None, deadline=None):
    """(url, its size before, its size after) of a version with at most ``budget`` characters.

    NanoGPT has no upload address: a request over the limit is certain to be refused, while
    image models return pictures that size every day. A picture that fits, or is a link, comes
    back as it is, with None for both sizes. An opaque one becomes a JPEG of its own size, and
    loses pixels only when that is still too large.
    """
    if inline_length(url) <= budget:
        return url, None, None
    check_cancel()
    try:
        picture = _Redrawn(url, cancel_check=check_cancel, deadline=deadline)
    except NanoodleError as error:
        check_cancel()
        # A missing program or a time limit is not the picture's fault.
        code = "body-too-large" if error.code in (None, "media-failed") else error.code
        raise _Unreadable("image is too large to send inline (~4 MB max) and couldn't be made smaller (%s) — "
                          "use a smaller image" % error, code=code) from None
    for size in picture.sizes():
        check_cancel()
        image = picture.at(size)
        for quality in picture.qualities:
            check_cancel()
            fitted = picture.written(image, quality)
            if len(fitted) <= budget:
                return fitted, picture.image.size, size
    raise NanoodleError("image is too large to send inline even after resizing (~4 MB max) — use a smaller image",
                        code="body-too-large")


def smallest_length(url):
    """The length of the smallest version fit_picture can make. A picture that cannot be read
    stays as long as it is."""
    try:
        picture = _Redrawn(url)
    except NanoodleError:
        return len(url)
    *_larger, size = picture.sizes()
    return min(len(url), len(picture.written(picture.at(size), picture.qualities[-1])))


# ---- as a model takes it ------------------------------------------------------------

def _is_vector(data, url):
    """Is this a vector drawing, by its bytes or by the type it says it has?"""
    return sniff_mime(data) == SVG or re.match("data:image/svg", url, re.I) is not None


def _drawn_size(size, vector):
    """The size at which a picture of another kind is drawn."""
    long = max(size)
    scale = min(_DRAWN_MOST, max(_DRAWN_LEAST, long) if vector else long) / long
    return tuple(max(1, round_half_up(side * scale)) for side in size)


def _drawn_svg(data, size_for, limits):
    """(size_for(the size a browser gives an SVG), the SVG drawn at the last of those sizes as a PNG)."""
    from .page_drawing import draw_svg
    from .pictures import resize_plan
    sizes = []

    def plan(width, height):
        sizes.extend(size_for((width, height)))
        return resize_plan(width, height, "exact", *sizes[-1])
    return sizes, draw_svg(data, "image/png", plan, **limits)


def model_image(url, limit=None, **limits):
    """(url, its size before, its size after) of a picture as a model takes it. One given as data that is no
    PNG, JPEG or WebP is drawn to a PNG, and one over the model's ``limit`` (picture_size.size_limit) is made
    smaller. Everything else comes back as it is, with None for both sizes."""
    kind = re.match(r"data:(image/[\w.+-]+)", url, re.I | re.A)
    if not kind:
        return url, None, None
    readable = kind[1].lower().replace("/jpg", "/jpeg") in _READ_BY_MODELS
    if readable and not limit:
        return url, None, None
    data = media_bytes(url)
    known = readable and header_size(data)
    if readable and (not known or limit(known) == known):
        return url, None, None

    def sizes_for(size):
        before = size if readable else _drawn_size(size, _is_vector(data, url))
        return before, limit(before) if limit else before
    try:
        if _is_vector(data, url):
            (before, after), made = _drawn_svg(data, sizes_for, limits)
        else:
            picture = _Redrawn(url, **limits)
            before, after = sizes_for(picture.image.size)
            made = picture.written(picture.at(after), picture.qualities[0] if readable else None)
    except NanoodleError as error:
        limits.get("cancel_check", lambda: None)()
        if readable:    # the model may still take one that is only too large
            return url, None, None
        raise NanoodleError("models read PNG, JPEG and WebP pictures, and this one (%s) could not be turned into a "
                            "PNG (%s) — save it as a PNG first" % (kind[1], error),
                            code="missing-tool" if error.code == "missing-tool" else "media-failed") from None
    return (made, before, after) if before != after else (made, None, None)


def picture_size(url, fetcher=None, **limits):
    """Upright (width, height) of the picture behind a link or in a data: URL, None when it cannot be read."""
    try:
        data = media_bytes(url, fetcher)
        size = header_size(data)
        if size:
            return size
        if sniff_mime(data) == SVG:
            return _drawn_svg(data, lambda size: (size, (1, 1)), limits)[0][0]
        return _shown_size(data, "the picture")
    except NanoodleError:
        limits.get("cancel_check", lambda: None)()
        return None


def model_pictures(engine, node, pictures):
    """The (url, what it is to the step) of ``pictures`` as the step's model takes them."""
    limit, limits = picture_limit(engine.catalog, node), engine._local_opts()
    limits.pop("fetcher")
    taken = []
    for url, what in pictures:
        fitted, before, after = model_image(url, limit, **limits)
        if before:
            engine.sent_changed(node, "image-resized", "%s made smaller for %s, which takes no larger one: %d×%d "
                                "instead of %d×%d" % (what, model_of(node), *after, *before))
        taken.append((fitted, what))
    return taken


# ---- all pictures of a request ----------------------------------------------------

def _equal_share(lengths, room):
    """The most characters each picture may have when they share the room. One that needs less
    than an equal part leaves the rest to the others. Infinite when all fit as they are."""
    waiting = sorted(length for length in lengths if length)
    for i, length in enumerate(waiting):
        share = room // (len(waiting) - i)
        if length > share:
            return share
        room -= length
    return math.inf if room >= 0 else room


def tell_fitted(engine, node, what, before, after):
    """Say that a picture went out smaller than it was. ``before`` is None when it did not."""
    if before is None:
        return
    if before == after:
        engine.note(node, "%s compressed to fit the ~4 MB send limit, still %d×%d" % (what, *after))
    else:
        engine.sent_changed(node, "image-resized", "%s made smaller to fit the ~4 MB send limit: %d×%d instead "
                                                   "of %d×%d" % (what, *after, *before))


def send_pictures(engine, node, given, beside, send, refused=lambda cause: None):
    """Send a request with pictures in it, as the step's model takes them, and return what ``send(urls)`` does.

    They go out like that when everything fits. Otherwise they are made to fit into the room that the rest
    of the request leaves, each into the same share of it. ``given`` is a list of (url, what it is to the
    step). ``beside`` counts the characters of what else is in the request, by its kind in
    request_too_large: that is never made smaller. ``refused(cause)`` may give a better error for files that
    cannot be made to fit. Nothing was sent then.
    """
    pictures = model_pictures(engine, node, given)
    urls = [url for url, _what in pictures]
    lengths, other = [inline_length(url) for url in urls], sum(beside.values())
    share, cause = _equal_share(lengths, INLINE_IMAGE_BUDGET - other), None
    if max(lengths, default=0) <= INLINE_IMAGE_BUDGET and (
            not any(lengths) or sum(lengths) + other <= MEDIA_INLINE_MAX):
        try:
            return send(urls)
        except NanoodleError as error:
            # Only our own check of the size comes before anything is sent. Files that all have
            # room are not what it is about.
            if error.code != "body-too-large" or error.status is not None or share == math.inf:
                raise
            cause = error
    # Pictures can be made smaller, so they are only to blame when they have most of the room.
    together = request_too_large(beside if other > INLINE_IMAGE_BUDGET / 2 else {**beside, "image": math.inf})
    if share < _MIN_SHARE:
        raise refused(cause) or (together if any(lengths) else cause)
    budget = min(share, INLINE_IMAGE_BUDGET)
    try:
        fitted = [fit_picture(url, budget, engine.check_cancel, engine._deadline_now()) for url in urls]
    except NanoodleError as error:
        if error.code != "body-too-large" or budget == INLINE_IMAGE_BUDGET:
            raise
        raise refused(error) or (error if isinstance(error, _Unreadable) else together) from None
    for (_url, what), (_fitted, before, after) in zip(pictures, fitted):
        tell_fitted(engine, node, what, before, after)
    return send([url for url, _before, _after in fitted])


# ---- masks --------------------------------------------------------------------------

def _shown_size(data, what):
    """(width, height) of a picture as a browser shows it. An AVIF alone is decoded for it."""
    from PIL import Image
    try:
        image = Image.open(io.BytesIO(data))
        if image.format == "AVIF":
            width, height = open_shown(data).size
        else:
            width, height = image.size
            if image.format != "WEBP" and image.getexif().get(0x0112, 1) >= 5:
                width, height = height, width
    except Exception:   # noqa: BLE001 - whatever a broken file makes Pillow raise
        raise NanoodleError("couldn't read %s" % what, code="media-failed") from None
    if max(width, height) > MAX_SIDE:
        raise NanoodleError("%s is too large (%dx%d, at most %d pixels a side)" % (what, width, height, MAX_SIDE),
                            code="media-failed")
    return width, height


def mask_to_source(mask_url, source_url, fetcher=None, **limits):
    """The mask drawn on black at the source's size: white is repainted, and whatever
    the mask leaves transparent is kept. A cutout becomes white, whatever its colors. ``fetcher(url)`` downloads
    without the key."""
    from .pictures import draw, mask_on_black, open_upright
    source, mask = media_bytes(source_url, fetcher), media_bytes(mask_url, fetcher)
    if sniff_mime(source) == SVG:
        size = open_upright(source, "the source image", **limits).size
    else:
        size = _shown_size(source, "the source image")
    if sniff_mime(mask) != SVG:
        _shown_size(mask, "the mask")       # one that is too large is refused before it is decoded
    image = open_upright(mask, "the mask", size, **limits)
    out = io.BytesIO()
    mask_on_black(draw(image, size, 0, 0, *size)).save(out, "PNG")
    return make_data_url(out.getvalue(), "image/png")
