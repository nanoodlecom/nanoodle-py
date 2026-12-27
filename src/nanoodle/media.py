"""Media values: MediaRef, data: URL helpers, mime sniffing."""

import base64
import binascii
import builtins
import os
import re
import tempfile
from collections.abc import Callable
from typing import Optional, Union

from .errors import NanoodleError
from .unset import _JS_SPACE
from .web_address import web_address

# NanoGPT's edge (Vercel) rejects request bodies over ~4.5 MB; media rides inline
# as base64 data: URLs (there is no upload endpoint), so guard locally with a
# clear error. Compared against the STRING length of the inlined payload,
# mirroring play.html's MEDIA_INLINE_MAX.
MEDIA_INLINE_MAX = int(4.4 * 1024 * 1024)
# Transcribe uploads raw bytes (multipart) — its cap is on the byte size.
TRANSCRIBE_MAX_BYTES = int(3.5 * 1024 * 1024)
# An SVG shows itself within this many bytes.
SVG_HEAD = 6144

# What to do about a clip that no request can carry.
MAKE_SMALLER = {"audio": "cut it with a Trim audio step", "video": "make it smaller with a Trim video step"}

GENERIC_MIMES = ("application/octet-stream", "binary/octet-stream")

_EXT_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp", ".svg": "image/svg+xml",
    ".apng": "image/apng", ".avif": "image/avif",
    ".ico": "image/vnd.microsoft.icon", ".cur": "image/x-win-bitmap",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg",
    ".oga": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac",
    ".aac": "audio/aac", ".m4a": "audio/mp4", ".aiff": "audio/aiff", ".aif": "audio/aiff",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".mkv": "video/x-matroska",
    ".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".ply": "model/ply",
    ".fbx": "model/fbx", ".obj": "model/obj", ".stl": "model/stl", ".usdz": "model/vnd.usdz+zip", ".3mf": "model/3mf",
    ".txt": "text/plain", ".json": "application/json", ".html": "text/html", ".htm": "text/html",
}

_MIME_EXT = {
    "image/svg+xml": "svg", "image/png": "png", "image/jpeg": "jpg", "image/jpg": "jpg", "image/gif": "gif",
    "image/webp": "webp", "image/bmp": "bmp", "image/avif": "avif", "image/apng": "apng",
    "image/vnd.microsoft.icon": "ico", "image/x-icon": "ico", "image/x-win-bitmap": "cur",
    "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/ogg": "ogg", "audio/opus": "ogg", "audio/aac": "aac",
    "audio/webm": "webm", "audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav", "audio/vnd.wave": "wav",
    "audio/flac": "flac", "audio/x-flac": "flac", "audio/mp4": "m4a", "audio/m4a": "m4a", "audio/x-m4a": "m4a",
    "audio/aiff": "aiff", "audio/x-aiff": "aiff",
    "video/mp4": "mp4", "video/webm": "webm", "video/quicktime": "mov", "video/x-matroska": "mkv",
    "model/gltf-binary": "glb", "model/gltf+json": "gltf",
    "model/ply": "ply", "application/ply": "ply", "application/x-ply": "ply",
    "model/fbx": "fbx", "model/obj": "obj", "model/stl": "stl", "model/vnd.usdz+zip": "usdz", "model/3mf": "3mf",
    "text/plain": "txt", "text/markdown": "md", "text/csv": "csv", "text/html": "html", "application/pdf": "pdf",
    "application/json": "json",
}


def is_avif(data):
    """Whether an ISO media file is an AVIF picture. Its ftyp box lists a major brand, a minor version, then
    compatible brands; some name avif only among the last."""
    end, start = int.from_bytes(data[:4], "big"), 8
    if end == 1:
        end, start = int.from_bytes(data[8:16], "big"), 16
    end = min(end or len(data), len(data))
    return any(data[i:i + 4] in (b"avif", b"avis") for i in range(start, end - 3, 4) if i != start + 4)


def sniff_mime(data, default="application/octet-stream"):
    """The type of a file by its first bytes."""
    if not data:
        return default
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:2] == b"\xff\xd8":
        return "image/jpeg"
    if data[:4] == b"GIF8":
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    if data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xff and data[1] & 0xe0 == 0xe0):
        return "audio/mpeg"
    if data[:4] == b"OggS":
        return "audio/ogg"
    if data[:4] == b"fLaC":
        return "audio/flac"
    if len(data) > 11 and data[4:8] == b"ftyp":
        return "image/avif" if is_avif(data) else {b"M4A ": "audio/mp4", b"qt  ": "video/quicktime"}.get(
            data[8:12], "video/mp4")
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return "video/webm"
    if data[:2] == b"BM" and data[6:10] == bytes(4):    # reserved, always 0
        return "image/bmp"
    if data[:4] == b"FORM" and data[8:12] in (b"AIFF", b"AIFC"):
        return "audio/aiff"
    if re.match(rb"^ply\r?\nformat (ascii|binary_little_endian|binary_big_endian) 1\.0\r?\n", data[:64]):
        return "model/ply"
    if data[:4] == b"glTF":
        return "model/gltf-binary"
    if data.startswith(b"Kaydara FBX Binary"):
        return "model/fbx"
    if _starts_svg(data[:SVG_HEAD]):
        return "image/svg+xml"
    return default


