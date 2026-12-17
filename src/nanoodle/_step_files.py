"""Save requested intermediate results without changing which steps run."""

import os
import re
import tempfile

from . import MediaRef, NanoodleError
from .endpoint import endpoint_out_port


def select_steps(graph, ids):
    steps = []
    for key in dict.fromkeys(ids or []):
        node = graph.nodes.get(key)
        if not node or not node.spec().get("outputs"):
            raise NanoodleError("--save-step: no step with output for ID %r. Check Nodes in inspect." % key)
        steps.append(node)
    return steps


def _ports(node, run):
    # Match the primary output, all extracted frames and sprite videos.
    # Wires and settings can change the actual output ports.
    if not run or run.status not in ("done", "gated") or not run.out:
        return
    out = run.out
    primary = node.spec()["outputs"][0][0]
    if node.type == "endpoint":
        primary = endpoint_out_port(node, emitted=out)[0]
    elif node.type == "render3d":
        primary = "video" if "video" in out else "image"
    if out.get(primary) is None:
        return
    yield primary, "", 1
    if node.type == "sprite-stack-render" and out.get("video"):
        yield "video", "_video", None
    if node.type == "vframes":
        frame = 2
        while f"frame{frame}" in out:
            yield f"frame{frame}", f"_frame{frame}", frame
            frame += 1


def _save_step(out_dir, label, value, used):
    # Download only once, keeping large files on disk. For hosted media
    # the response may be our first indication of the correct extension.
    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        part = os.path.join(tmp, "result")
        if isinstance(value, MediaRef):
            value.save(part)
            ext = value.suggested_extension()
        else:
            with open(part, "wb") as text:
                text.write(str(value).encode("utf-8"))
            ext = "txt"
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", label)
        return place_file(part, out_dir, safe, ext, used)


def place_file(part, out_dir, stem, ext, used, avoid=()):
    """Move the finished download ``part`` into ``out_dir`` as ``stem.ext``.

    Never replaces a file: an earlier run's output may have been paid for. A
    taken name gets the next number (``Image_2.png``, ``Image_3.png``), as the
    JavaScript CLI does. Names in ``used`` (this run's, compared without case)
    are skipped, and so are the numbered names in ``avoid`` (other outputs'
    preferred names). Each name is claimed with an exclusive create, so two
    runs saving into one folder at once cannot take the same file.
    """
    index = 1
    while True:
        filename = (stem if index == 1 else f"{stem}_{index}") + "." + ext
        numbered = index > 1
        index += 1
        if filename.lower() in used or (numbered and filename.lower() in avoid):
            continue
        path = os.path.join(out_dir, filename)
        try:
            with open(path, "xb"):
                pass
        except FileExistsError:
            continue
        try:
            os.replace(part, path)
        except OSError:
            os.unlink(path)
            raise
        used.add(filename.lower())
        return path


def save_steps(steps, result, outputs, out_dir, saved, frames, errors):
    paths = {}
    finals = {o.node_id: o.key for o in outputs}
    used = {os.path.basename(p).lower() for p in saved.values() if p}
    for group in frames.values():
        used.update(os.path.basename(p).lower() for p in group if p)
    for node in steps:
        run = result.nodes.get(node.id)
        key = finals.get(node.id)
        for port, suffix, frame in _ports(node, run):
            value = run.out[port]
            if key is not None and isinstance(value, MediaRef):
                # Also reuse failed saves. Do not retry or download twice.
                if frame is None:
                    path = saved.get((node.id, "video"))
                elif frame == 1:
                    path = saved.get(key)
                else:
                    group = frames.get(key, [])
                    path = group[frame - 1] if len(group) >= frame else None
            else:
                label = "step-" + node.id[:80] + suffix
                try:
                    path = _save_step(out_dir, label, value, used)
                except (NanoodleError, OSError, ValueError) as error:
                    errors.append({"node_id": node.id, "name": node.id, "code": "output-save-failed",
                                   "message": "could not save output %r — %s" % (label, error)})
                    path = None
            paths.setdefault(node.id, {})[port] = path
    return paths
