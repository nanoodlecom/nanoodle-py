"""The files that a finished video or 3D job names: what kind each is, and the output port it goes to."""

import json
import re

from .steps import as_dict

_ENDINGS = (("model3d", "glb|gltf|fbx|obj|stl|ply|usdz|3mf"), ("image", "png|jpe?g|webp|gif|avif"),
            ("video", "mp4|mov|webm|mkv"), ("audio", "mp3|wav|ogg|flac|m4a"))


def link_path(url):
    return re.split(r"[?#]", str(url), maxsplit=1)[0].lower()


def file_kind_of(url="", content_type=""):
    """What kind of file this is, by its type, else by the end of its link: model3d, image, video, audio, text, or
    "file" when neither tells."""
    ctype, path = str(content_type or "").lower(), link_path(url)
    named = re.match("image/|video/|audio/", ctype)
    if named:
        return named[0][:-1]
    if "gltf" in ctype or "model/" in ctype:
        return "model3d"
    kind = next((kind for kind, endings in _ENDINGS if re.search(r"\.(?:%s)\Z" % endings, path)), None)
    if kind:
        return kind
    return "text" if re.search(r"\bjson\b|^text/", ctype) or re.search(r"\.(?:json|txt)\Z", path) else "file"


def reply_of(status):
    """What a finished job says about its result."""
    return as_dict(as_dict(status.get("data")).get("output") or status.get("output"))


def model3d_status_url(status, model=None):
    """The model's link in a finished 3D job. A bare video link is not a model."""
    out = reply_of(status)
    if str(out.get("kind") or "").lower() != "3d" and str(out.get("format") or "").lower() != "glb":
        return ""
    if model == "speridlabs/idol":   # model_url holds a preview, the splat is beside it
        return as_dict(out.get("model_mesh")).get("url") or ""
    listed = out.get("videoUrls")
    first = listed[0] if isinstance(listed, list) and listed else None
    return (out.get("model_url") or as_dict(out.get("model")).get("url") or as_dict(out.get("video")).get("url")
            or (first if isinstance(first, str) else as_dict(first).get("url")) or "")


def status_assets(status):
    """The files beside the main result, as [{label, url, kind}]. MoGe-3 gives a depth map, normals, a mask and a
    point cloud next to its GLB, and LTX AlphaGen a matte and a cutout next to its video."""
    out, assets = reply_of(status), []
    for key in ("model3d_assets", "processing_assets"):
        for asset in out.get(key) if isinstance(out.get(key), list) else ():
            if isinstance(asset, dict) and isinstance(asset.get("url"), str) and asset["url"]:
                assets.append({"label": str(asset.get("label") or asset.get("filename") or ""), "url": asset["url"],
                               "kind": file_kind_of(asset["url"], asset.get("contentType"))})
    return assets


def asset_outputs(engine, assets, primary_url, media_kind, picture=None, report=False):
    """The output ports for those files. ``assets`` always has the whole list as JSON, so nothing is lost; the
    first file of each role gets a port of its own. A 3D job without a main result gives its first model as
    ``model``. ``picture`` is the port for a picture without such a name, from a model that returns one.
    ``report`` says that the model writes reports: a file with one is in ``text``, still to be read."""
    if not assets:
        return {}
    out = {"assets": json.dumps(assets, separators=(",", ":"), ensure_ascii=False)}
    taken = set()

    def claim(role, test):
        for i, asset in enumerate(assets):
            if i not in taken and test(asset):
                taken.add(i)
                out[role] = engine._media_ref(asset["url"])
                return

    def named(kind, *words):
        return lambda asset: asset["kind"] == kind and any(word in asset["label"].lower() for word in words)

    if media_kind == "model3d":
        claim("depth", named("image", "depth"))
        claim("normals", named("image", "normal"))
        claim("mask", named("image", "mask"))
        if picture and picture not in out:
            claim(picture, lambda asset: asset["kind"] == "image" and not named("image", "thumb", "preview")(asset))
        claim("points", lambda asset: asset["kind"] == "model3d" and (
            named("model3d", "point")(asset) or link_path(asset["url"]).endswith(".ply")))
        n = 2 if primary_url else 1
        for i, asset in enumerate(assets):
            if asset["kind"] == "model3d" and i not in taken and asset["url"] != primary_url:
                out["model%d" % n if n > 1 else "model"] = engine._media_ref(asset["url"])
                n += 1
        written = next((asset["url"] for asset in assets if asset["kind"] == "text"), None)
        if written and (report or not primary_url):
            out["text"] = engine._media_ref(written)
    elif media_kind == "video":
        claim("matte", named("video", "matte"))
        claim("cutout", lambda asset: asset["url"] != primary_url and named("video", "cutout", "alpha")(asset))
    return out
