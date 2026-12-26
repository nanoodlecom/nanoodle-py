"""The media that wires bring to the steps of one run, and which of its links are opened.

NanoGPT cannot open a link to the user's own computer or network, so a paid step gets the
file, and another custom endpoint does too. Whoever wrote such a link chooses what is read on
that network. So only one that the user put into an input step is read, or that an endpoint on
this network returned.
"""

import re
import threading
from concurrent.futures import Future, wait

from .content import lost_file
from .endpoint import endpoint_resolve_target
from .errors import NanoodleError
from .fields import is_blank
from .graph import EDIT_IMG_RE, IMG_PORT_RE, MESH_PORT_RE, display_name
from .media import as_url, is_media_link, make_data_url, sniff_mime
from .transport import shown_url
from .unset import js_string, js_trim
from .web_address import is_local_link

# The ports that take a whole list of pictures.
_LIST_PORTS = {"edit": EDIT_IMG_RE, "llm": IMG_PORT_RE, "decide": IMG_PORT_RE}
# The steps that take the link to a sound as a setting too -> the links that stand in for a wired sound.
_LINKED_SOUND_STEPS = {"transcribe": re.compile("https:", re.I), "cleanvoice": re.compile("https?:", re.I)}
_USUAL_TYPE = {"image": "image/png", "video": "video/mp4", "audio": "audio/mpeg", "model": "model/gltf-binary",
               "text": "text/html"}


def _kind_of_port(port):
    """What a file has to be for a port that takes one: the first part of its type."""
    if "audio" in port:
        return "audio"
    if "vid" in port:
        return "video"
    return "model" if port == "model" or MESH_PORT_RE.match(port) else "text" if port == "game" else "image"


def file_of_kind(engine, link, kind):
    """The file behind a link as a data: URL of that kind (image, video, audio, model, or text for a page), or None
    when it cannot be read or is something else."""
    try:
        declared, data = engine.read_media(link, page=kind == "text")
    except NanoodleError:
        engine.check_cancel()
        return None
    # A recording may be both.
    fits = (kind + "/", "video/") if kind == "audio" else kind + "/"
    mime = next((mime for mime in (declared, sniff_mime(data)) if mime and mime.startswith(fits)),
                None if declared else _USUAL_TYPE[kind])
    return mime and make_data_url(data, mime)


def _strangers_link(url):
    error = NanoodleError("%s is on your own computer or network, but the custom endpoint that returned it is not, "
                          "so it was not opened. Have the endpoint return the file itself, or a public link"
                          % shown_url(url), code="download")
    error.url = url
    return error


