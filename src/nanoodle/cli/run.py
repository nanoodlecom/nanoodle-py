"""nanoodle run: load, check, run, save, and with --json always one report on stdout."""

import signal
import sys
import threading

from .. import MediaRef, NanoodleError, NodeRun, RunError, RunResult
from ..graph import output_ports
from .load import load_workflow
from .report import cli_message, print_json, refused_report, run_report
from .save import DEFAULT_OUT, ResultSaver, check_out_dir, select_steps
from .values import read_inputs, read_settings


class _Interrupts(object):
    """What Ctrl-C and SIGTERM do, which depends on ``phase``:

    - RAISE: KeyboardInterrupt ends what is going on at once.
    - RUN: the first one asks the run to stop. A job NanoGPT already accepted goes on there and
      is billed, so its id, the cost and the finished outputs must still be reported. The second
      one raises.
    - HOLD: it is only noted. The run is over and the report is all that is left to do.
    """

    RAISE, RUN, HOLD = range(3)

    def __init__(self):
        self.stop_run = threading.Event()
        self.phase = self.RAISE
        self.source = None       # "Ctrl-C" or "SIGTERM" once one arrived
        self._before = {}

    def _arrived(self, signum, _frame):
        first = self.source is None
        self.source = self.source or ("SIGTERM" if signum == signal.SIGTERM else "Ctrl-C")
        if self.phase == self.RUN and first:
            self.stop_run.set()
        elif self.phase != self.HOLD:
            raise KeyboardInterrupt

    def error(self):
        return NanoodleError("interrupted (%s) — steps already sent may still be billed and may still finish on "
                             "NanoGPT's side" % (self.source or "Ctrl-C"), code="cancelled")

    def __enter__(self):
        if threading.current_thread() is threading.main_thread():     # the only one that may set handlers
            for signum in (signal.SIGINT, signal.SIGTERM):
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
        return "skipped — its branch was not chosen"
    return "skipped after failing — %s" % event["error"]


_LINES = {
    "node-start": lambda e: "▶ %s (%s)" % (e["name"], e["node_id"]),
    "node-done": lambda e: "✓ %s — %d ms" % (e["name"], e.get("ms") or 0),
    "node-error": lambda e: "✗ %s — %s" % (e["name"], e.get("error")),
    "node-gated": lambda e: "⛔ %s (%s) gated: %s" % (e["name"], e["node_id"], e["message"]),
    "node-skipped": lambda e: "⤼ %s (%s) %s" % (e["name"], e["node_id"], _skipped(e)),
    # e.g. a fixed-batch model billed for 4 images and the node keeps 1
    "node-note": lambda e: "⚠ %s — %s" % (e["name"], e["message"]),
    "prompt-trimmed": lambda e: "✂ %s — prompt trimmed %d → %d characters (cap %d)" % (
        e["name"], e["from"], e["to"], e["cap"]),
    "node-run-id": lambda e: "⧗ %s (%s) — job %s submitted" % (e["name"], e["node_id"], e["run_id"]),
    "poll": lambda e: "⧗ %s — %s after %d s" % (e["name"], str(e["status"]).lower(), e["elapsed_ms"] / 1000),
}


class _Progress(object):
    """One stderr line per event worth telling a person about."""

    def __init__(self, quiet):
        self.quiet = quiet
        self._lock = threading.Lock()      # steps finish on threads; their lines must not mix
        self._status = {}                  # node id -> last job status shown
        self._seen = {}                    # node id -> job id or None, of every step that began

    def result(self):
        """What is known of an interrupted run that could not report itself, None when no step
        began: something may have been billed, and these jobs may still finish."""
        nodes = {}
        for node_id, run_id in list(self._seen.items()):
            run = nodes[node_id] = NodeRun()
            run.status, run.run_id = "error", run_id
            run.error, run.code = "interrupted before its result was known", "cancelled"
        return RunResult({}, nodes, [], cost_usd=0.0, cost_exact=False, remaining_balance=None) if nodes else None

    def __call__(self, event):
        kind = event["type"]
        if "node_id" in event:
            self._seen[event["node_id"]] = event.get("run_id") or self._seen.get(event["node_id"])
        # A job's id is the only way to find it again should this process die, so it is always shown.
        if kind not in _LINES or (self.quiet and kind != "node-run-id"):
            return
        with self._lock:
            if kind == "poll":
                if not event.get("status") or self._status.get(event["node_id"]) == event["status"]:
                    return
                self._status[event["node_id"]] = event["status"]
            sys.stderr.write(_LINES[kind](event) + "\n")
            sys.stderr.flush()


# ---- text output -----------------------------------------------------------------

