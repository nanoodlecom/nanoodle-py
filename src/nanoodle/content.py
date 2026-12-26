"""Links to results: which are fetched with the key, which are handed on as they are.

The provider answers with links of four kinds. A content path on its own host
needs the key, so nobody else can open it: it is fetched here, and either leads
to a file host (whose link is handed on) or answers with the file. A content path
with a signature that is still valid opens without the key and is handed on. Any
other API address is refused, because its answer would be fetched with the caller's
key and end up in an output. Every other link is public and is not touched.
"""

import re
import time
import urllib.parse

from .errors import NanoodleError
from .media import MediaRef, is_no_file, make_data_url, media_type
from .result import main_port
from .transport import MAX_REQUESTS, origin_of, redirect_target, same_origin, shown_url
from .unset import js_number, js_trim

# The exact paths that answer with a file. A prefix is not enough.
CONTENT_PATHS = frozenset((
    "/api/generate-video/content",
    "/api/images/content",
    "/v1/audio/content",
    "/v1/media/content",
))


def _on_api(url, base_url):
    path = urllib.parse.urlsplit(url).path
    return same_origin(url, base_url) and re.match(r"/(?:api|v1)(?:/|$)", path) is not None


def _query(url):
    """The first value of each name in a link's query."""
    try:
        return {name: values[0] for name, values in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
    except ValueError:
        return {}


def _is_signed(url):
    """Does the link's own signature open the file, until ``expires`` (in seconds)? Picture links always need the
    key."""
    path, query = urllib.parse.urlsplit(url).path, _query(url)
    return (re.search(r"/content/?\Z", path) is not None and "/images/" not in path and "sig" in query
            and js_number(query.get("expires")) > time.time())


def _is_content(url, base_url):
    """True for a content path, False for a public or signed link; raises for the rest of the API."""
    if not _on_api(url, base_url) or _is_signed(url):
        return False
    if urllib.parse.urlsplit(url).path not in CONTENT_PATHS:
        raise NanoodleError("%s is not a content file, so it was not fetched" % shown_url(url), code="download")
    return True


def _absolute(link, base_url):
    """``link`` as a browser on the provider's site reads it. Raises when that is no web address."""
    try:
        url = urllib.parse.urljoin(base_url + "/", link)
    except ValueError:
        url = None
    if origin_of(url) is None:
        raise NanoodleError("the result is not an http(s) link", code="download")
    return url


def absolute_link(link, base_url):
    """A result's link as an address anybody can place: a relative one belongs to the provider."""
    try:
        return _absolute(link, base_url) if re.match("https?:|/", link, re.I) else link
    except NanoodleError:
        return link


def _file_id(url):
    """The id in a content link, for a message that must leave the rest of the query out. It is
    all that is left to find the file by when the answer named no job."""
    query = _query(url)
    ids = [query[name] for name in ("id", "rid", "runId", "requestId") if name in query]
    return next((i for i in ids if re.fullmatch(r"[\w.:-]{1,128}", i, re.ASCII)), None)


def lost_file(error, link, base_url, job=None):
    """The error for a file that cannot be had, with a way to find it. Any other error is raised."""
    if error.code not in ("download", "redirect"):
        raise error
    named = _file_id(link)
    where = (" — the finished result is NanoGPT job %s" % job if job is not None
             else " — the finished file has the id %s" % named if named else "")
    lost = NanoodleError(str(error) + where, code="download", status=error.status)
    try:
        lost.url = _absolute(js_trim(link), base_url)
    except NanoodleError:
        lost.url = link
    lost.__cause__ = error
    return lost


def media_of(resp, url, json=False, page=False):
    """(mime, bytes) of a file that was asked for; mime is None when the server did not name it. ``json``: the
    file may be JSON, and ``page``: it may be a web page. Otherwise that is what a server says when it has none."""
    if not 200 <= resp.status < 300:
        raise NanoodleError("could not fetch %s (HTTP %d)" % (shown_url(url), resp.status),
                            code="download", status=resp.status)
    mime = media_type(resp.header("content-type"))
    if is_no_file(resp.body, mime, json) and not (page and resp.body):
        raise NanoodleError("%s answered with %s instead of a file" % (shown_url(url), mime if resp.body else "nothing"),
                            code="download")
    return mime, resp.body


def resolve(url, base_url, read, json=False):
    """A link anybody can open, or a data: URL. ``read(url)`` asks with the key and follows nothing. ``json`` as
    in ``media_of``."""
    link = js_trim(url)
    if re.match(r"(?:data|blob):", link[:5], re.I):
        return link
    if origin_of(link) is None and not link.startswith("/"):
        return link     # not a link to anything here, e.g. a sample's relative path
    current = _absolute(link, base_url)
    if not _is_content(current, base_url):
        return link if origin_of(link) else current
    for _ in range(MAX_REQUESTS):
        resp = read(current)
        target = redirect_target(resp, current)
        if target is None:
            mime, data = media_of(resp, current, json)
            return make_data_url(data, mime)
        if origin_of(target) is None or urllib.parse.urlsplit(target).username is not None:
            raise NanoodleError("%s redirects to no usable location" % shown_url(current), code="download")
        if not _is_content(target, base_url):
            return target   # with its signature, which the next reader needs
        current = target
    raise NanoodleError("%s redirects did not resolve to a file" % shown_url(current), code="download")


def _links(value):
    """The links of a port's value: media, or a list of them."""
    return {getattr(v, "url", v) for v in (value if isinstance(value, list) else [value])
            if isinstance(v, (str, MediaRef))}


def publish(engine, node, inp, out, files):
    """A finished step's media with every link made usable outside this run, each
    link once. The step has been paid for, so a failure names its job (result_files.py).

    Media that only passes through was published by the step it came from, and what
    a custom endpoint wrote is not NanoGPT's, also when an input step hands it on.
    Both are left alone: such a link must never be asked for with the key.

    Only the step's own output decides whether it worked. A companion file or one of
    several pictures that cannot be fetched is left out, with a notice, and the first
    picture that arrived stands in for a chosen one that is lost. A 3D job that has no mesh
    fails only when nothing could be fetched. The whole link of what is lost is in the notice's
    or the error's ``url``, never in the words.
    """
    if not isinstance(out, dict) or node.id in engine.foreign:
        return out
    arrived = set().union(*map(_links, inp.values()))
    lost = {}       # link -> error

    def collect(ref):
        """The file, or None when it cannot be had."""
        if not ref.url or ref.url.startswith("data:") or ref.url in arrived:
            return ref
        try:
            url = files.collect(ref.url)
        except NanoodleError as error:
            if error.code != "download":
                raise
            lost[ref.url] = error
            return None
        return ref if url == ref.url else engine._media_ref(url, mime=ref.mime)

    def read(ref):
        """The words of a report that came as a file."""
        try:
            return files.read(ref.url)
        except NanoodleError as error:
            if error.code != "download":
                raise
            lost[ref.url] = error
            return None

    def collect_all(refs):
        """[(position, file)] of what arrived."""
        found = [(i, collect(ref)) for i, ref in enumerate(refs)]
        return [(i, ref) for i, ref in found if ref is not None]

    def tell(what, link, port=None):
        engine.output_dropped(node, "%s left out: %s" % (what, lost[link]), lost[link].url, port)

    def is_list(value):
        return isinstance(value, list) and value and all(isinstance(v, MediaRef) for v in value)

    main, done, gone = main_port(node, out), {}, {}
    if node.type == "model3d" and "model" not in out:
        main = None
    value = out.get(main)
    pictures = out.get("images") if main == "image" and is_list(out.get("images")) else None
    if isinstance(value, MediaRef):
        arrived_pictures = collect_all(pictures) if pictures else []
        done[main] = collect(value) or (arrived_pictures[0][1] if arrived_pictures else None)
        if done[main] is None:
            raise lost[value.url]
    elif main:
        done[main] = value
    for port, value in out.items():
        if port == main:
            continue
        if isinstance(value, MediaRef):
            value, link = read(value) if port == "text" else collect(value), value.url
            if value is None:
                gone[port] = link
                continue
        elif is_list(value):
            kept = collect_all(value)
            if port == "images":
                for number in sorted(set(range(len(value))) - {i for i, _ref in kept}):
                    tell("picture %d of %d" % (number + 1, len(value)), value[number].url, "picture%d" % (number + 1))
            else:
                for link in dict.fromkeys(ref.url for ref in value if ref.url in lost):
                    tell("one of the " + port, link)
            value = [ref for _i, ref in kept]
            if port == "images" and isinstance(out.get("layers"), list):
                done["layers"] = [out["layers"][i] for i, _ref in kept]     # one entry per picture
        elif port in done:
            continue
        done[port] = value
    # A 3D step also looked into files that have no output of their own.
    others = [link for link, _error in files.errors() if link not in lost]
    if main is None and not done.keys() - {"assets"} and (gone or others):
        raise lost[next(iter(gone.values()))] if gone else files.errors()[0][1]
    lost.update(files.errors())
    for port, link in gone.items():
        tell(port, link, port)
    for link in others:
        tell("one of the files", link, "")
    return {port: done[port] for port in out if port in done}