class WiredMedia(object):
    def __init__(self, engine, graph, order, wires, runs):
        self.engine = engine
        self.graph = graph
        self.runs = runs
        # The steps whose output a custom endpoint wrote, also when a local step or a Decide only passes it on
        # -> the ids of those endpoints. Their links are never read with the user's key: the endpoint would
        # choose what the key opens.
        self.foreign = {}
        for nid in order:
            node = graph.node(nid)
            if node.spec().get("network") and node.type != "decide":
                continue
            writers = {nid} if node.type == "endpoint" else set().union(
                *(self.foreign.get(link.from_node, ()) for link in wires.inbound(nid)))
            if writers:
                self.foreign[nid] = writers
        self.at_home = set()    # the custom endpoints with an address on this computer or its network
        self.files = {}         # (kind, link) -> Future of the file, read once for all steps

    def bring(self, node, port, source, value):
        """What the wire from the step ``source`` brings to ``port``: the URL of the media, "" for none. A
        list of pictures goes on whole to the steps that take several; the others get the first."""
        if not isinstance(value, list):
            return self._read(node, port, source, value)
        several = [item for item in value if not is_blank(as_url(item))]
        takes_list = node.type == "endpoint" or (node.type in _LIST_PORTS and _LIST_PORTS[node.type].match(port))
        if not takes_list or len(several) < 2:
            return self._read(node, port, source, several[0] if several else "")
        return [self._read(node, port, source, item) for item in several]

    def _read(self, node, port, source, item):
        url = as_url(item)      # a file step hands on whatever its own wire brought
        if is_blank(url):
            return ""
        if not isinstance(url, str):
            url = None
        elif source not in self.foreign:
            try:
                url = self.engine.resolve_content_url(url)
            except NanoodleError as error:
                raise lost_file(error, url, self.engine.base_url)
        elif not is_media_link(url):
            raise NanoodleError("a custom endpoint's answer is wired in as media, but it is not a web link or a file",
                                code="invalid-input")
        if url is None or not is_media_link(url):
            raise NanoodleError("the %s port needs a link to a file or the file itself, but %s gave something else"
                                % (port, display_name(self.graph.node(source))), code="invalid-input")
        opened = self.open(node, port, source, url)
        return item if opened == getattr(item, "url", None) else opened

    def open(self, node, port, source, link):
        """The link, or the file behind it when it is a local one that this step cannot use as it is."""
        if not is_local_link(link):
            return link
        paid, endpoint = node.spec().get("network"), node.type == "endpoint"
        writer = self._writer(source, link)
        home = writer == "home"
        if writer == "stranger":
            if endpoint:
                return link
            raise _strangers_link(link)
        if not paid and not (home and endpoint):
            return link
        if not home and is_local_link(self.engine.base_url):
            return link
        kind = _kind_of_port(port)

        def refuse(why, instead):
            error = NanoodleError("NanoGPT can't open %s, which is on your own computer or network, and %s. %s, or use "
                                  "a public link" % (shown_url(link), why, instead), code="download")
            error.url = link
            raise error
        if not home and not self._is_users(link):
            refuse("only an input step or a custom endpoint may bring such a link", "Put the file into an input step")
        file = self._file(link, kind)
        if file is None and paid and home:
            # The server may still be writing it, and without it the step cannot be paid for.
            file = file_of_kind(self.engine, link, kind)
        if file is None and paid:
            refuse("the %s could not be read there" % kind, "Have your server return the file itself" if home
                   else "Put the file itself into the input step")
        return link if file is None else file

    def _file(self, link, kind):
        """The file behind a link, read once for all steps. The read has a thread of its own, so the limit of
        one step does not end it for the others."""
        mine = Future()
        file = self.files.setdefault((kind, link), mine)

        def read():
            try:
                mine.set_result(file_of_kind(self.engine, link, kind))
            except BaseException as error:   # noqa: BLE001 - whoever waits for it gets it
                mine.set_exception(error)
        if file is mine:
            threading.Thread(target=read, daemon=True).start()
        while not file.done():
            self.engine.check_cancel()
            wait([file], timeout=0.05)
        return file.result()

    def linked_sound(self, node, inp, source):
        """The link in the step stands in for a wired sound: ``inp`` with the file behind it, when it is a local
        one. ``source`` is the step that brings the link, None when it is saved."""
        link = js_trim(js_string(node.fields.get("url") or ""))
        stands_in = _LINKED_SOUND_STEPS.get(node.type)
        if not stands_in or not stands_in.match(link) or not (is_blank(inp.get("audio")) and is_blank(inp.get("video"))):
            return inp
        sound = self.open(node, "audio", source or node.id, link)
        return inp if sound == link else {**inp, "audio": sound}

    def _is_users(self, link):
        """Did the user put this link into an input step, or into the setting of a step that takes one?"""
        def held(node):
            if node.type.endswith("upload"):
                return node.fields.values()
            return (node.fields.get("url"),) if node.type in _LINKED_SOUND_STEPS else ()
        return any(isinstance(value, str) and js_trim(value) == js_trim(link)
                   for node in self.graph.nodes.values() for value in map(as_url, held(node)))

    def _writer(self, source, link):
        """Whose rule a local link follows that ``source`` gives or passes on: "home" when a custom endpoint on
        this computer or its network returned exactly this link as a file, "stranger" when another endpoint may
        have written it, else None. What the one at home says in words can be anybody's: a chat repeats what it
        is told."""
        writers = self.foreign.get(source, set())
        returned = any(as_url(item) == link for writer in writers & self.at_home
                       for port, value in (self.runs[writer].out or {}).items() if port != "text"
                       for item in (value if isinstance(value, list) else (value,)))
        return "home" if returned else "stranger" if writers - self.at_home else None

    def check_endpoint(self, node, inp, sound_from):
        """Note where a custom endpoint is, before it is asked. In a chat the sound itself goes out, so it
        must not come from a link that stays closed. ``sound_from`` is the step that brings it."""
        target, sound = endpoint_resolve_target(node, inp), as_url(inp.get("audio"))
        if is_local_link(target["url"]):
            self.at_home.add(node.id)
        if target["mode"] == "chat" and is_local_link(sound) and self._writer(sound_from, sound) == "stranger":
            raise _strangers_link(sound)