def _shown_media(value, path):
    if path:
        return path
    if value.url[:5].lower() == "data:":
        return "(not saved — inline %s)" % (value.mime or "media")
    return value.url      # whole: a cut link cannot be opened


def _print_text(wf, result, saved):
    for output in wf.outputs:
        key, value = output.key, result.outputs.get(output.key)
        if isinstance(value, MediaRef):
            print("%s: %s" % (key, _shown_media(value, saved.outputs.get(key))))
            for number, path in enumerate(saved.frame_files.get(key, [])[1:], 2):
                if path:
                    print("%s_frame%d: %s" % (key, number, path))
        elif value is not None:
            print("%s:\n%s" % (key, value))
        elif key.strip().lower() in result._gated_outputs:
            print("%s: (skipped — the gate %r answered no)" % (key, result._gated_outputs[key.strip().lower()]))
        else:
            print("%s: (no result)" % key)
    for node_id, ports in saved.extras.items():
        for port, (_value, path) in ports.items():
            if path:
                print("%s.%s: %s" % (node_id, port, path))
    for node_id, ports in saved.step_files.items():
        for port, path in ports.items():
            if path:
                print("%s.%s: %s" % (node_id, port, path))


def _print_cost(result):
    usd = result.cost_usd or 0.0
    # sub-cent calls (a ⚖️ Decide answer is ~$0.000002) must not print as $0.0000
    amount = "%.4f" % usd if usd == 0 or usd >= 0.0001 else ("%.8f" % usd).rstrip("0")
    line = "cost: %s$%s" % ("" if result.cost_exact else "~", amount)
    if result.remaining_balance is not None:
        line += " · balance: $%s" % result.remaining_balance
    print(line, file=sys.stderr)


def _print_job_notes(result):
    """Name the NanoGPT job of every async step that stopped after its paid submit."""
    for node_id, run in result.nodes.items():
        if run.status == "error" and run.run_id is not None:
            print("note: step %s started NanoGPT job %s before it stopped — the job may still "
                  "finish and bill" % (node_id, run.run_id), file=sys.stderr)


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
        return wf.run(inputs, settings, timeout=args.timeout, on_progress=progress,
                      cancel=interrupts.stop_run, max_concurrency=args.max_concurrency,
                      timeout_ms=args.timeout_ms), None
    except RunError as error:
        return error.result, error
    except KeyboardInterrupt as error:      # a second Ctrl-C did not wait for the steps to stop
        result = getattr(error, "result", None) or progress.result()
        if result is None:      # stopped before the first step
            raise
        return result, interrupts.error()
    finally:
        interrupts.phase = interrupts.HOLD


def _save(saved, steps, interrupts):
    try:
        interrupts.phase = interrupts.RAISE
        saved.save_outputs()
        saved.save_steps(steps)
    except KeyboardInterrupt:
        print("not everything was saved: interrupted", file=sys.stderr)
    finally:
        interrupts.phase = interrupts.HOLD


def run_command(args):
    wf, default_out = None, not args.out
    with _Interrupts() as interrupts:
        try:
            wf = load_workflow(args)
            # A graph recovered from a damaged link, a media path that could not be
            # used, or a wire that was dropped changes what the run sends.
            for warning in wf.warnings:
                print("warning: %s" % warning, file=sys.stderr)
            inputs, settings, steps = _prepare(args, wf)
            result, failure = _execute(args, wf, inputs, settings, interrupts)
        except (NanoodleError, KeyboardInterrupt) as error:
            # Refused before any step ran: there is no RunResult.
            stopped = isinstance(error, KeyboardInterrupt)
            error = interrupts.error() if stopped else error
            if args.json:
                print_json(refused_report(error, wf))
            print("error: %s" % cli_message(error), file=sys.stderr)
            return 130 if stopped else 1

        saved = ResultSaver(wf, result, args.out or None)
        if default_out and args.out and any(isinstance(value, MediaRef) for value in result.outputs.values()):
            print("saving media under ./%s (choose another folder with --out DIR)" % args.out, file=sys.stderr)
        _save(saved, steps, interrupts)
        if interrupts.source and (failure is None or failure.code == "cancelled"):
            failure = interrupts.error()
        if failure is None and saved.errors:
            failure = NanoodleError(saved.errors[0]["message"], code="output-save-failed")

        if args.json:
            print_json(run_report(wf, result, saved, failure))
        else:
            _print_text(wf, result, saved)
            _print_cost(result)
        for error in saved.errors:
            print("error: %s" % error["message"], file=sys.stderr)
        if interrupts.source:
            print("error: %s" % interrupts.error(), file=sys.stderr)
        elif isinstance(failure, RunError):
            print("run failed: %s" % failure, file=sys.stderr)
        _print_job_notes(result)
        return 130 if interrupts.source else 1 if failure else 0
