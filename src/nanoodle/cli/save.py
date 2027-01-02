"""Write a run's results to disk. A result that cannot be written stays in the report: it may
have been paid for."""

import os
import queue
import re
import stat
import tempfile
import threading

from .. import MediaRef, NanoodleError
from ..fields import wired_text
from ..graph import GAME_NETWORKS, outputs_of
from ..media import is_data_url
from ..requirements import UPLOAD_FIELDS
from ..result import main_port

DEFAULT_OUT = "noodle-out"
# Of a file name taken from a name in the graph: systems refuse names over 255 bytes, and a suffix
# such as _2 and the extension come after this. Only ASCII is kept, so 180 bytes are never reached.
_MAX_STEM = 100
_WINDOWS_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$)", re.I)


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
        if not node or not outputs_of(node):
            raise NanoodleError("--save-step: no step with output for ID %r. Check Nodes in inspect." % key,
                                code="invalid-input")
        steps.append(node)
    return steps


def results_of(node, run):
    """(port, value) of everything a step returned, its main result first. The rules are in SPEC-report
    "All results of a step". What a port holds as data is given as JSON text."""
    out = run.out if run and run.status in ("done", "gated") else None
    main = main_port(node, out) if out else None
    if not out or out.get(main) is None:
        return
    yield main, out[main]
    if node.type == "split":
        yield from ((port, out[port]) for port, _kind in outputs_of(node)[1:])
        return
    # Except for pick, the picture of a Decide step is only the one that it was asked about.
    asked = node.type == "decide" and out["decision"]["mode"] != "pick"
    for port, value in out.items():
        if isinstance(value, MediaRef) and port != main and not (asked and port == "image"):
            yield port, value
    others = list(out.get("images") or [])
    if out[main] in others:
        others.remove(out[main])
    for number, value in enumerate(others, 2):
        yield "image%d" % number, value
    # Living Worlds.map is data. Game.map was already yielded as a picture.
    for port in ("text", "guide", "layout", "layers", "assets", "decision", "controls", "cues", "map", "plan", "report"):
        if port != main and out.get(port) and not isinstance(out[port], MediaRef):
            yield port, wired_text(out[port])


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
    """A name as a file name: no sign a system refuses, not a Windows device, not too long."""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", name)
    return ("_" + stem if _WINDOWS_DEVICE.match(stem) else stem)[:_MAX_STEM]


def _suffix(port):
    """What the file of another output has after the name of its step. The author of a Split text step chose the name
    of the port."""
    return "_" + re.sub(r"[^A-Za-z0-9._-]+", "_", port)[:_MAX_STEM]


def _text_ending(node, port, position):
    """json for what a port holds as data, else txt."""
    if node.type == "artdirector" and port == "plan" or node.type in (*GAME_NETWORKS, "trainnet") and port == "network":
        return "json"
    return "json" if position and node.type != "split" and port not in ("text", "guide", "report") else "txt"


def _in_time(work, seconds_left):
    """``work()``, on a thread of its own, for as long as ``seconds_left()`` is not 0 or less
    (None: no limit). A download that hangs cannot be stopped, only left behind."""
    done = queue.Queue()

    def run():
        try:
            done.put((work(), None))
        except BaseException as error:   # noqa: BLE001 - raised below
            done.put((None, error))

    threading.Thread(target=run, daemon=True).start()
    while True:
        left = seconds_left()
        try:
            result, error = done.get(timeout=0.1 if left is None else max(0.0, min(0.1, left)))
        except queue.Empty:
            if left is not None and left <= 0:
                raise NanoodleError("interrupted before the download finished", code="download") from None
            continue
        if error is not None:
            raise error
        return result


def _file_text(text):
    """Text as UTF-8. Half a surrogate pair has no UTF-8 form and becomes the replacement character."""
    return str(text).encode("utf-16", "surrogatepass").decode("utf-16", "replace").encode("utf-8")


