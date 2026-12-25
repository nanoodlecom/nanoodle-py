"""Documents: a PDF, which goes to the model as a file, or a text file, whose words go into the prompt.

A graph keeps one as a data: URL with its file name: data:text/plain;name=notes.txt;base64,… The rules are in
SPEC-engine.
"""

import base64
import re
import unicodedata
from collections import namedtuple
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import quote, unquote

from .errors import NanoodleError
from .inline_images import INLINE_IMAGE_BUDGET, text_length
from .media import MEDIA_INLINE_MAX, is_data_url
from .unset import js_trim, js_truthy

# Ending of the file name -> media type.
_TYPES = {"pdf": "application/pdf", "txt": "text/plain", "md": "text/markdown", "csv": "text/csv"}
# The most characters that a stored document may have. The rest of a request is for the prompt.
_ROOM = INLINE_IMAGE_BUDGET
# Some bytes stand for nothing in Windows-1252. A browser reads them as control characters.
_WINDOWS_1252 = {byte: bytes([byte]).decode("cp1252", "ignore") or chr(byte) for byte in range(0x80, 0xa0)}


def _invalid(message):
    return NanoodleError(message, code="invalid-input")


def _too_large(size):
    megabytes = (Decimal(size) / 1048576).quantize(Decimal("0.1"), ROUND_HALF_UP)
    return NanoodleError("This document is too large to send: %s MB, and the limit is about 3 MB. Use a smaller file."
                         % megabytes, code="body-too-large")


def _wrong_kind():
    return _invalid("Choose a PDF, .txt, .md or .csv file.")


def _file_name(name):
    """The name of a document as others may see it: without the folders that it was in."""
    last = re.split(r"[\\/]", name)[-1]
    return js_trim("".join(c for c in last if not unicodedata.category(c).startswith("C")))[-100:]


def _kind_of(name, mime):
    ending = name.lower().rpartition(".")[2]
    return ending if ending in _TYPES else next((kind for kind, known in _TYPES.items() if known == mime), None)


def _decoded(data):
    """The text of a file, whatever program wrote it."""
    encoding = {b"\xff\xfe": "utf-16-le", b"\xfe\xff": "utf-16-be"}.get(data[:2], "utf-8")
    try:
        return data.decode(encoding).removeprefix("\ufeff")
    except UnicodeDecodeError:
        return data.decode("latin-1").translate(_WINDOWS_1252)


def store_document(data, name="", mime=None):
    """A file as a graph keeps it. A text file is kept as UTF-8."""
    kind = _kind_of(name, mime)
    if not kind:
        raise _wrong_kind()
    if len(data) * 4 / 3 > _ROOM:
        raise _too_large(len(data))
    if kind == "pdf":
        if b"%PDF-" not in data[:1024]:
            raise _wrong_kind()
    else:
        text = _decoded(data)
        if "\0" in text:
            raise _wrong_kind()
        if not js_trim(text):
            raise _invalid("This file is empty.")
        data = text.encode("utf-8")
    url = "data:%s;name=%s;base64,%s" % (_TYPES[kind], quote(_file_name(name), safe="!~*'()"),
                                         base64.b64encode(data).decode("ascii"))
    if len(url) > _ROOM:
        raise _too_large(len(data))
    return url


# What a stored document holds. ``data`` is the bytes as base64, as they were stored.
_Document = namedtuple("_Document", "kind name data")


def _is_base64(text):
    """Can everybody read this? Other decoders skip what is no base64, and a damaged file would be paid for."""
    text = re.sub("[\t\n\f\r ]", "", text)
    if len(text) % 4 == 0:
        text = text[:-2] + text[-2:].rstrip("=")
    return len(text) > 1 and len(text) % 4 != 1 and re.fullmatch("[A-Za-z0-9+/]*", text) is not None


def _bytes_of(data):
    data = re.sub("[\t\n\f\r =]", "", data)
    return base64.b64decode(data + "=" * (-len(data) % 4))


def _read(url):
    """The _Document in a data: URL, None when it cannot be read."""
    if not is_data_url(url) or "," not in url:
        return None
    head, _, data = url[5:].partition(",")
    mime, *rest = head.split(";")
    kind = _kind_of("", mime.lower())
    if not kind or not rest or rest.pop().lower() != "base64" or not _is_base64(data):
        return None
    name = next((part[5:] for part in rest if part[:5].lower() == "name="), "")
    try:
        name = "" if re.search("%(?![0-9A-Fa-f]{2})", name) else unquote(name, errors="strict")
    except UnicodeDecodeError:
        name = ""
    return _Document(kind, _file_name(name) or "document." + kind, data)


def _text_of(document):
    if document.kind == "pdf":
        return None
    return _bytes_of(document.data).decode("utf-8", "replace").removeprefix("\ufeff")


def _readable(url):
    document = _read(url)
    if not document:
        raise _invalid("Couldn’t read this document. Choose the file again.")
    return document


def check_document(url, text_wired=False):
    """Refuse a stored document that no step can use. ``text_wired``: something is wired to its text."""
    document = _readable(url)
    if len(url) > _ROOM:
        raise _too_large(len(document.data) * 0.75)
    if text_wired and document.kind == "pdf":
        raise _invalid("A PDF has no text output. Wire “document” to an LLM step, or use a .txt, .md or .csv file.")


def document_text(url):
    """The text of a stored document: "" without a document, None when it has none."""
    if not js_truthy(url):
        return ""
    document = _read(url)
    return document and _text_of(document)


def with_document(prompt, url):
    """(prompt, part): the prompt with the words of a text file after it, or the part of the message that carries a
    PDF."""
    kind, name, data = document = _readable(url)
    if kind != "pdf":
        return "%s\n\n%s:\n%s" % (prompt, name, _text_of(document)), None
    return prompt, {"type": "file", "file": {"filename": name, "file_data": "data:application/pdf;base64," + data}}


def document_too_much(_cause=None):
    return NanoodleError("This step would send more than about 4 MB. Use a smaller document, or fewer files next to it.",
                         code="body-too-large")


def check_document_fits(messages):
    """Refuse messages with a document in them that no request can carry."""
    if text_length(messages) > MEDIA_INLINE_MAX:
        raise document_too_much()


def check_known_request(url, prompt, others):
    """The same before the run, by the least that the request will hold. What is wrong with the document itself, its
    own step says."""
    if _read(url) and len(url) <= _ROOM:
        check_document_fits([*with_document(prompt, url), *others])
