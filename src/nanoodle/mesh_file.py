"""Opening a 3D file in a step that works here. When it cannot, the error names what the file is and what the
step opens."""

import re

from .errors import NanoodleError
from .media import as_url

# The first bytes of each kind of 3D file. A zip is told apart by the names of the files in it.
_STARTS = tuple((kind, re.compile(start, re.S)) for kind, start in (
    ("glb", rb"glTF"), ("fbx", rb"Kaydara FBX|; FBX"), ("ply", rb"ply\s"), ("blend", rb"BLENDER"),
    ("usdz", rb"PK\x03\x04.*\.usd"), ("3mf", rb"PK\x03\x04.*(?:\[Content_Types\]|3D/)"), ("zip", rb"PK\x03\x04"),
    ("gltf", rb"\s*\{"), ("stl", rb"solid\s"), ("obj", rb"(?:#[^\n]*\n\s*)*(?:mtllib|o|g|v)\s")))
_HEAD = 400


def mesh_format(data):
    """"glb", "fbx" … by what is in the file, or "" when that does not tell."""
    known = next((kind for kind, start in _STARTS if start.match(data[:_HEAD])), "")
    # A binary STL has no mark, but its size follows from its number of triangles.
    if not known and len(data) >= 84 and len(data) == 84 + 50 * int.from_bytes(data[80:84], "little"):
        return "stl"
    return known


def _format_of_link(url):
    named = re.search(r"\.(glb|gltf|fbx|obj|stl|ply|usdz?|3mf|blend|zip)\Z", re.split(r"[?#]", url)[0], re.I)
    return named[1].lower() if named else ""


def _wrong_format(kind, opens):
    def written(kind):
        return "glTF" if kind == "gltf" else kind.upper()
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
