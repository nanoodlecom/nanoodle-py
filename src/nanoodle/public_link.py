"""The public link that an Image, Audio or Video input can hold beside its file, in the field ``url``."""

from .errors import NanoodleError
from .fields import is_blank
from .media import as_url
from .unset import js_string, js_trim
from .web_address import is_local_link, web_address

_FILE_FIELD = {"upload": "image", "aupload": "audio", "vupload": "video"}


def _text(value):
    return "" if value is None else js_trim(js_string(value))


def checked_link(value):
    """The link as a browser spells it. Refuses one that others could not open: it goes into requests as it is."""
    link = web_address(_text(value))
    if link is None or link.scheme != "https":
        raise NanoodleError("Use a full link that starts with https://.", code="invalid-input")
    if is_local_link(link.href):
        raise NanoodleError("Only your own computer or network can open this link. Use a public one.",
                            code="invalid-input")
    return link.href


def saved_link(ntype, fields):
    """(field, link) for an input step that holds a link and no file, else None."""
    field = _FILE_FIELD.get(ntype)
    link = field and _text(fields.get("url"))
    return (field, link) if link and is_blank(fields.get(field)) else None


def input_media(ntype, fields, field):
    """What an input step hands on: its file, or its link once that has been checked."""
    media, link = fields.get(field), _text(fields.get("url")) if ntype in _FILE_FIELD else ""
    return checked_link(link) if link and _text(as_url(media)) == link else media
