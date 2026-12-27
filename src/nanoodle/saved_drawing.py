"""The picture of a Draw 2D step carries the script that drew it, in an iTXt chunk of the PNG, so that a later step can
change the drawing. The page of the makers writes and reads it. This looks whether a file has one, before anything is paid
for.
"""

import struct

from .errors import NanoodleError
from .fields import strict_json
from .media import media_bytes

_SIGNATURE, _HEAD = b"\x89PNG\r\n\x1a\n", b"nanoodle\0\0\0\0\0"


def _notes(png):
    """The texts that the PNG holds under our name."""
    at = 8
    while png.startswith(_SIGNATURE) and at + 12 <= len(png):
        size, kind = struct.unpack_from(">I4s", png, at)
        data = png[at + 8:at + 8 + size]
        at += 12 + size
        if at <= len(png) and kind == b"iTXt" and data.startswith(_HEAD):
            yield data[len(_HEAD):].decode("utf-8", "replace")


def check_drawing(url):
    """Refuse a wired drawing that holds no script."""
    try:
        kept = strict_json(next(_notes(media_bytes(url)), ""))
    except (ValueError, RecursionError):
        kept = None
    if not isinstance(kept, dict) or not isinstance(kept.get("code"), str):
        raise NanoodleError("the wired drawing holds no code to change. Wire the image of a Draw 2D step here, and any other "
                            "picture into image", code="invalid-input")
