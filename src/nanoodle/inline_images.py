"""Pictures as a request carries them: small enough to send, and masks that fit their source.

Pillow does this work, so a paid request never fails for want of ffmpeg.
"""

import io
import math

from .errors import NanoodleError
from .fields import json_text
from .media import MEDIA_INLINE_MAX, is_data_url, make_data_url, parse_data_url
from .transport import origin_of

# Room for the pictures of a request, less some for the rest of it (model id, prompt, options).
INLINE_IMAGE_BUDGET = MEDIA_INLINE_MAX - 128 * 1024
# Long sides to try after the picture's own size. Each step halves the pixels.
FIT_SIDES = (4096, 2896, 2048, 1448, 1024, 724, 512)
MAX_SIDE = 8192     # the largest picture any step works on
_JPEG_QUALITIES = (92, 80)      # to try at each size
_MIN_SHARE = 16 * 1024          # a picture is not worth sending in fewer characters than this


def inline_length(url):
    """The characters a file takes in a request. A link takes next to none."""
    return len(url) if is_data_url(url) else 0


def text_length(text):
    """The bytes a text takes in a request."""
    return len(json_text(text).encode("utf-8"))


# ---- one picture ------------------------------------------------------------------

def _open(data):
    """A lazily read picture: its size is known, its pixels are not decoded yet."""
    from PIL import Image
    return Image.open(io.BytesIO(data))


class _Redrawn(object):
    """A picture that can be written again at another size: a JPEG, or a PNG when parts of it
    are see-through. A file with an alpha channel that hides nothing is opaque."""

    def __init__(self, url):
        from .pictures import _open_upright
        image = _open_upright(parse_data_url(url)[1])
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


def fit_picture(url, budget=INLINE_IMAGE_BUDGET, check_cancel=lambda: None):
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
        picture = _Redrawn(url)
    except NanoodleError as error:
        raise _Unreadable("image is too large to send inline (~4 MB max) and couldn't be made smaller (%s) — "
                          "use a smaller image" % error, code="body-too-large") from None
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


def send_pictures(engine, node, pictures, other, send, refused=lambda cause: None):
    """Send a request with pictures in it, and return what ``send(urls)`` does.

    They go out as they are when everything fits. Otherwise the originals are made to fit into
    the room that the rest of the request leaves, each into the same share of it. ``pictures``
    is a list of (url, what it is to the step). ``other`` counts the characters of the sound,
    clips and long texts beside them, which are never made smaller. ``refused(cause)`` may give
    a better error for files that cannot be made to fit. Nothing was sent then.
    """
    urls = [url for url, _what in pictures]
    lengths = [inline_length(url) for url in urls]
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
    together = NanoodleError("the files of this step are too large to send in one request (~4 MB limit) — "
                             "use fewer, smaller or shorter ones, or hosted links", code="body-too-large")
    if share < _MIN_SHARE:
        raise refused(cause) or (together if any(lengths) else cause)
    budget = min(share, INLINE_IMAGE_BUDGET)
    try:
        fitted = [fit_picture(url, budget, engine.check_cancel) for url in urls]
    except NanoodleError as error:
        if error.code != "body-too-large" or budget == INLINE_IMAGE_BUDGET:
            raise
        raise refused(error) or (error if isinstance(error, _Unreadable) else together) from None
    for (_url, what), (_fitted, before, after) in zip(pictures, fitted):
        if before is None:
            continue
        if before == after:
            engine.note(node, "%s compressed to fit the ~4 MB send limit, still %d×%d" % (what, *after))
        else:
            engine.sent_changed(node, "image-resized", "%s made smaller to fit the ~4 MB send limit: %d×%d instead "
                                                       "of %d×%d" % (what, *after, *before))
    return send([url for url, _before, _after in fitted])


# ---- masks --------------------------------------------------------------------------

def _picture(url, read, what):
    """(picture, its size as it is shown) — a rotated photo's sides are swapped."""
    if not is_data_url(url) and origin_of(url) is None:
        raise NanoodleError("%s must be a data: or http(s) URL" % what, code="invalid-input")
    data = parse_data_url(url)[1] if is_data_url(url) else read(url)
    try:
        image = _open(data)
        width, height = image.size
        if image.getexif().get(0x0112, 1) >= 5:
            width, height = height, width
    except Exception:   # noqa: BLE001 - whatever a broken file makes Pillow raise
        raise NanoodleError("couldn't read %s" % what, code="media-failed") from None
    if max(width, height) > MAX_SIDE:
        raise NanoodleError("%s is too large (%dx%d, at most %d pixels a side)" % (what, width, height, MAX_SIDE),
                            code="invalid-input")
    return image, (width, height)


def mask_to_source(mask_url, source_url, read):
    """The mask over black at the source's size: white is repainted, and whatever
    the mask leaves transparent is kept. ``read(url)`` downloads without the key."""
    from PIL import Image, ImageOps
    from .pictures import draw
    source, size = _picture(source_url, read, "the source image")
    mask, _size = _picture(mask_url, read, "the mask")
    try:
        both_png = source.format == mask.format == "PNG"
        mask = ImageOps.exif_transpose(mask).convert("RGBA")
        if both_png and mask.size != size:      # as a browser canvas does it
            mask = draw(mask, size, 0, 0, *size)
        flat = Image.alpha_composite(Image.new("RGBA", mask.size, "black"), mask).convert("RGB")
        if flat.size != size:
            flat = flat.resize(size, Image.Resampling.BILINEAR)
    except (OSError, ValueError, SyntaxError):
        raise NanoodleError("couldn't read the mask", code="media-failed") from None
    out = io.BytesIO()
    flat.save(out, "PNG")
    return make_data_url(out.getvalue(), "image/png")
