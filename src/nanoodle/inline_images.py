"""Pictures as a request carries them: small enough to send, and masks that fit their source.

Pillow does this work, so a paid request never fails for want of ffmpeg. Only an SVG needs Chromium.
"""

import io

from .errors import NanoodleError
from .media import MEDIA_INLINE_MAX, is_data_url, make_data_url, media_bytes, sniff_mime

# Room for the rest of the request (model id, prompt, options) beside the picture.
INLINE_IMAGE_BUDGET = MEDIA_INLINE_MAX - 128 * 1024
# The longest side tried, in this order, until the picture fits.
FIT_SIDES = (2048, 1448, 1024, 724, 512)
MAX_SIDE = 8192     # the largest picture any step works on


def open_shown(data):
    """A picture turned and cut as a browser shows it. Its pixels may not be decoded yet."""
    from PIL import Image, ImageOps
    image = Image.open(io.BytesIO(data))
    if image.format == "AVIF":
        from .sprite_avif import present_avif
        return present_avif(image, data)
    # Browsers ignore the rotation that a camera stored in a WebP.
    return image if image.format == "WEBP" else ImageOps.exif_transpose(image)


def fit_image_inline(url, check_cancel=lambda: None, deadline=None):
    """``url`` itself when it can be sent as it is, else the same picture made smaller.

    NanoGPT has no upload address: an inline picture over the limit is certain to
    be refused, while image models return pictures that size every day.
    """
    if not is_data_url(url) or len(url) <= INLINE_IMAGE_BUDGET:
        return url
    from .pictures import resize_crop_image
    for side in FIT_SIDES:
        check_cancel()
        try:    # never makes it larger
            fitted = resize_crop_image(url, "fit", side, side, cancel_check=check_cancel, deadline=deadline)
        except NanoodleError as error:
            check_cancel()
            # A missing program or a time limit is not the picture's fault.
            code = "body-too-large" if error.code in (None, "media-failed") else error.code
            raise NanoodleError("image is too large to send inline (~4 MB max) and couldn't be made smaller (%s) — "
                                "use a smaller image" % error, code=code) from None
        if len(fitted) <= INLINE_IMAGE_BUDGET:
            return fitted
    raise NanoodleError("image is too large to send inline even after resizing (~4 MB max) — use a smaller image",
                        code="body-too-large")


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
    the mask leaves transparent is kept. ``fetcher(url)`` downloads without the key."""
    from .pictures import SVG, draw, on_black, open_upright
    source, mask = media_bytes(source_url, fetcher), media_bytes(mask_url, fetcher)
    if sniff_mime(source) == SVG:
        size = open_upright(source, "the source image", **limits).size
    else:
        size = _shown_size(source, "the source image")
    if sniff_mime(mask) != SVG:
        _shown_size(mask, "the mask")       # one that is too large is refused before it is decoded
    image = open_upright(mask, "the mask", size, **limits)
    out = io.BytesIO()
    on_black(draw(image, size, 0, 0, *size)).save(out, "PNG")
    return make_data_url(out.getvalue(), "image/png")
