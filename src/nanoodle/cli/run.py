"""nanoodle run: load, check, run, save, and with --json always one report on stdout."""

import os
import signal
import threading
import time
import warnings

from .. import MediaRef, NanoodleError, RunError
from ..errors import LoadWarning
from ..fields import round_half_up
from ..graph import output_ports
from ..parts_folder import PartsFolder
from ..unset import folded
from .load import load_workflow
from .report import cli_message, print_json, put, refused_report, run_report, say
from .save import DEFAULT_OUT, ResultSaver, check_out_dir, select_steps
from .values import read_inputs, read_settings


# After an interruption hosted results get this long to be saved.
_SAVE_GRACE_S = 5.0
# How often a line says how far a model is that writes a program.
_LIVE_EVERY_S = 15.0


class _Interrupts(object):
    """What Ctrl-C and the signals that ask a program to end do, which depends on ``phase``:

    - RAISE: KeyboardInterrupt ends what is going on at once.
    - RUN: the first one asks the run to stop. A job NanoGPT already accepted goes on there and
      is billed, so its id, the cost and the finished outputs must still be reported. The second
      one raises, once: a run that is making its report must be able to finish that.
    - SAVE: the first one limits how long hosted results may still take. The second one raises.
    - HOLD: it is only noted. The run is over and the report is all that is left to do.
    """

    RAISE, RUN, SAVE, HOLD = range(4)

    def __init__(self):
        self.stop_run = threading.Event()
        self.phase = self.RAISE
        self.source = None       # "Ctrl-C" or the signal's name once one arrived
        self.since = None        # when it arrived, or when saving began if that was later
        self.is_urgent = False   # a second one arrived
        self._before = {}

    def _arrived(self, signum, _frame):
        first = self.source is None
        if first:
            self.source = "Ctrl-C" if signum == signal.SIGINT else signal.Signals(signum).name
            self.since = time.monotonic()
        if self.phase == self.HOLD or (first and self.phase == self.SAVE):
            return
        if first and self.phase == self.RUN:
            self.stop_run.set()
            return
        if self.phase != self.RAISE:
            self.phase, self.is_urgent = self.HOLD, True
        raise KeyboardInterrupt

    def start_saving(self):
        if self.since is not None:
            self.since = time.monotonic()
        self.phase = self.SAVE

    def seconds_left(self):
        return None if self.since is None else self.since + _SAVE_GRACE_S - time.monotonic()

    def error(self):
        return NanoodleError("interrupted (%s) — steps already sent may still be billed and may still finish on "
                             "NanoGPT's side" % (self.source or "Ctrl-C"), code="cancelled")

    def __enter__(self):
        if threading.current_thread() is threading.main_thread():     # the only one that may set handlers
            for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT"):     # Windows has the first two
                signum = getattr(signal, name, None)
                # nohup ignores a hangup, and a run started with it is meant to go on.
                if signum is None or (name == "SIGHUP" and signal.getsignal(signum) == signal.SIG_IGN):
                    continue
                self._before[signum] = signal.signal(signum, self._arrived)
        return self

    def __exit__(self, *_exc):
        for signum, handler in self._before.items():
            signal.signal(signum, handler if handler is not None else signal.SIG_DFL)


# ---- progress --------------------------------------------------------------------

def _skipped(event):
    if event["reason"] == "gated":
        return "skipped — gate %s said no" % event["gated_by"]
    if event["reason"] == "branch":
        return "skipped — %s" % ("“run only if” said no" if event.get("by_run_if") else "its branch was not chosen")
    return "skipped after failing — %s" % event["error"]


_LINES = {
    "node-start": lambda e: "▶ %s (%s)" % (e["name"], e["node_id"]),
    "node-done": lambda e: "✓ %s — %d ms" % (e["name"], e.get("ms") or 0),
    "node-error": lambda e: "✗ %s — %s" % (e["name"], e.get("error")),
    "node-gated": lambda e: "⛔ %s (%s) gated: %s" % (e["name"], e["node_id"], e["message"]),
    "node-skipped": lambda e: "⤼ %s (%s) %s" % (e["name"], e["node_id"], _skipped(e)),
    # e.g. a fixed-batch model billed for 4 images and the node keeps 1. One with … only says what is being done.
    "node-note": lambda e: "%s %s — %s" % ("·" if "…" in e["message"] else "⚠", e["name"], e["message"]),
    "node-live": lambda e: "· %s — %s (%d s%s)" % (
        e["name"], "the model is thinking" if e.get("lines") is None else "%d lines written" % e["lines"], e["seconds"],
        ", usually %d to %d min" % tuple(max(1, round_half_up(s / 60)) for s in e["usual"]) if e.get("usual") else ""),
    "prompt-trimmed": lambda e: "✂ %s — prompt trimmed %d → %d characters (cap %d)" % (
        e["name"], e["from"], e["to"], e["cap"]),
    "node-run-id": lambda e: "⧗ %s (%s) — job %s submitted" % (e["name"], e["node_id"], e["run_id"]),
    "poll": lambda e: "⧗ %s — %s after %d s" % (e["name"], str(e["status"]).lower(), e["elapsed_ms"] / 1000),
}


