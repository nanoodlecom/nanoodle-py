"""What kind of 3D file something is, and opening one in a step that works here. When it cannot, the error names what the
file is and what the step opens."""

import re

from .errors import NanoodleError
from .media import as_url, is_data_url, parse_data_url
from .steps import as_dict
from .unset import js_string

# The first bytes of each kind of 3D file. A zip is told apart by the names of the files in it.
_STARTS = tuple((kind, re.compile(start, re.S)) for kind, start in (
    ("glb", rb"glTF"), ("fbx", rb"Kaydara FBX|; FBX"), ("ply", rb"ply\s"), ("blend", rb"BLENDER"),
    ("usdz", rb"PK\x03\x04.*\.usd"), ("3mf", rb"PK\x03\x04.*(?:\[Content_Types\]|3D/)"), ("zip", rb"PK\x03\x04"),
    ("gltf", rb"\s*\{"), ("stl", rb"solid\s"), ("obj", rb"(?:#[^\n]*\n\s*)*(?:mtllib|o|g|v)\s")))
_HEAD = 400


def mesh_format(data, size=None):
    """"glb", "fbx" … by what is in the file, or "" when that does not tell. The start of the file will do when its ``size``
    is given."""
    known = next((kind for kind, start in _STARTS if start.match(data[:_HEAD])), "")
    # A binary STL has no mark, but its size follows from its number of triangles.
    if not known and len(data) >= 84 and (len(data) if size is None else size) == 84 + 50 * int.from_bytes(data[80:84], "little"):
        return "stl"
    return known


def _format_of_link(url):
    named = re.search(r"\.(glb|gltf|fbx|obj|stl|ply|usdz?|3mf|blend|zip)\Z", re.split(r"[?#]", url)[0], re.I)
    return named[1].lower() if named else ""


def written(kind):
    return "glTF" if kind.lower() == "gltf" else kind.upper()


def _start_of_file(url):
    """(the first bytes of a data URL, the size of the whole file). A large file is not decoded for them."""
    comma = url.find(",") + 1
    if not url[:comma].lower().endswith(";base64,"):
        return b"", None
    try:
        start = parse_data_url(url[:comma + -(-_HEAD // 3) * 4])[1]
    except NanoodleError:
        return b"", None
    return start, (len(url) - comma) / 4 * 3 - url[-2:].count("=")


def held_mesh(fields):
    """What a 3D input holds, or "": its first bytes say so, else the ending of its name, the type in its data URL, or the
    ending of its link."""
    held = as_url(fields.get("model"))
    url = "" if held is None else js_string(held)
    is_file = is_data_url(url)
    typed = re.match(r"data:(?:model|application)/(?:x-)?(gltf|ply|fbx|obj|stl)(-binary)?\b", url, re.I | re.A)
    named = _format_of_link(js_string(as_dict(fields.get("modelFile")).get("name") or ("" if is_file else url)))
    # A zip can hold anything, and nobody says who opens the older kinds of USD.
    return ((mesh_format(*_start_of_file(url)) if is_file else "") or ("" if named in ("usd", "zip") else named)
            or (typed and ("glb" if typed[2] else typed[1].lower())) or "")


def _wrong_format(kind, opens):
    return NanoodleError("this 3D file is %s, and this step opens %s — use a GLB file, or set the step that made it "
                         "to export GLB" % (written(kind), ", ".join(map(written, opens))), code="media-failed")


def open_mesh(source, opens, read, work):
    """``work(the file's bytes)``. ``source`` is a MediaRef, data: URL or link, ``opens`` are the formats that ``work``
    can read, and ``read(source)`` gives the bytes."""
    try:
        data = read(source)
    except NanoodleError as error:
        if error.code != "download":
            raise
        unread = NanoodleError("the 3D file behind this link cannot be read%s — save the file, then upload it in a "
                               "3D input" % (" (%s)" % error.status if error.status else ""),
                               code="download", status=error.status)
        unread.url = as_url(source)
        raise unread from error
    kind = mesh_format(data)
    if kind and kind not in opens:
        raise _wrong_format(kind, opens)
    try:
        return work(data)
    except NanoodleError as error:
        named = "" if kind else _format_of_link(as_url(source))
        if named and named not in opens and error.code in (None, "media-failed", "invalid-input"):
            raise _wrong_format(named, opens) from error
        raise
