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
from .unset import js_trim

# NanoGPT's edge (Vercel) rejects request bodies over ~4.5 MB; media rides inline
# as base64 data: URLs (there is no upload endpoint), so guard locally with a
# clear error. Compared against the STRING length of the inlined payload,
# mirroring play.html's MEDIA_INLINE_MAX.
MEDIA_INLINE_MAX = int(4.4 * 1024 * 1024)
# Transcribe uploads raw bytes (multipart) — its cap is on the byte size.
TRANSCRIBE_MAX_BYTES = int(3.5 * 1024 * 1024)
# An SVG shows itself within this many bytes.
SVG_HEAD = 6144

GENERIC_MIMES = ("application/octet-stream", "binary/octet-stream")

MODEL_FILE_MIMES = {".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".ply": "model/ply"}

_EXT_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp", ".svg": "image/svg+xml",
    ".apng": "image/apng", ".avif": "image/avif",
    ".ico": "image/vnd.microsoft.icon", ".cur": "image/x-win-bitmap",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg",
    ".oga": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac",
    ".aac": "audio/aac", ".m4a": "audio/mp4",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    **MODEL_FILE_MIMES,
    ".txt": "text/plain", ".json": "application/json",
}

_MIME_EXT = {
    "image/svg+xml": "svg", "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
    "image/webp": "webp", "image/bmp": "bmp", "image/avif": "avif", "image/apng": "apng",
    "image/vnd.microsoft.icon": "ico", "image/x-icon": "ico", "image/x-win-bitmap": "cur",
    "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/wav": "wav",
    "audio/x-wav": "wav", "audio/ogg": "ogg", "audio/flac": "flac",
    "audio/aac": "aac", "audio/mp4": "m4a",
    "video/mp4": "mp4", "video/webm": "webm", "video/quicktime": "mov",
    **{mime: ext[1:] for ext, mime in MODEL_FILE_MIMES.items()},
    "application/ply": "ply", "application/x-ply": "ply",
    "text/plain": "txt", "application/json": "json",
}


def sniff_mime(data, default="application/octet-stream"):
    """Best-effort mime sniff from magic bytes (images + common audio/video)."""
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
        return "video/mp4"
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return "video/webm"
    if re.match(rb"^ply\r?\nformat (ascii|binary_little_endian|binary_big_endian) 1\.0\r?\n", data[:64]):
        return "model/ply"
    if data[:4] == b"glTF":
        return "model/gltf-binary"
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


def b64_image_mime(b64):
    """Sniff an image mime from base64 magic prefixes (verbatim table from play.html)."""
    if b64.startswith("/9j/"):
        return "image/jpeg"
    if b64.startswith("iVBOR"):
        return "image/png"
    if b64.startswith("R0lG"):
        return "image/gif"
    if b64.startswith("UklGR"):
        return "image/webp"
    try:
        if _starts_svg(base64.b64decode(b64[:SVG_HEAD // 3 * 4])):
            return "image/svg+xml"
    except (ValueError, binascii.Error):
        pass
    return "image/png"


def make_data_url(data, mime=None):
    if mime is None:
        mime = sniff_mime(data)
    return "data:%s;base64,%s" % (mime, base64.b64encode(data).decode("ascii"))


def is_media_link(value):
    """Whether text is a link to a file or the file itself."""
    return re.match(r"(?:https?|data|blob):", js_trim(value), re.I) is not None


def is_data_url(url):
    return isinstance(url, str) and url[:5].lower() == "data:"


def media_type(content_type):
    """The bare media type of a Content-Type header; None when missing or generic,
    so that the bytes themselves are looked at instead."""
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    return None if mime in ("", *GENERIC_MIMES) else mime


def is_page_type(mime):
    """A web page or a JSON message: what a server sends when it has no file to give."""
    return mime in ("text/html", "application/xhtml+xml", "application/json", "text/json")


def parse_data_url(url):
    """data:[mime][;base64],payload -> (mime, bytes)."""
    if not is_data_url(url):
        raise NanoodleError("not a data: URL")
    head, _, payload = url.partition(",")
    meta = head[5:]
    mime = meta.split(";")[0] or "application/octet-stream"
    if ";base64" in meta:
        try:
            data = base64.b64decode(payload)
        except (binascii.Error, ValueError) as e:
            raise NanoodleError("invalid base64 in data: URL (%s)" % e)
    else:
        from urllib.parse import unquote_to_bytes
        data = unquote_to_bytes(payload)
    return mime, data


def media_bytes(url, fetcher=None):
    """The bytes of a MediaRef, or of a data: or http(s) URL. ``fetcher(url)`` downloads."""
    url = as_url(url)
    if is_data_url(url):
        return parse_data_url(url)[1]
    if isinstance(url, str) and re.match("https?://", url, re.I):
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
                 downloader: Optional[Callable] = None) -> None:
        self.url = url
        self._fetcher = fetcher  # callable(url) -> (bytes, content_type) for https
        # callable(url, path) -> content_type for https: streams to disk with
        # retries (transport.download_to_file via the engine). save() prefers
        # it over the in-memory fetcher so a large or flaky download never
        # hinges on a single whole-body read.
        self._downloader = downloader
        if mime is None and is_data_url(url):
            head = url[5:].split(",", 1)[0]
            mime = head.split(";")[0] or None
        self.mime = mime

    def bytes(self) -> builtins.bytes:
        """The content, decoded or downloaded into memory."""
        if is_data_url(self.url):
            _, data = parse_data_url(self.url)
            return data
        if self._fetcher is None:
            raise NanoodleError("no fetcher available to download %s" % self.url.split("?")[0])
        data, ctype = self._fetcher(self.url)
        if self.mime is None and ctype:
            self.mime = ctype.split(";")[0].strip() or None
        return data

    def save(self, path: Union[str, os.PathLike]) -> Union[str, os.PathLike]:
        """Write the content to ``path``, replacing a file there, and return ``path``."""
        if is_data_url(self.url):
            _, data = parse_data_url(self.url)
            return _write_atomic(path, data)
        if self._downloader is not None:
            ctype = self._downloader(self.url, path)
            if self.mime is None and ctype:
                self.mime = ctype.split(";")[0].strip() or None
            return path
        return _write_atomic(path, self.bytes())

    def suggested_extension(self) -> str:
        """A file extension for the content without the dot, "bin" when unknown."""
        mime = self.mime or (sniff_mime(self.bytes()) if is_data_url(self.url) else None)
        return _MIME_EXT.get((mime or "").split(";")[0].strip().lower(), "bin")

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
    return MediaRef(make_data_url(data, mime), mime=mime)
