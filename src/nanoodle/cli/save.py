"""Write a run's results to disk. A result that cannot be written stays in the report: it may
have been paid for."""

import os
import re
import stat
import tempfile

from .. import MediaRef, NanoodleError
from ..result import main_port

DEFAULT_OUT = "noodle-out"
# Characters of a file name taken from a name in the graph: systems refuse names over 255 bytes.
_MAX_STEM = 80


def check_out_dir(out_dir):
    """Refuse a folder that cannot be used while the run is still free. Creates nothing."""
    at = os.path.abspath(out_dir)
    try:
        while True:
            try:
                mode = os.stat(at).st_mode
                break
            except FileNotFoundError:   # it will be made inside its parent
                if os.path.islink(at) or os.path.dirname(at) == at:
                    raise
                at = os.path.dirname(at)
        if not stat.S_ISDIR(mode):
            raise NotADirectoryError("%s is not a folder" % at)
        if not os.access(at, os.W_OK | os.X_OK):
            raise PermissionError("no write access to %s" % at)
    except (OSError, ValueError) as error:
        raise NanoodleError("cannot save outputs under %r — %s" % (out_dir, error),
                            code="output-save-failed") from error


def select_steps(graph, ids):
    steps = []
    for key in dict.fromkeys(ids or []):
        node = graph.nodes.get(key)
        if not node or not node.spec().get("outputs"):
            raise NanoodleError("--save-step: no step with output for ID %r. Check Nodes in inspect." % key,
                                code="invalid-input")
        steps.append(node)
    return steps


def results_of(node, run):
    """(port, filename suffix, value) of what a step leaves behind: its primary output first,
    then the other extracted frames or a sprite's video. Wires and settings can change the ports."""
    if not run or run.status not in ("done", "gated") or not run.out:
        return
    out = run.out
    primary = main_port(node, out)
    if out.get(primary) is None:
        return
    yield primary, "", out[primary]
    if node.type == "sprite-stack-render" and out.get("video"):
        yield "video", "_video", out["video"]
    if node.type == "vframes":
        frame = 2
        while f"frame{frame}" in out:
            yield f"frame{frame}", f"_frame{frame}", out[f"frame{frame}"]
            frame += 1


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


def _safe(name):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)


def _file_text(text):
    """Text as UTF-8. Half a surrogate pair has no UTF-8 form and becomes the replacement character."""
    return str(text).encode("utf-16", "surrogatepass").decode("utf-16", "replace").encode("utf-8")


def _known_extension(value):
    """The extension of a media value, or None when only its download can tell."""
    try:
        ext = value.suggested_extension()
    except (NanoodleError, OSError, ValueError):
        return None      # saving it reports the reason
    return None if ext == "bin" and not value.mime else ext


class ResultSaver(object):
    """Saves results under one folder and remembers what became of each.

    An interruption can end it early. What it holds then is still right: a
    result without a path has not been saved.
    """

    def __init__(self, wf, result, out_dir):
        self.wf = wf
        self.result = result
        self.out_dir = out_dir      # None: list the results, write nothing
        self.outputs = {}           # output key -> path
        self.frame_files = {}       # output key -> a path or None per frame
        self.extras = {}            # node id -> {port: (value, path)} for a sprite's video
        self.step_files = {}        # node id -> {port: path or None}
        self.errors = []
        self._paths = {}            # (node id, port) -> path or None: never download one twice
        self._used = set()

    def save_outputs(self):
        wanted = []                 # (is secondary, output, port, filename stem, value)
        for output in self.wf.outputs:
            node = self.wf.graph.node(output.node_id)
            stem = _safe(output.key).strip("_")[:_MAX_STEM] or "output"
            results = list(results_of(node, self.result.nodes.get(node.id)))
            if not results or not isinstance(results[0][2], MediaRef):
                continue
            for position, (port, suffix, value) in enumerate(results):
                wanted.append((position > 0, output, port, stem + suffix, value))
                if suffix == "_video":
                    self.extras[node.id] = {port: (value, None)}
        if self.out_dir is None:
            return
        # Secondary files come last, so they cannot take the name another output prefers.
        wanted.sort(key=lambda item: item[0])
        extensions = [_known_extension(value) for *_, value in wanted]
        reserved = {f"{stem}.{ext}".lower() for (*_, stem, _value), ext in zip(wanted, extensions) if ext}
        framed = {output.key for secondary, output, *_ in wanted if secondary and output.type == "vframes"}
        for (secondary, output, port, stem, value), ext in zip(wanted, extensions):
            path = self._save(output.node_id, output.key, output.key, stem, value, ext, reserved)
            self._paths[output.node_id, port] = path
            if not secondary:
                self.outputs[output.key] = path
            if output.key in framed:
                self.frame_files.setdefault(output.key, []).append(path)
            elif secondary:
                self.extras[output.node_id] = {port: (value, path)}

    def save_steps(self, steps):
        for node in steps:
            for port, suffix, value in results_of(node, self.result.nodes.get(node.id)):
                if (node.id, port) not in self._paths:
                    label = "step-" + node.id[:_MAX_STEM] + suffix
                    ext = _known_extension(value) if isinstance(value, MediaRef) else "txt"
                    self._paths[node.id, port] = self._save(node.id, node.id, label, _safe(label), value, ext)
                self.step_files.setdefault(node.id, {})[port] = self._paths[node.id, port]

    def _save(self, node_id, name, label, stem, value, ext, avoid=()):
        """Fetch first, then name the file: hosted media may reveal its type only in the response."""
        media = isinstance(value, MediaRef)
        try:
            os.makedirs(self.out_dir, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.out_dir) as temp:
                part = os.path.join(temp, "result")
                if media:
                    value.save(part)
                else:
                    with open(part, "wb") as text:
                        text.write(_file_text(value))
                return place_file(part, self.out_dir, stem, ext or value.suggested_extension(), self._used, avoid)
        except (NanoodleError, OSError, ValueError) as error:
            # The link can be signed, so it goes into the report and not into the message, which ends up in logs.
            self.errors.append({"node_id": node_id, "name": name, "code": "output-save-failed",
                                "message": "could not save output %r — %s" % (label, error),
                                **({"url": value.url} if media else {"text": str(value)})})
            return None
