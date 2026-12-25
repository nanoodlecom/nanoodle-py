"""Links to results: which are fetched with the key, which are handed on as they are.

The provider answers with links of three kinds. A content path on its own host
needs the key, so nobody else can open it: it is fetched here, and either leads
to a file host (whose link is handed on) or answers with the file. Any other API
address is refused, because its answer would be fetched with the caller's key and
end up in an output. Every other link is public and is not touched.
"""

import re
import urllib.parse

from .errors import NanoodleError
from .media import MediaRef, is_data_url, is_page_type, make_data_url, media_type
from .result import main_port
from .transport import MAX_REQUESTS, origin_of, redirect_target, same_origin, shown_url
from .unset import js_trim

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


def _is_content(url, base_url):
    """True for a content path, False for a public link; raises for the rest of the API."""
    if not _on_api(url, base_url):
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


def _file_id(url):
    """The id in a content link, for a message that must leave the rest of the query out. It is
    all that is left to find the file by when the answer named no job."""
    try:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    except ValueError:
        return None
    ids = [query[name][0] for name in ("id", "rid", "runId", "requestId") if name in query]
    return next((i for i in ids if re.fullmatch(r"[\w.:-]{1,128}", i, re.ASCII)), None)


def media_of(resp, url):
    """(mime, bytes) of a file that was asked for; mime is None when the server did not name it."""
    if not 200 <= resp.status < 300:
        raise NanoodleError("could not fetch %s (HTTP %d)" % (shown_url(url), resp.status),
                            code="download", status=resp.status)
    mime = media_type(resp.header("content-type"))
    if is_page_type(mime) or not resp.body:
        raise NanoodleError("%s answered with %s instead of a file" % (shown_url(url), mime if resp.body else "nothing"),
                            code="download")
    return mime, resp.body


def resolve(url, base_url, read):
    """A link anybody can open, or a data: URL. ``read(url)`` asks with the key and follows nothing."""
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
            mime, data = media_of(resp, current)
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


def publish(engine, node, inp, out):
    """A finished step's media with every link made usable outside this run, each
    link once. The step has been paid for, so a failure names its job.

    Media that only passes through was published by the step it came from. It is
    left alone, because it may be another server's: such a link must never be
    asked for with the key.

    Only the step's own output decides whether it worked. A companion file or one of
    several pictures that cannot be fetched is left out, with a notice, and the first
    picture that arrived stands in for a chosen one that is lost. The whole link of what is
    lost is in the notice's or the error's ``url``, never in the words.
    """
    if not isinstance(out, dict) or node.type == "endpoint":
        return out
    from_provider = node.spec().get("network")
    arrived = set().union(*map(_links, inp.values()))
    resolved, lost = {}, {}

    def usable(ref):
        if not ref.url or ref.url.startswith("data:") or ref.url in arrived:
            return ref
        if ref.url not in resolved:
            url = engine.resolve_content_url(ref.url)
            if from_provider and origin_of(url) is None and not is_data_url(url):
                raise NanoodleError("the result is not an http(s) link", code="download")
            resolved[ref.url] = ref if url == ref.url else engine._media_ref(url, mime=ref.mime)
        return resolved[ref.url]

    def uncollected(ref, error):
        """What to say about a paid file that cannot be fetched, with a way to find it."""
        job, file_id = engine.run_ids().get(node.id), _file_id(ref.url)
        if job is not None:
            return "%s — the finished result is NanoGPT job %s" % (error, job)
        return "%s — the finished file has the id %s" % (error, file_id) if file_id else str(error)

    def collect(label, ref, told=True):
        """The file, or None when it cannot be had. ``told``: a notice says so, once per link."""
        if ref.url in lost:
            return None
        try:
            return usable(ref)
        except NanoodleError as error:
            if error.code not in ("download", "redirect"):
                raise
            lost[ref.url] = failure = NanoodleError(uncollected(ref, error), code="download", status=error.status)
            failure.url = whole_link(ref.url)
            if told:
                engine.output_dropped(node, "%s left out: %s" % (label, failure), failure.url, label)
        return None

    def whole_link(link):
        try:
            return _absolute(js_trim(link), engine.base_url)
        except NanoodleError:
            return link

    def collect_all(port, refs):
        """[(position, file)] of what arrived."""
        found = [(i, collect("%s %d" % (port, i + 1), ref, told=False)) for i, ref in enumerate(refs)]
        return [(i, ref) for i, ref in found if ref is not None]

    def tell(port, refs):
        for link in dict.fromkeys(ref.url for ref in refs if ref.url in lost):
            engine.output_dropped(node, "one of the %s left out: %s" % (port, lost[link]), lost[link].url)

    def is_list(value):
        return isinstance(value, list) and value and all(isinstance(v, MediaRef) for v in value)

    main, done = main_port(node, out), {}
    value = out.get(main)
    pictures = out.get("images") if main == "image" and is_list(out.get("images")) else None
    if isinstance(value, MediaRef):
        arrived_pictures = collect_all("images", pictures) if pictures else []
        done[main] = collect(main, value, told=False) or (arrived_pictures[0][1] if arrived_pictures else None)
        if done[main] is None:
            raise lost[value.url]
    else:
        done[main] = value
    for port, value in out.items():
        if port == main:
            continue
        if isinstance(value, MediaRef):
            value = collect(port, value)
            if value is None:
                continue
        elif is_list(value):
            kept = collect_all(port, value)
            tell(port, value)
            value = [ref for _i, ref in kept]
            if port == "images" and isinstance(out.get("layers"), list):
                done["layers"] = [out["layers"][i] for i, _ref in kept]     # one entry per picture
        elif port in done:
            continue
        done[port] = value
    return {port: done[port] for port in out if port in done}