class ResultSaver(object):
    """Saves results under one folder and remembers what became of each.

    An interruption can end it early. What it holds then is still right: a
    result without a path has not been saved.
    """

    def __init__(self, wf, result, out_dir, seconds_left=lambda: None):
        self.wf = wf
        self.seconds_left = seconds_left    # for hosted results, None for no limit
        self.result = result
        self.out_dir = out_dir      # None: list the results, write nothing
        self.outputs = {}           # output key -> path
        self.frame_files = {}       # output key -> a path or None per frame
        self.extras = {}            # node id -> {port: (value, path or None)} beside an output
        self.step_files = {}        # node id -> {port: path or None}
        self.errors = []
        self._paths = {}            # (node id, port) -> path or None: never download one twice
        self._used = set()
        self.files = []             # (output, port, filename suffix, value): the media of the output steps
        for output in wf.outputs:
            for position, (port, value) in enumerate(results_of(wf.graph.node(output.node_id),
                                                                result.nodes.get(output.node_id))):
                if position and output.type != "vframes":
                    self.extras.setdefault(output.node_id, {})[port] = (value, None)
                if isinstance(value, MediaRef):
                    self.files.append((output, port, _suffix(port) if position else "", value))
        # The main results come first, so that the others cannot take the file name of one.
        self.files.sort(key=lambda file: file[2] != "")

    def lost(self, node_id, port):
        """Whether saving it was tried and failed. Its link or text is in ``errors`` then."""
        return self._paths.get((node_id, port), "") is None

    def save_outputs(self):
        if self.out_dir is None:
            return
        framed = {output.key for output, _port, suffix, _value in self.files if suffix and output.type == "vframes"}
        reserved = {f"{_safe(output.key)}{suffix}.{value.suggested_extension()}".lower()
                    for output, _port, suffix, value in self.files}
        for output, port, suffix, value in self.files:
            path = self._save(output.node_id, output.key, output.key, suffix, value, reserved)
            self._paths[output.node_id, port] = path
            if not suffix:
                self.outputs[output.key] = path
            if output.key in framed:
                self.frame_files.setdefault(output.key, []).append(path)
            elif suffix:
                self.extras[output.node_id][port] = (value, path)

    def save_steps(self, steps):
        for node in steps:
            for position, (port, value) in enumerate(results_of(node, self.result.nodes.get(node.id))):
                if node.type in UPLOAD_FIELDS and value == "":
                    self._paths[node.id, port] = ""     # an optional file that was left out
                if (node.id, port) not in self._paths:
                    self._paths[node.id, port] = self._save(node.id, node.id, "step-" + node.id,
                                                            _suffix(port) if position else "", value,
                                                            ending=_text_ending(node, port, position))
                self.step_files.setdefault(node.id, {})[port] = self._paths[node.id, port]

    def _save(self, node_id, name, label, suffix, value, avoid=(), ending="txt"):
        """Fetch first, then name the file: hosted media may reveal its type only in the response. ``ending`` is that
        of a text."""
        media = isinstance(value, MediaRef)
        try:
            os.makedirs(self.out_dir, exist_ok=True)
            # A download that was left behind can still write a file while the folder is removed.
            with tempfile.TemporaryDirectory(dir=self.out_dir, ignore_cleanup_errors=True) as temp:
                part = os.path.join(temp, "result")
                if media and is_data_url(value.url):
                    value.save(part)
                elif media:
                    _in_time(lambda: value.save(part), self.seconds_left)
                else:
                    with open(part, "wb") as text:
                        text.write(_file_text(value))
                ext = value.suggested_extension() if media else ending
                return place_file(part, self.out_dir, _safe(label) + suffix, ext, self._used, avoid)
        except (NanoodleError, OSError, ValueError) as error:
            # The link can be signed, so it goes into the report and not into the message, which ends up in logs.
            self.errors.append({"node_id": node_id, "name": name, "code": "output-save-failed",
                                "message": "could not save output %r — %s" % (label + suffix, error),
                                **({"url": value.url} if media else {"text": str(value)})})
            return None
