"""The picture or the video that some Music models work from beside the text. The catalog row of the model names the key
it goes out under. NanoGPT opens the file itself, so only a public link will do (link_only.py).
"""

from .catalog import catalog_item, supported
from .errors import NanoodleError
from .fields import is_blank, is_scalar, number_of, tidy_number
from .media import as_url
from .model_needs import check_port_cap
from .steps import as_dict, model_of
from .unset import js_parse_float
from .wired_settings import unread

_LINK_ONLY = {
    "image": "This model takes a picture by public link only. Paste a link into an Image input. A file from your device or a "
             "picture made here has none.",
    "video": "This model takes a video by public link only. Paste a link into a Video input, or connect a step that makes a "
             "video. A file from your device has none."}


def music_file_key(row, port):
    """The request key for what comes in at this port, or None when the model of this row takes no such file."""
    key = port + "_url"
    return key if isinstance(as_dict(supported(row)).get(key), (dict, list)) else None


def brings_music_file(ntype, links):
    """Do these wires into a Music step bring a file that only the row of its model can place?"""
    return ntype == "music" and any(link.to_port in _LINK_ONLY for link in links)


def is_filled(value):
    return is_scalar(value) and not is_blank(value)


def check_music_files(node, catalog, wired, link, extra=None):
    """Refuse a file that this model has no use for or cannot open, or its absence where the model needs one. ``wired``:
    the ports that bring something. ``link(port)``: what kind of address that is, where it is known. ``extra()`` gives the
    advanced parameters, which can hold the file too; None when they are not known."""
    row, given = catalog_item(catalog, "audio", model_of(node)), [port for port in _LINK_ONLY if port in wired]
    if given and not row:
        raise unread()
    for port in given:
        if not music_file_key(row, port):
            check_port_cap([port], 0, row.get("name") or row.get("id"), str, port)
    for port, message in _LINK_ONLY.items():
        key = music_file_key(row, port)
        if port in given:
            # An Image, Edit or Inpaint step gets its picture inside the answer.
            if link(port) not in (None, "https"):
                raise NanoodleError(message, code="invalid-input")
        elif (key and as_dict(supported(row)[key]).get("required") is True and extra
              and not is_filled(extra().get(key))):
            raise NanoodleError("This model needs “%s”. Connect it or pick another model." % port, code="missing-input")


def least_for_video(row):
    """The shortest sound that the model of this row makes for a video."""
    return number_of(supported(row).get("video_min_duration")) or 0


def with_music_files(inp, body, not_sent, row):
    """(body, not_sent) of a Music step with the wired files under the keys of the model. A wire wins over extraJson."""
    body, key = dict(body), music_file_key(row, "video")
    for port in _LINK_ONLY:
        url = as_url(inp.get(port))
        if is_filled(url):
            body[music_file_key(row, port)] = url
    asked = js_parse_float(body.get("duration"))
    if not key or not is_filled(body.get(key)) or not asked > 0:
        return body, not_sent
    used = body["duration"] = tidy_number(max(asked, least_for_video(row)))
    if used == asked:
        return body, not_sent
    typed = next((entry for entry in not_sent if entry["field"] == "duration"), None)
    return body, [*(entry for entry in not_sent if entry is not typed), {
        "field": "duration", "value": typed["value"] if typed else tidy_number(asked), "used": used}]
