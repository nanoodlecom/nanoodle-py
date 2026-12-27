"""What is known of a picture before the run, so that a step that is sure to fail with it is refused while nothing has
been paid for. No pixel is looked at.
"""

import re
import struct
from typing import NamedTuple, Optional

from .catalog import catalog_item
from .errors import NanoodleError
from .graph import PICTURE_STEPS
from .image_options import row_options
from .media import is_data_url, parse_data_url, sniff_mime
from .steps import as_dict, model_of
from .unset import js_string, js_truthy


class KnownPicture(NamedTuple):
    solid: bool = False             # it is sure to have no see-through parts
    short: Optional[int] = None     # the pixels of its shorter side, which a stored rotation does not change


def _shorter(width, height):
    return min(width, height) or None


def _png(data):
    if data[12:16] != b"IHDR":
        return KnownPicture()
    size = struct.unpack_from(">II", data, 16)
    solid, at = data[25] in (0, 2, 3), 33       # the kinds without a channel for opacity
    while solid and at + 12 <= len(data) and data[at + 4:at + 8] != b"IDAT":
        solid = data[at + 4:at + 8] != b"tRNS"      # a clear color
        at += 12 + struct.unpack_from(">I", data, at)[0]
    return KnownPicture(solid, _shorter(*size))


def _jpeg(data):
    at = 2      # segments before the picture data: FF, marker, a size that counts itself
    while at + 9 <= len(data) and data[at] == 0xff:
        marker = data[at + 1]
        if marker == 0xff:      # padding
            at += 1
            continue
        if 0xc0 <= marker <= 0xcf and marker not in (0xc4, 0xc8, 0xcc):
            return KnownPicture(True, _shorter(*struct.unpack_from(">HH", data, at + 5)))
        at += 2 + struct.unpack_from(">H", data, at + 2)[0]
    return KnownPicture(True)


def _webp(data):
    if data[12:16] != b"VP8 ":      # in the other kinds some parts may be clear
        return KnownPicture()
    return KnownPicture(True, _shorter(*(side & 0x3fff for side in struct.unpack_from("<HH", data, 26))))


_HEADS = {"image/png": _png, "image/jpeg": _jpeg, "image/webp": _webp}


def picture_head(url):
    """The same from the first bytes of a data: URL. Nothing for a link and for a kind that is not looked into."""
    try:
        data = parse_data_url(url)[1] if is_data_url(url) else b""
        read = _HEADS.get(sniff_mime(data))
        return read(data) if read else KnownPicture()
    except (NanoodleError, struct.error, IndexError):       # broken, or cut off
        return KnownPicture()


def _lettering(node_id, settled, wires, held):
    """The same for a Lettering step. It is as large as the picture behind the words, or cut out around them."""
    node, later = settled[node_id]

    def can_be(field, value):
        return field in later or node.fields.get(field) == value
    behind = [link for link in wires.inbound(node_id) if link.to_port == "background"]
    is_covered = behind and all(held((link.from_node, link.from_port)) for link in behind)
    is_cut = can_be("backing", "transparent") and not is_covered
    return KnownPicture(not is_cut, None if is_cut or (behind and can_be("shape", "background")) else 1024)


def _drawn(settled, catalog):
    """The same for a picture that a model makes: a JPEG has no see-through parts."""
    node, later = settled
    if not later.isdisjoint(("model", "modelOpts", "modelOpts.output_format")):
        return KnownPicture()
    model, chosen = model_of(node), as_dict(node.fields.get("modelOpts")).get("output_format")
    listed = row_options(catalog_item(catalog, "image", model) or {"id": model}).get("output_format") or {}
    kind = chosen if js_truthy(chosen) else listed.get("default")
    return KnownPicture(re.fullmatch("jpe?g", js_string(kind), re.I) is not None)


def known_picture(node_id, settled, wires, held, catalog):
    """The same for what reaches the port ``image`` of a step. ``settled``: node id -> (the step with its fields as far
    as they are known, the names of those that only the run can tell). ``held(source)`` is what the input step behind a
    wire holds, None when that is not known."""
    solid, resized = False, False
    while True:
        inbound = [link for link in wires.inbound(node_id) if link.to_port == "image"]
        found, link = KnownPicture(), inbound[0] if len(inbound) == 1 else None    # of several, one comes: which?
        node_id = link and link.from_node
        step = link and settled[node_id][0].type
        if step in ("mask", "resize") or (step == "qr" and wires.fed(node_id, "image")):    # it has what its own has
            solid, resized = solid or step != "resize", resized or step == "resize"
            continue
        if step == "upload":
            media = held((node_id, link.from_port))
            # A Texture maker recipe
            found = KnownPicture(True, max(512, media["size"])) if isinstance(media, dict) else picture_head(media)
        elif step in PICTURE_STEPS:
            found = _drawn(settled[node_id], catalog)
        elif step == "lettering":
            found = _lettering(node_id, settled, wires, held)
        elif step == "qr":
            found = KnownPicture(True, 1024)
        return KnownPicture(solid or found.solid, None if resized else found.short)
