"""The finished files of one step. Each is fetched once, and opened here only where its link does not tell what is
behind it: the provider's own links have no ending, and a reply may name no type."""

import re

from .content import lost_file
from .errors import NanoodleError
from .http_pool import origin_of
from .job_files import file_kind_of
from .media import is_data_url, make_data_url, parse_data_url, sniff_mime
from .mesh_file import mesh_format
from .web_address import is_local_link

# As many bytes of a file as its kind needs.
START_BYTES = 1024
_GLTF_PART = re.compile(rb'"(?:asset|accessors|buffers|bufferViews|meshes|nodes|scenes?|extensionsUsed)"\s*:')


def kind_of_bytes(data, mime):
    """What kind of file this is, by its type, else by its first bytes. "file" when neither tells."""
    declared = file_kind_of(content_type=mime)
    if declared not in ("file", "text"):    # hosts call an OBJ file text too
        return declared
    sniffed = file_kind_of(content_type=sniff_mime(data))
    if sniffed != "file":
        return sniffed
    kind = mesh_format(data)
    if kind and (kind != "gltf" or _GLTF_PART.search(data[:START_BYTES])):
        return "model3d"
    return "text" if declared == "text" or b"\0" not in data else "file"


class ResultFiles:
    def __init__(self, engine, node):
        self._engine = engine
        self._node = node
        self._found = {}    # link -> what anybody can open, or the error

    def collect(self, link, json=False):
        """A link that anybody can open, or the file itself. Raises when the link leads nowhere. ``json``: the file
        may be a report in JSON, which is otherwise what a server says when it has no file."""
        if link not in self._found:
            self._found[link] = self._resolve(link, json)
        if isinstance(self._found[link], NanoodleError):
            raise self._found[link]
        return self._found[link]

    def _resolve(self, link, json):
        try:
            url = self._engine.resolve_content_url(link, json=json)
            # Whatever a provider calls a result, only a web link or the file itself may become an output.
            if self._node.spec().get("network") and origin_of(url) is None and not is_data_url(url):
                raise NanoodleError("the result is not an http(s) link", code="download")
            return url
        except NanoodleError as error:
            return self._lost(error, link)

    def _lost(self, error, link):
        return lost_file(error, link, self._engine.base_url, self._engine.run_ids().get(self._node.id))

    def _stays_closed(self, link):
        """Is this a link to the user's own network that a provider elsewhere returned? It must not choose what is
        read there."""
        return is_local_link(link) and not is_local_link(self._engine.base_url)

    def read(self, link):
        """The words in a file with a report. Raises when it cannot be had."""
        url = self.collect(link, json=True)
        try:
            if self._stays_closed(url):
                raise NanoodleError("the report is behind a link to your own computer or network, which is not opened",
                                    code="download")
            data = (parse_data_url(url) if is_data_url(url) else self._engine.read_media(url, json=True))[1]
            if b"\0" in data:
                raise NanoodleError("the report is not text", code="download")
        except NanoodleError as error:
            raise self._lost(error, link) from None
        return data.decode("utf-8-sig", "replace")

    def open(self, link):
        """The file behind a link as a data: URL, None when it cannot be read here."""
        try:
            url = self.collect(link)
        except NanoodleError as error:
            if error is not self._found.get(link):
                raise
            return None
        if is_data_url(url) or self._stays_closed(url):
            return url if is_data_url(url) else None
        try:
            mime, data = self._engine.read_media(url)
        except NanoodleError:
            self._engine.check_cancel()
            return None
        return make_data_url(data, mime)

    def kind_of(self, link, json=False, open_links=True):
        """The kind of a file whose link does not tell it, "" when the file cannot be read. Without ``open_links``
        only a file that comes with the link is looked at, and a link that anybody can open stays closed."""
        try:
            url = self.collect(link, json)
        except NanoodleError as error:
            if error is not self._found.get(link):
                raise
            return ""
        if is_data_url(url):
            mime, data = parse_data_url(url)
            return kind_of_bytes(data, mime)
        named = file_kind_of(url)
        if named != "file" or not open_links or self._stays_closed(url):
            return named
        try:
            mime, data = self._engine.read_media(url, json=json, enough=START_BYTES)
        except NanoodleError as error:
            self._found[link] = self._lost(error, link)
            return ""
        return kind_of_bytes(data, mime)

    def errors(self):
        """What could not be collected: [(link, error)]."""
        return [(link, found) for link, found in self._found.items() if isinstance(found, NanoodleError)]