class _Progress(object):
    """One stderr line per event worth telling a person about."""

    def __init__(self, quiet):
        self.quiet = quiet
        self.started = False               # did any step begin
        self._lock = threading.Lock()      # steps finish on threads; their lines must not mix
        self._status = {}                  # node id -> last job status shown
        self._begun = {}                   # node id -> when it began
        self._told = {}                    # node id -> when the last line about its program was

    def __call__(self, event):
        kind = event["type"]
        self.started = True
        # A job's id is the only way to find it again should this process die, so it is always shown.
        if kind not in _LINES or (self.quiet and kind != "node-run-id"):
            return
        with self._lock:
            now = time.monotonic()
            if kind == "node-start":
                self._begun[event["node_id"]] = now
            if kind == "node-live":
                begun = self._begun.setdefault(event["node_id"], now)
                if (event.get("lines") is None and event.get("thinking") is None) or (
                        now - self._told.get(event["node_id"], begun) < _LIVE_EVERY_S):
                    return
                self._told[event["node_id"]] = now
                event = {**event, "seconds": round_half_up(now - begun)}
            if kind == "poll":
                if not event.get("status") or self._status.get(event["node_id"]) == event["status"]:
                    return
                self._status[event["node_id"]] = event["status"]
            say(_LINES[kind](event))


# ---- text output -----------------------------------------------------------------

def _shown_media(value, path):
    if path:
        return path
    if value.url[:5].lower() == "data:":
        return "(not saved — inline %s)" % (value.mime or "media")
    return value.url      # whole: a cut link cannot be opened


def _text_report(wf, result, saved):
    lines = []
    for output in wf.outputs:
        key, value = output.key, result.outputs.get(output.key)
        if isinstance(value, MediaRef):
            lines.append("%s: %s" % (key, _shown_media(value, saved.outputs.get(key))))
            for number, path in enumerate(saved.frame_files.get(key, [])[1:], 2):
                if path:
                    lines.append("%s_frame%d: %s" % (key, number, path))
        elif value is not None:
            side = " " + result.nodes[output.node_id].out["decision"]["branch"] if output.type == "compare" else ""
            lines.append("%s%s:\n%s" % (key, side, value))
        elif folded(key) in result._gated_outputs:
            lines.append("%s: (skipped — the gate %r answered no)" % (key, result._gated_outputs[folded(key)]))
        else:
            lines.append("%s: (no result)" % key)
    for node_id, ports in saved.extras.items():
        for port, (value, path) in ports.items():
            shown = _shown_media(value, path) if isinstance(value, MediaRef) else value
            lines.append("%s.%s: %s" % (node_id, port, shown))
    for node_id, ports in saved.step_files.items():
        for port, path in ports.items():
            if path:
                lines.append("%s.%s: %s" % (node_id, port, path))
    return "".join(line + "\n" for line in lines)


def _print_cost(result):
    usd = result.cost_usd or 0.0
    # sub-cent calls (a ⚖️ Decide answer is ~$0.000002) must not print as $0.0000
    amount = "%.4f" % usd if usd == 0 or usd >= 0.0001 else ("%.8f" % usd).rstrip("0")
    line = "cost: %s$%s" % ("" if result.cost_exact else "~", amount)
    if result.remaining_balance is not None:
        line += " · balance: $%s" % result.remaining_balance
    say(line)


def _print_job_notes(result):
    """Name the NanoGPT job of every async step that stopped after its paid submit."""
    for node_id, run in result.nodes.items():
        if run.status == "error" and run.run_id is not None:
            say("note: step %s started NanoGPT job %s before it stopped — the job may still "
                "finish and bill" % (node_id, run.run_id))


# ---- the command -----------------------------------------------------------------

def _prepare(args, wf):
    """The caller's values and the steps to keep. Refuses a folder that could not take the results."""
    values = read_inputs(wf, args.input), read_settings(wf, args.set)
    steps = select_steps(wf.graph, args.save_step)
    media = any(kind != "text" for o in wf.outputs for _, kind in output_ports(o.type, o.ports))
    if steps or (media and not args.json):
        # Without --out the text output can only show a link, and an inline picture has none.
        # --json returns the whole URL in the report instead.
        args.out = args.out or DEFAULT_OUT
    if args.out:
        check_out_dir(args.out)
    return (*values, steps)


