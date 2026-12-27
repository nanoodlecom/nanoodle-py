"""Reading a finished 3D job. It need not return a mesh: a print check returns a report, and a relief can return
its height map alone. All of it was paid for, so only a job that returned nothing usable has failed."""

import re
from collections import namedtuple

from .errors import NanoodleError
from .fields import indented_json
from .job_files import file_kind_of, model3d_status_url, reply_of, status_assets

# ``url`` is "" without a mesh, ``assets`` are {label, url, kind}, ``text`` is a report or "".
Model3dResult = namedtuple("Model3dResult", "url assets text")

# Fields of the reply that describe or name its files. They are no part of a report.
_ABOUT_FILES = frozenset(("kind", "format", "model", "model_url", "model_mesh", "video", "videoUrls",
                          "model3d_assets", "processing_assets"))

# What the label of a file says about its kind, for a file that does not tell. The first line that fits decides.
_LABELS = tuple((kind, re.compile(r"\b(?:%s)\b" % words, re.I | re.A)) for kind, words in (
    ("image", "png|jpe?g|webp"),
    ("model3d", "glb|gltf|fbx|obj|stl|ply|usdz|3mf"),
    ("text", "json|txt"),
    ("image", "depth|normals?|mask|map|image|picture|preview|thumbnail"),
    ("model3d", "mesh|model|points?|splat"),
    ("text", "report")))


def _link_of(value):
    url = value.get("url") if isinstance(value, dict) else value
    return url if isinstance(url, str) and re.match(r"(?:https?:)?//|/(?:api|v1)/", url, re.I) else ""


def _listed(value):
    return value if isinstance(value, list) else [value]


def _report_in(reply):
    """The report in the reply: a single field by itself, several as an object, each as JSON unless it is text."""
    said = {key: value for key, value in reply.items() if value is not None and value != ""
            and key not in _ABOUT_FILES and not any(map(_link_of, _listed(value)))}
    report = next(iter(said.values())) if len(said) == 1 else said or ""
    return report if isinstance(report, str) else indented_json(report)


def _is_usable(asset):
    return asset["kind"] not in ("video", "audio")


def model3d_result(status, model, returns):
    """The last answer to a status check as a Model3dResult, or None when it has nothing usable. ``returns`` are
    the kinds that the model returns, by its catalog row ("3d", "image", "json"), or None."""
    reply, url, assets = reply_of(status), model3d_status_url(status, model), status_assets(status)
    if not url and not any(map(_link_of, assets)):
        # No list of files, so every link counts, under the name of its field.
        assets = [{"label": field.replace("_", " "), "url": _link_of(file),
                   "kind": file_kind_of(_link_of(file), file.get("contentType") if isinstance(file, dict) else "")}
                  for field, value in reply.items() for file in _listed(value) if _link_of(file)]
    if url and ((returns is not None and "3d" not in returns) or file_kind_of(url) in ("image", "text")):
        assets.insert(0, {"label": "result", "url": url, "kind": file_kind_of(url)})
        url = ""
    writes = "json" in returns if returns is not None else not url and not assets
    text = _report_in(reply) if writes else ""
    if not url and not text and not any(_link_of(asset) and _is_usable(asset) for asset in assets):
        return None
    return Model3dResult(url, assets, text)


def with_kinds(result, kind_of):
    """A finished job with the kind of every file, which decides the output that it goes to. Links need not tell
    it: the provider's own have no ending, and a reply may name no type. Those files are opened by
    ``kind_of(link, **options)``, see ResultFiles."""
    url, files, text = result.url, [dict(asset) for asset in result.assets], result.text
    # The link of a mesh is handed on as it stands, so a mesh is only looked at when it came with the link.
    if url and file_kind_of(url) == "file" and kind_of(url, open_links=False, json=False) == "image":
        if not any(file["url"] == url for file in files):
            files.insert(0, {"label": "result", "url": url, "kind": "image"})
        url = ""
    for file in files:
        if file["kind"] == "file":
            told = "model3d" if file["url"] == url else kind_of(file["url"])
            words = file["label"].replace("_", " ")
            file["kind"] = told if told and told != "file" else next(
                (kind for kind, known in _LABELS if known.search(words)), "file")
    # Nothing tells what the rest is. The job was for a 3D file, so without one that is what it is given out as.
    if not url and not any(file["kind"] == "model3d" for file in files):
        unknown = next((file for file in files if file["kind"] == "file"), None)
        if unknown:
            unknown["kind"] = "model3d"
    if not url and not text and not any(map(_is_usable, files)):
        raise NanoodleError("completed but no model url, other file or report", code="empty-result")
    return Model3dResult(url, files, text)