def _after_prolog(head):
    """What follows a BOM, the XML declaration, comments and a document type. One pass: one pattern for
    it all can take forever."""
    head = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    if head[:5].lower() == b"<?xml":
        head = head.partition(b">")[2].lstrip()
    while True:
        if head.startswith(b"<!--"):
            close = b"-->"
        elif head[:9].lower() == b"<!doctype":
            close = b"]>" if re.match(rb"[^>\[]*\[", head) else b">"     # [ opens declarations
        else:
            return head
        head = head[4:].partition(close)[2].lstrip()


def _starts_svg(head):
    """Does this start of a file begin an SVG? It is read as text only: nothing parses or runs it."""
    return re.match(rb"<svg(?:\s|/?>)", _after_prolog(head), re.I) is not None


def is_svg_url(value):
    """Does this data: URL hold an SVG? Only its start is decoded. A link says no: nobody knows yet
    what it leads to."""
    if not is_data_url(value):
        return False
    start = value.find(",") + 1
    try:
        return _starts_svg(parse_data_url(value[:start + 3 * SVG_HEAD])[1][:SVG_HEAD])
    except NanoodleError:
        return False


def _head_of_base64(text, start=0, size=SVG_HEAD):
    """The first ``size`` bytes of the base64 that begins at ``start``, b"" when it is none."""
    try:
        return base64.b64decode(text[start:start + size // 3 * 4] + "==")   # needless padding is ignored
    except (ValueError, binascii.Error):
        return b""


def b64_image_mime(b64):
    """The type of a picture that came as bare base64, by its first bytes. A PNG when they show nothing."""
    if b64.startswith("/9j/"):
        return "image/jpeg"
    if b64.startswith("iVBOR"):
        return "image/png"
    if b64.startswith("R0lG"):
        return "image/gif"
    if b64.startswith("UklGR"):
        return "image/webp"
    mime = sniff_mime(_head_of_base64(b64))
    return mime if mime.startswith("image/") else "image/png"


def make_data_url(data, mime=None):
    if mime is None:
        mime = sniff_mime(data)
    return "data:%s;base64,%s" % (mime, base64.b64encode(data).decode("ascii"))


def ext_for_mime(mime):
    """The file extension of a type, without the dot. "bin" when it is unknown."""
    return _MIME_EXT.get((mime or "").split(";")[0].strip().lower(), "bin")


def is_media_link(value):
    """Whether text is a link to a file or the file itself. Text such as "http://" starts like a link and is none."""
    if re.match(r"https?:", value, re.I):
        return web_address(value) is not None
    return holds_file(value) or re.match("blob:[^%s]" % re.escape(_JS_SPACE), value, re.I) is not None


def is_data_url(url):
    return isinstance(url, str) and url[:5].lower() == "data:"


_HOLDS_FILE_RE = re.compile("data:[^%s,;]*(?:;[^,]*)?," % re.escape(_JS_SPACE), re.I)


def holds_file(text):
    """Is this text a file in an address, and not words such as "Data: 7, roughly"?"""
    return _HOLDS_FILE_RE.match(text) is not None


def media_type(content_type):
    """The bare media type of a Content-Type header; None when missing or generic,
    so that the bytes themselves are looked at instead."""
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    return None if mime in ("", *GENERIC_MIMES) else mime


def _is_json_type(mime):
    """application/json and its relatives, but not model/gltf+json, which is a file."""
    return re.fullmatch(r"(?:application|text)/(?:[\w.+-]+\+)?json", mime, re.A) is not None


def is_page_type(mime):
    """What a server sends when it has no file to give: a web page or a JSON message."""
    return bool(mime) and (mime in ("text/html", "application/xhtml+xml") or _is_json_type(mime))


def is_no_file(data, mime, json=False):
    """Did a server answer with no file: with nothing, or with a page? ``json``: the file may be JSON."""
    return not data or (is_page_type(mime) and not (json and _is_json_type(mime)))


def file_type(stated, data, url):
    """The type that a file is named after. Hosts commonly call a 3D file binary, text or something of
    their own. Then its first bytes tell what it is, and after them the ending of its link."""
    mime = (stated or "").lower()
    if mime == "text/plain" and is_data_url(url) and re.match("[^,]*;name=", url, re.I):
        return stated       # the text file of a Document input
    if mime in ("", "text/plain", *GENERIC_MIMES):
        seen = sniff_mime(data, None)
        if seen:
            return seen
    elif mime in _MIME_EXT or is_page_type(mime):
        return stated
    ending = None if is_data_url(url) else re.search(r"\.\w+$", re.split("[?#]", url, maxsplit=1)[0], re.A)
    named = _EXT_MIME.get(ending[0].lower(), "") if ending else ""
    return named if named.startswith(("image/", "audio/", "video/", "model/")) else stated or GENERIC_MIMES[0]


def clip_type(url):
    """The media type of a data: URL that holds sound or a clip. A type that says neither (none at all, or
    application/octet-stream) gives way to what the first bytes are. "" when those are unknown too."""
    comma = url.find(",")
    named = url[5:comma].split(";")[0].strip().lower()
    if re.match("(?:audio|video)/.", named):
        return named
    mime = sniff_mime(_head_of_base64(url, comma + 1, 66))
    return mime if mime.startswith(("audio/", "video/")) else ""


def sound_format(url):
    """The word that an input_audio part has for a sound's format, "" when it is unknown."""
    fmt = clip_type(url).partition("/")[2].removeprefix("x-")
    return {"mpeg": "mp3", "wave": "wav", "vnd.wave": "wav"}.get(fmt, fmt)


def check_inline_clip(url, what):
    """Refuse a clip (``what``: "audio" or "video") that no chat request can carry."""
    if not is_data_url(url) or "," not in url:
        raise NanoodleError("%s input must be a data: URL or a link to a clip" % what, code="invalid-input")
    if len(url) > MEDIA_INLINE_MAX:
        raise NanoodleError("%s clip is too large to inline (~4 MB send limit) — %s" % (what, MAKE_SMALLER[what]),
                            code="body-too-large")
    if not clip_type(url):
        raise NanoodleError("cannot tell what kind of %s clip this is — use a file with a known type, such as %s"
                            % (what, "MP3 or WAV" if what == "audio" else "MP4 or WebM"), code="invalid-input")


_TOO_LARGE = {
    "model": "This 3D file is too large to send: %.1f MB, and the limit is about 3 MB. Use a smaller file, or give the 3D "
             "input a public link to it.",
    **{kind: "this %s is too large to send (~4 MB limit of one request) — %s, or use a public link to it" % (kind, how)
       for kind, how in MAKE_SMALLER.items()},
    "image": "these pictures are too large to send (~4 MB limit of one request) — use fewer or smaller pictures",
    "file": "this file is too large to send (~4 MB limit of one request) — use a smaller one",
    "text": "request body is too large (~4 MB max) — shorten the text",
}


def request_too_large(sizes):
    """The error for a request over the limit, named after what fills most of it. ``sizes`` are the
    characters of each kind in _TOO_LARGE. A 3D file always gives the name, because the pictures beside it
    are made to fit."""
    kind = "model" if sizes.get("model") else max(
        ("text", *_TOO_LARGE), key=lambda kind: sizes.get(kind, 0))
    message = _TOO_LARGE[kind]
    return NanoodleError(message % (sizes["model"] * 0.75 / 1048576) if kind == "model" else message,
                         code="body-too-large")


def kind_of_file(url):
    """The word in _TOO_LARGE for what a data: URL holds."""
    kind = re.match("data:(model|video|audio|image)/", url, re.I)
    return kind[1].lower() if kind else "file"


def inline_sizes(body):
    """How many characters of each kind of file and of text a JSON body holds, for request_too_large."""
    sizes = {"text": len(body)}
    for part in re.finditer(r'("model_url":)?"(data:[^"]*)|"input_audio":\{"data":"[^"]*', body):
        kind = "model" if part[1] else kind_of_file(part[2]) if part[2] else "audio"
        sizes[kind] = sizes.get(kind, 0) + len(part[0])
        sizes["text"] -= len(part[0])
    return sizes


def parse_data_url(url):
    """data:[mime][;base64],payload -> (mime, bytes)."""
    if not is_data_url(url):
        raise NanoodleError("not a data: URL")
    head, _, payload = url.partition(",")
    meta = head[5:]
    mime = meta.split(";")[0] or "application/octet-stream"
    if ";base64" in meta.lower():
        try:
            data = base64.b64decode(payload + "==")     # it may be left out, and needless padding is ignored
        except (binascii.Error, ValueError) as e:
            raise NanoodleError("invalid base64 in data: URL (%s)" % e)
        if not data and payload.strip():
            raise NanoodleError("this file is damaged: its base64 text cannot be read", code="invalid-input")
    else:
        from urllib.parse import unquote_to_bytes   # a percent sign that starts no escape stands for itself
        data = unquote_to_bytes(payload)
    return mime, data


def _start_of(url):
    """The first bytes of the file in a data: URL, enough to tell its type."""
    comma = url.find(",") + 1
    if ";base64" in url[:comma].lower():
        return _head_of_base64(url, comma)
    from urllib.parse import unquote_to_bytes
    return unquote_to_bytes(url[comma:comma + SVG_HEAD])


def media_bytes(url, fetcher=None):
    """The bytes of a MediaRef, or of a data: or http(s) URL. ``fetcher(url)`` downloads."""
    url = as_url(url)
    if is_data_url(url):
        return parse_data_url(url)[1]
    if isinstance(url, str) and re.match("https?:", url, re.I):
        if fetcher is None:
            raise NanoodleError("can't download media: no fetcher available")
        return fetcher(url)
    raise NanoodleError("media must be a data: or http(s) URL", code="invalid-input")


def _write_atomic(path, data):
    """Write bytes to `path` via a temp file in the same directory + rename,
    so a failure mid-write never leaves a partial file at `path`."""
    dest_dir = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=dest_dir, prefix=".nanoodle-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


class MediaRef(object):
    """A media output value: a data: or https URL plus lazy byte access.

    ``str(ref)`` (and ``ref.url``) is the URL; ``ref.bytes()`` decodes/downloads
    the payload; ``ref.save(path)`` writes it to disk.
    """

    def __init__(self, url: str, mime: Optional[str] = None, fetcher: Optional[Callable] = None,
                 downloader: Optional[Callable] = None, name: Optional[str] = None) -> None:
        self.url = url
        self.name = name        # of the file it was read from. Only documents use it
        self._fetcher = fetcher  # callable(url) -> (bytes, content_type) for https
        # callable(url, path) -> content_type for https: streams to disk with
        # retries (transport.download_to_file via the engine). save() prefers
        # it over the in-memory fetcher so a large or flaky download never
        # hinges on a single whole-body read.
        self._downloader = downloader
        if is_data_url(url):
            mime = file_type(mime or url[5:url.find(",")].split(";")[0], _start_of(url), url)
        self.mime = mime        # of a hosted file it can be None until the file was read

    def bytes(self) -> builtins.bytes:
        """The content, decoded or downloaded into memory."""
        if is_data_url(self.url):
            _, data = parse_data_url(self.url)
            return data
        if self._fetcher is None:
            raise NanoodleError("no fetcher available to download %s" % self.url.split("?")[0])
        data, ctype = self._fetcher(self.url)
        self._settle_type(ctype, data)
        return data

    def _settle_type(self, ctype, data):
        self.mime = file_type(self.mime or (ctype or "").split(";")[0].strip(), data, self.url)

    def save(self, path: Union[str, os.PathLike]) -> Union[str, os.PathLike]:
        """Write the content to ``path``, replacing a file there, and return ``path``."""
        if is_data_url(self.url):
            _, data = parse_data_url(self.url)
            return _write_atomic(path, data)
        if self._downloader is not None:
            ctype = self._downloader(self.url, path)
            with open(path, "rb") as saved:
                self._settle_type(ctype, saved.read(SVG_HEAD))
            return path
        return _write_atomic(path, self.bytes())

    def suggested_extension(self) -> str:
        """A file extension for the content without the dot, "bin" when unknown. Of a hosted file only
        the link may be known before ``save`` or ``bytes``."""
        return ext_for_mime(file_type(self.mime, b"", self.url))

    def __str__(self) -> str:
        return self.url

    def __repr__(self):
        u = self.url
        if len(u) > 64:
            u = u[:61] + "..."
        return "MediaRef(url=%r, mime=%r)" % (u, self.mime)

    def __eq__(self, other):
        if isinstance(other, MediaRef):
            return self.url == other.url
        if isinstance(other, str):
            return self.url == other
        return NotImplemented

    def __hash__(self):
        return hash(self.url)


def as_url(value):
    """The URL of a media value, given as text or as a MediaRef."""
    return value.url if isinstance(value, MediaRef) else value


def media_from_file(path: Union[str, os.PathLike], mime: Optional[str] = None) -> MediaRef:
    """Read a local file into a MediaRef with an inline data: URL."""
    with open(path, "rb") as f:
        data = f.read()
    if mime is None:
        # A name can say which video or 3D format it is where the bytes cannot, but a picture
        # saved as photo.txt is still a picture.
        mime = _EXT_MIME.get(os.path.splitext(path)[1].lower()) or ""
        if not mime.startswith(("image/", "audio/", "video/", "model/")):
            mime = sniff_mime(data)
    return MediaRef(make_data_url(data, mime), mime=mime, name=os.path.basename(path))