def _execute(args, wf, inputs, settings, interrupts):
    """(the RunResult, the error that made the run fail or None)."""
    progress = _Progress(quiet=args.json)
    interrupts.phase = interrupts.RUN
    try:
        with warnings.catch_warnings():     # those are for programs: here a line or the report says the same
            warnings.simplefilter("ignore", RuntimeWarning)
            return wf.run(inputs, settings, timeout=args.timeout, on_progress=progress,
                          cancel=interrupts.stop_run, max_concurrency=args.max_concurrency,
                          timeout_ms=args.timeout_ms), None
    except RunError as error:
        return error.result, error
    except KeyboardInterrupt as error:      # a second Ctrl-C did not wait for the steps to stop
        result = getattr(error, "result", None)
        if result is None:      # stopped before the first step, or nothing certain can be said
            error.started = progress.started
            raise
        return result, interrupts.error()
    finally:
        interrupts.phase = interrupts.HOLD


def _save(saved, steps, interrupts):
    try:
        interrupts.start_saving()
        saved.save_outputs()
        saved.save_steps(steps)
    except KeyboardInterrupt:
        say("not everything was saved: interrupted")
    finally:
        interrupts.phase = interrupts.HOLD


def _wait_for_parts(parts, interrupts):
    """Wait for paid answers that are still on their way, before the program ends. False when that is interrupted."""
    if interrupts.is_urgent:
        parts.give_up()
    if not parts.sending or interrupts.is_urgent:
        return True
    say("Waiting up to 2 minutes for the answer to a part that may be paid for. Press Ctrl-C to quit now.")
    interrupts.phase = interrupts.RAISE
    try:
        parts.wait()
        return True
    except KeyboardInterrupt:
        return False


def run_command(args):
    wf, default_out = None, not args.out
    folder = os.path.join(args.out or DEFAULT_OUT, "unfinished-parts")
    parts = PartsFolder(folder, lambda error: say(
        "warning: the paid parts of this step cannot be kept in %s: %s" % (folder, error)))
    with _Interrupts() as interrupts:
        try:
            wf = load_workflow(args, parts)
            # A graph recovered from a damaged link, a media path that could not be
            # used, or a wire that was dropped changes what the run sends.
            for warning in wf.warnings:
                say("warning: %s" % warning)
            inputs, settings, steps = _prepare(args, wf)
            result, failure = _execute(args, wf, inputs, settings, interrupts)
        except (NanoodleError, KeyboardInterrupt) as caught:
            # Refused before any step ran: there is no RunResult.
            # Ctrl-C also ends the programs that a check has started, which then looks like a missing one.
            stopped = isinstance(caught, KeyboardInterrupt) or interrupts.source is not None
            error = interrupts.error() if stopped else caught
            if args.json and not getattr(caught, "started", False):     # it would say that nothing was billed
                print_json(refused_report(error, wf))
            say("error: %s" % cli_message(error))
            return 130 if stopped else 1

        saved = ResultSaver(wf, result, args.out or None, interrupts.seconds_left)
        if default_out and args.out and saved.files:
            say("saving media under ./%s (choose another folder with --out DIR)" % args.out)
        _save(saved, steps, interrupts)
        if interrupts.source and (failure is None or failure.code == "cancelled"):
            failure = interrupts.error()
        if failure is None and saved.errors:
            failure = NanoodleError(saved.errors[0]["message"], code="output-save-failed")

        kept = [LoadWarning("the parts that are paid for are kept in %s — run the same command again, with the same --out, "
                            "and only the missing parts are sent" % folder, "parts-kept")
                ] if parts.left and not parts.failure else []
        for warning in kept:
            say("warning: %s" % warning)
        if args.json:
            arrived = print_json(run_report(wf, result, saved, failure, kept))
        else:
            arrived = put(_text_report(wf, result, saved))
            _print_cost(result)
        if not arrived:
            say("error: stdout is closed or full, so the result could not be printed")
        for error in saved.errors:
            say("error: %s" % error["message"])
        if interrupts.source:
            say("error: %s" % interrupts.error())
        elif isinstance(failure, RunError):
            say("run failed: %s" % failure)
        _print_job_notes(result)
        if not _wait_for_parts(parts, interrupts):
            return 130
        return 130 if interrupts.source else 1 if failure or not arrived else 0
