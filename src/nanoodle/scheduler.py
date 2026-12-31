"""The run scheduler: starts each step when what it depends on has settled.

One thread (the caller's) owns all scheduling state. Workers run single steps
and hand their outcome back through a queue, so a step that raises, is
interrupted or never returns can delay its own branch but not hang the run.
Every wire is looked at once, so the work grows with steps plus wires.
"""

import heapq
import math
import queue
import threading
import time
from concurrent.futures import Future, wait

from .atelier import check_design_sources
from .branches import answers_yes_no, is_run_if, plan_branches
from .decide import DecideGateClosed
from .engine import NodeCancelled, disclose as _disclose
from .errors import MediaProgramStopped, NanoodleError, RunError
from .fields import is_blank, wired_text
from .graph import (CHAT_MAKERS, NODE_TYPES, Node, display_name, ensure_wired_frames, is_field_wire, picture_number,
                    sources_of)
from .input_wires import competing_input_issues
from .inputs import stored_field, takes_text, wired_field
from .iodef import derive_outputs
from .media import as_url
from .missing_outputs import check_missing_files, check_still_render
from .model3d_request import is_mesh_link, move_views, wired_meshes
from .motion_director import check_motion_targets
from .picture_sets import picture_out
from .planned_settings import stored_settings
from .prompt_caps import learn_prompt_cap, with_fitted_prompt
from .quiet_wires import without_quiet_wires
from .result import NodeRun, RunResult, main_port
from .setting_kit import setting_kit
from .setting_ports import is_setting_port
from .steps import model_of
from .unset import folded, js_trim
from .wired_media import WiredMedia
from .wired_model import fit_wired_model
from .wired_settings import fill_wired_settings

# Steps in flight at once, the same in the three executors. They mostly wait for
# the provider, so this bounds open requests and local ffmpeg work, not CPU use.
DEFAULT_MAX_CONCURRENCY = 32
# Codes of steps that failed only because an earlier one did.
_FOLLOW_ON = ("upstream-failed", "inputs-skipped")
# How often a caller's cancel object is looked at while steps are running.
_CANCEL_POLL_S = 0.05
# A stopped local step ends its ffmpeg and removes its files within a moment, and one that buys parts says which of them
# are kept. Wait this long for it, so that nothing is left behind if the program exits right after the run.
_LOCAL_STOP_S = 2.0


class _DaemonPool(object):
    """A tiny thread pool whose workers are DAEMON threads.

    concurrent.futures.ThreadPoolExecutor is not usable here: its workers are
    non-daemon, and BOTH the concurrent.futures atexit hook and
    threading._shutdown() join every one of them at interpreter exit. A node the
    run deadline abandoned therefore holds the whole process for as long as it
    keeps working — the exact hang this module exists to remove. Deadline-aware
    poll loops shorten that window; only a daemon worker closes it.

    Money is the one thing a frozen daemon must not interrupt, so the wallet
    callback and the request a settled deposit paid for mark themselves
    money-critical and exit waits a bounded time for them (engine.EXIT_MONEY_GRACE).

    A thread is started only when no worker is idle, so a chain of steps runs on
    one thread. The scheduler decides how many steps run at once. The surface is
    only what it uses: submit() -> concurrent.futures.Future, and shutdown(wait=).
    """

    def __init__(self):
        self._q = queue.Queue()
        self._threads = []
        self._idle = 0        # workers without a job; negative = jobs waiting for a worker
        self._closed = False
        self._lock = threading.Lock()

    def submit(self, fn, *args):
        fut = Future()
        with self._lock:
            if self._closed:
                raise RuntimeError("cannot submit to a pool that is shut down")
            if self._idle <= 0:
                t = threading.Thread(target=self._worker, name="nanoodle-run_%d" % len(self._threads), daemon=True)
                try:
                    t.start()
                except RuntimeError:    # the system has no thread left
                    if not self._threads:
                        raise
                    # a busy worker takes the job when it is done
                else:
                    self._threads.append(t)
                    self._idle += 1
            self._idle -= 1
            self._q.put((fut, fn, args))
        return fut

    def _worker(self):
        while True:
            item = self._q.get()
            if item is None:      # shutdown token
                return
            fut, fn, args = item
            if not fut.set_running_or_notify_cancel():
                self._now_idle()
                continue
            try:
                result, error = fn(*args), None
            except BaseException as e:   # noqa: BLE001 - handed to the future
                result, error = None, e
            # Idle before the result is out: whoever waits for it can then reuse this thread.
            self._now_idle()
            if error is None:
                fut.set_result(result)
            else:
                fut.set_exception(error)
            del item, fut, fn, args, result, error   # an idle worker must not keep media alive

    def _now_idle(self):
        with self._lock:
            self._idle += 1

    def shutdown(self, wait=True):
        with self._lock:
            if not self._closed:
                self._closed = True
                for _ in self._threads:
                    self._q.put(None)
            threads = list(self._threads)
        if wait:
            for t in threads:
                t.join()


def _spent_usd(usd):
    """True when a reported cost is money spent: a finite, non-negative number.

    A run can only spend, so a negative, NaN or infinite figure is unknown
    rather than a refund that would lower the run total.
    """
    if isinstance(usd, bool) or not isinstance(usd, (int, float)):
        return False
    try:
        return math.isfinite(usd) and usd >= 0
    except OverflowError:   # an int too large for a float is no figure a provider sends
        return False


def _note_payment(run, payment):
    """Name an unredeemed x402 deposit in a node's error message.

    Money that left the wallet must stay traceable. The worker that sent it can
    be abandoned by a run deadline, and nobody ever reads its exception, so the
    payment id has to ride out on the node record instead.

    Distinguish a returned callback from an incomplete or raised callback.
    Raising cannot prove that no money moved: a wallet can broadcast and then
    lose its connection while waiting for confirmation.
    """
    if payment["payment_id"] in (run.error or ""):
        return
    status = payment.get("status")
    if status == "failed":
        note = ("a Nano deposit may have been sent: the wallet callback failed — %s %s; "
                "verify the payment before paying again"
                % (payment.get("send_error"), payment["trace"]))
    elif status == "sent":
        note = "a Nano deposit was already sent " + payment["trace"]
    else:
        note = ("a Nano deposit may have been sent — the wallet callback had not "
                "returned when the run was abandoned " + payment["trace"])
    prefix = (run.error + " — ") if run.error else ""
    run.error = prefix + note


class _Step(object):
    """One step ready to run: its inputs are settled, whatever slot it still waits for."""

    __slots__ = ("node", "links", "limit_ms", "deadline", "future")

    def __init__(self, node, links, limit_ms):
        self.node = node
        self.links = links        # the wires that bring something, see _ready
        self.limit_ms = limit_ms
        self.deadline = None      # set when it starts, like the future
        self.future = None


class GraphRun(object):
    """One execution of a prepared graph (see preflight.prepare). Use run() once. ``timeout`` is for messages,
    and ``deadline`` is when it is over."""

    def __init__(self, graph, order, wires, make_engine, *, catalog=None, prompt_caps=None, parts=None, asked_lists=(),
                 on_progress=None, timeout=None, deadline=None, cancel=None, max_concurrency=DEFAULT_MAX_CONCURRENCY):
        self.graph = graph
        self.order = order
        self.wires = wires
        self.catalog = catalog
        self.prompt_caps = prompt_caps if prompt_caps is not None else {}
        self.on_progress = on_progress
        self.cancel = cancel
        self.max_concurrency = max_concurrency
        self.deadline = deadline

        self.engine = make_engine(self._worker_progress)
        self.engine.catalog, self.engine.asked_lists = catalog, asked_lists
        self.engine.prompt_caps = self.prompt_caps
        if parts is not None:
            self.engine.parts = parts
        self.engine.set_run_deadline(self.deadline, timeout)
        self.engine.takers = lambda nid: [(link, graph.node(link.to_node)) for link in wires.outbound(nid)]
        self.engine.sources = lambda nid, port: sources_of(graph, filter(self._carries, wires.inbound(nid)), port)
        self.engine.cuts = lambda nid: {link.to_port for link in wires.inbound(nid)
                                        if graph.node(link.from_node).type in ("trim", "extractaudio")}
        self.engine.held_meshes = lambda nid, port: wired_meshes(
            [link for link in wires.inbound(nid) if link.to_port == port], graph, wires)
        self.stopped = None       # the error that ended the run early, for every open step

        self.runs = {nid: NodeRun() for nid in order}
        for nid, node in graph.nodes.items():
            if nid not in self.runs:      # comments never run but ARE recorded, as in JS
                self.runs[nid] = NodeRun()
                self.runs[nid].status = "skipped"
        self.position = {nid: i for i, nid in enumerate(order)}
        self.waiting_for = {nid: len(wires.arriving(nid)) for nid in order}
        self.branches = plan_branches(graph, order, wires)
        self.media = WiredMedia(self.engine, graph, order, wires, self.runs)
        self.engine.foreign = self.media.foreign
        self.off_route = set()    # steps that did not run because an endpoint gave another kind of result
        self.unsettled = len(order)
        self.ready = [self.position[nid] for nid in order if not self.waiting_for[nid]]   # a heap
        self.startable = []       # (position, _Step) of steps that wait for a slot; a heap
        self.in_flight = {}       # node id -> _Step
        self.began = {}           # node id -> when it went to work
        # (node id, future). Not a SimpleQueue: a signal that arrives as its get(timeout) runs
        # out can make it wait for ever, and Ctrl-C would then not stop the run.
        self.finished = queue.Queue()
        self.failures = {}        # node id -> what else its error says: "url", "payment_id"
        self.abandoned = False    # a worker was left behind: do not wait for its thread
        self.stopping = []        # futures of steps that were given up on and still have something to put away

        # Reports come from workers too.
        self.lock = threading.Lock()
        self.closed = False       # the result is made: it must not change as abandoned workers finish
        self.cost_usd = 0.0
        self.cost_known = True
        self.balance = None
        self.prompt_trims = []
        self.gated = []           # closed ⚖️ Decide gates: [{node_id, name, message, yes, skipped}]

    # ---- the loop -------------------------------------------------------------

    def run(self):
        try:
            self._loop()
            result, failure = self._result()
        except BaseException as error:
            # Ctrl-C/SystemExit (including one raised by a worker), also a second one while
            # the first is dealt with. What was paid for until now goes along on the exception.
            try:
                self._stop(self.stopped or NodeCancelled("run cancelled"))
                error.result = self._result()[0]
            except BaseException:   # noqa: BLE001 - the first interruption is what matters
                pass
            raise
        if failure is not None:
            raise failure
        return result

    def _loop(self):
        pool = _DaemonPool()
        try:
            while self.unsettled:
                self._check_limits()
                self._settle_ready()
                while self.startable and len(self.in_flight) < self.max_concurrency:
                    self._start(pool, heapq.heappop(self.startable)[1])
                if self.in_flight:
                    self._take_finished(self._wait(self._wait_seconds()))
        except BaseException:
            # Must not join an unbounded video poll or let queued steps begin paid work.
            self.on_progress = None
            self.abandoned = True
            self._stop(NodeCancelled("run cancelled"))
            raise
        finally:
            # after a timeout, do NOT block on in-flight steps — return the
            # timed-out result promptly and let the threads drain in background.
            # An answer that comes during this short wait still counts.
            wait(self.stopping, timeout=_LOCAL_STOP_S)
            pool.shutdown(wait=not self.abandoned)

    def _wait(self, seconds):
        """The next finished (node id, future), or None after ``seconds``."""
        try:
            return self.finished.get(timeout=seconds)
        except queue.Empty:
            return None
        except RuntimeError as error:
            # Ctrl-C while the queue takes its lock back: Python hides it behind "release unlocked lock".
            raise error.__context__ or error

    def _wait_seconds(self):
        limits = [step.deadline for step in self.in_flight.values() if step.limit_ms]
        if self.deadline is not None:
            limits.append(self.deadline)
        seconds = max(0.0, min(limits) - time.monotonic()) if limits else None
        if self.cancel is not None:
            seconds = min(_CANCEL_POLL_S, seconds if seconds is not None else math.inf)
        return seconds if seconds is None else min(seconds, threading.TIMEOUT_MAX)

    def _take_finished(self, item):
        """Settle ``item`` (None for none) and everything else that has finished by now."""
        while item is not None or not self.finished.empty():
            nid, future = item or self.finished.get_nowait()   # this thread is the only reader
            item = None
            if nid in self.in_flight:     # else it was given up on already
                del self.in_flight[nid]
                self._finish(nid, future)

    # ---- limits ---------------------------------------------------------------

    def _check_limits(self):
        """Settle what ran out of time, or everything when the run was stopped."""
        now = time.monotonic()
        if self.deadline is not None and now >= self.deadline:
            self._stop(self.engine.timed_out())
        elif self.cancel is not None and self.cancel.is_set():
            self._stop(NodeCancelled("run cancelled"))
        elif self._expired(now):
            self._take_finished(None)     # a result that made it in time still counts
            for nid in self._expired(now):
                self._give_up(nid, _node_timeout(self.in_flight[nid]))

    def _is_over(self):
        """Was the run stopped, or is its time up? The worker of a step can notice that before this loop does."""
        return self.engine.cancelled() or (self.cancel is not None and self.cancel.is_set())

    def _expired(self, now):
        return [nid for nid, step in self.in_flight.items() if step.limit_ms and now >= step.deadline]

    def _stop(self, error):
        """End the run now: open steps fail with ``error`` and their threads are left to stop."""
        self.stopped = error
        # Poll loops wake in milliseconds instead of running on to their own limit.
        # cancel() also latches under the payments lock, so from here on no worker
        # can send a new paid request or open a NEW deposit — everything that will
        # ever bill is already on the engine's books.
        self.engine.cancel(error)
        self._take_finished(None)
        self.startable.clear()
        for nid in list(self.in_flight):
            self._give_up(nid, error)
        for nid in self.order:
            if self.runs[nid].status == "pending":
                self._fail(nid, error)

    def _give_up(self, nid, error):
        """Fail a step whose worker is still busy; what it returns later is discarded."""
        step = self.in_flight.pop(nid)
        self.abandoned = True
        if (step.node.type in CHAT_MAKERS or not NODE_TYPES[step.node.type].get("network")
                or nid in self.engine.steps_in_parts):
            self.stopping.append(step.future)
        # A deposit the wallet already sent must stay traceable. The worker that sent
        # it is abandoned and its exception reaches nobody, so name the payment here.
        run = self.runs[nid]
        run.error = str(error)
        self._note_payments([nid])
        self._fail(nid, NanoodleError(run.error, code=error.code))

    def _note_payments(self, node_ids):
        for payment in self.engine.unredeemed_payments():
            run = self.runs.get(payment["node_id"])
            if payment["node_id"] in node_ids and run is not None and run.error is not None:
                _note_payment(run, payment)

    # ---- one step, before and after it runs -----------------------------------

    def _settle_ready(self):
        while self.ready:
            nid = self.order[heapq.heappop(self.ready)]
            if self.runs[nid].status == "pending":
                self._consider(nid)

    def _consider(self, nid):
        """Everything ``nid`` depends on has settled: skip it, fail it, or make it startable."""
        runs = self.runs
        active = self.wires.arriving(nid)
        if self.branches:
            # A step that failed and was skipped for it has given nothing, so it opens no "run only if".
            active = self.branches.active_links(
                nid, lambda d: runs[d].out if runs[d].status == "done" or runs[d].skip_reason == "error" else None,
                self._value)
            if active is None:
                self._skip(nid, "branch", **({"by_run_if": True} if self.branches.by_run_if(nid) else {}))
                return
        inbound = [link for link in active if not is_run_if(link)]
        # The first cause in wire order names the reason, whatever finished first.
        failed = next((link for link in active if runs[link.from_node].status == "error"), None)
        if failed is not None:   # a real failure upstream wins over a gate (the browser agrees)
            self._fail(nid, NanoodleError("upstream failed: " + self._name(failed.from_node),
                                          code="upstream-failed"))
            return
        if inbound and all(runs[link.from_node].skip_reason == "error" for link in inbound):
            names = dict.fromkeys(self._name(link.from_node) for link in inbound)
            self._fail(nid, NanoodleError("all inputs were skipped after failing: " + ", ".join(names),
                                          code="inputs-skipped"))
            return
        gate = next((runs[link.from_node].gated_by or link.from_node for link in active
                     if runs[link.from_node].status == "gated" or runs[link.from_node].gated_by), None)
        if gate is not None:
            self._skip(nid, "gated", gated_by=gate)
            return
        unanswered = self._unanswered(active)
        if unanswered and not any(map(self._carries, self.wires.outbound(unanswered.from_node))):
            self._fail(nid, NanoodleError(
                "%s returned no %s, which this step is wired to — wire the output that it did return, or change its "
                "mode" % (self._name(unanswered.from_node), unanswered.from_port), code="missing-input"))
            return
        if unanswered or any(link.from_node in self.off_route for link in active):
            self.off_route.add(nid)
            self._skip(nid, "branch")
            return
        links = [link for link in inbound if self._delivered(link) is not None]
        try:
            self._check_wires(inbound, links)
        except NanoodleError as error:
            self._fail(nid, error)
            return
        node = self.graph.node(nid)
        links = without_quiet_wires(node, links, lambda source: (self.graph.node(source), runs[source].out))
        heapq.heappush(self.startable, (self.position[nid], _Step(node, links, self._time_limit(node, links))))

    def _check_wires(self, inbound, carrying):
        """Refuse wires that lack what they should carry, or that compete for an input."""
        def finished(nid):
            return self.graph.node(nid) if self.runs[nid].status == "done" else None

        def still_of(nid):
            out = self.runs[nid].out or {}
            return self.graph.node(nid).type if out.get("image") is not None and out.get("video") is None else None

        def made(nid):
            return len(self.runs[nid].out.get("images") or (None,)) + self.engine.lost_pictures(nid)
        check_missing_files(inbound, finished, self._carries, self.engine.lost_file, made, self._name)
        check_still_render(inbound, still_of, self._carries)
        issues = competing_input_issues(carrying)
        if issues:
            raise NanoodleError(issues[0], code="competing-input-wires")

    def _value(self, link):
        """What a wire brings. None for an absent output: a branch not taken, a frame the clip did not have."""
        out, nid = self.runs[link.from_node].out or {}, link.from_node
        number = picture_number(self.graph.node(nid).type, link.from_port)
        if number:
            return picture_out(out, number, lambda one: self.engine.is_lost_picture(nid, one))
        return out.get(link.from_port)

    def _delivered(self, link):
        """What a wire brings to its step. An input that reads a text gets the first picture of a list. A media input takes
        the list to wired_media."""
        value, node = self._value(link), self.graph.node(link.to_node)
        if link.from_port == "images" and isinstance(value, list) and (
                takes_text(node, link.to_port) or self._fills_field(node, link)):
            return next((item for item in value if not is_blank(as_url(item))), None)
        return value

    def _carries(self, link):
        return self._value(link) is not None

    def _unanswered(self, inbound):
        """A wire from a custom endpoint that returned nothing for this step: its mode can be switched to
        another kind of result than the step is wired to. The step would then run, and be paid for, on what is
        saved in its fields. None when another wire fills the same input."""
        def served(link):
            return any((other.from_node == link.from_node or other.to_port == link.to_port) and self._carries(other)
                       for other in inbound)
        return next((link for link in inbound if self.graph.node(link.from_node).type == "endpoint"
                     and self.runs[link.from_node].status == "done" and not served(link)), None)

    def _time_limit(self, node, links):
        """The step's own limit in milliseconds, which a wire can bring. One that cannot be read is
        reported by _ready."""
        wired = next((link for link in links if link.to_port == "timeoutMs"), None)
        if wired is None:
            return stored_field(node, "timeoutMs")
        try:
            return wired_field(node, "timeoutMs", self._delivered(wired))
        except NanoodleError:
            return None

    def _start(self, pool, step):
        if step.limit_ms:
            step.deadline = time.monotonic() + step.limit_ms / 1000.0
        nid = step.node.id
        try:
            step.future = pool.submit(self._work, nid, step)
        except RuntimeError as error:       # not even one thread could be started
            self._fail(nid, error)
            return
        self.in_flight[nid] = step
        step.future.add_done_callback(lambda future: self.finished.put((nid, future)))

    def _finish(self, nid, future):
        run = self.runs[nid]
        try:
            run.out = future.result()
        except DecideGateClosed as gate:
            # the decision ran and billed; "no" stops this branch on purpose
            run.out = gate.out
            yes = (gate.decision or {}).get("yes")
            run.gate = {"yes": yes, "message": str(gate)}
            self.gated.append({"node_id": nid, "name": self._name(nid),
                               "message": str(gate), "yes": yes, "skipped": []})
            self._settle(nid, "gated", {"type": "node-gated", "message": str(gate), "yes": yes,
                                        "cost_usd": run.cost_usd})
        except Exception as error:   # noqa: BLE001 - collected per node
            # A group signal can end ffmpeg and reach the worker before Python runs the handler on this thread.
            if isinstance(error, MediaProgramStopped) and self.cancel is not None and self.cancel.is_set():
                error = self.stopped or NodeCancelled("run cancelled")
            self._fail(nid, error)
        else:
            self._settle(nid, "done", {"type": "node-done", "ms": self._worked(nid), "cost_usd": run.cost_usd})

    def _fail(self, nid, error):
        run, node = self.runs[nid], self.graph.node(nid)
        run.error = str(error) or type(error).__name__
        run.code = error.code if isinstance(error, NanoodleError) else None
        self.failures[nid] = {name: value for name in ("url", "payment_id")
                              if (value := getattr(error, name, None)) is not None}
        report = {"error": run.error, "code": run.code}
        # A yes or no that failed chose nothing, so its branches cannot go on.
        if node.fields.get("onError") == "skip" and not answers_yes_no(node) and not self._is_over():
            run.out = {}
            run.skip_reason = "error"
            self._settle(nid, "skipped", {"type": "node-skipped", "reason": "error", **report})
        else:
            self._settle(nid, "error", {"type": "node-error", **report})

    def _skip(self, nid, reason, gated_by=None, **why):
        run = self.runs[nid]
        run.skip_reason = reason
        if gated_by is not None:
            run.gated_by = why["gated_by"] = gated_by
            next(g for g in self.gated if g["node_id"] == gated_by)["skipped"].append(nid)
        self._settle(nid, "skipped", {"type": "node-skipped", "reason": reason, **why})

    def _settle(self, nid, status, event):
        """The one way a step ends: exactly one final event, then its dependents may go."""
        self.runs[nid].status, self.runs[nid].ms = status, event.get("ms", self._worked(nid))
        self.unsettled -= 1
        for link in self.wires.outbound(nid):
            self.waiting_for[link.to_node] -= 1
            if not self.waiting_for[link.to_node]:
                heapq.heappush(self.ready, self.position[link.to_node])
        self._progress({"type": event.pop("type"), "node_id": nid, "name": self._name(nid), **event})

    def _worked(self, nid):
        """How long a step has worked, in milliseconds. None when it never started."""
        return int((time.monotonic() - self.began[nid]) * 1000) if nid in self.began else None

    def _name(self, nid):
        return display_name(self.graph.node(nid))

    # ---- on the worker thread -------------------------------------------------

    def _ready(self, node, links):
        """(the step with the values its wires carry, the settings that a wired model does not take). A wire
        that brought nothing leaves its field as if unwired."""
        brought, texts = {link.to_port for link in links}, {}
        # The text for a setting of the model is fitted to the model that runs, so it waits, and what is stored can say
        # how large a "portrait" is.
        ready = Node(node.id, node.type, stored_settings(node, [
            link for link in self.wires.inbound(node.id) if self._fills_field(node, link)
            and (link.to_port not in brought or is_setting_port(node.type, link.to_port))]), node.name)
        # The first wire that brings something unusable names the reason; a time limit is read last.
        limit = None
        for link in links:
            port = link.to_port
            if port == "timeoutMs":
                limit = link
            elif is_setting_port(node.type, port):
                texts[port] = wired_text(self._delivered(link))
            elif self._fills_field(node, link):
                ready.fields[port] = wired_field(node, port, self._delivered(link))
        not_sent = []
        if "model" in brought:
            ready.fields, not_sent = fit_wired_model(ready, node, self.catalog, brought)
        if texts:
            ready.fields = fill_wired_settings(node.type, ready.fields, texts, setting_kit(ready, self.catalog))
        if node.type == "vframes":
            ensure_wired_frames(ready.fields, self.wires, node.id)
        if limit:
            ready.fields["timeoutMs"] = wired_field(node, "timeoutMs", self._delivered(limit))
        return ready, not_sent

    def _fills_field(self, node, link):
        return (is_field_wire(node, link, self.graph.node(link.from_node))
                and not is_mesh_link(node, link, lambda: self._value(link)))

    def _inputs(self, ready, node, links):
        """What the wires bring to the ports of ``ready``, which is ``node`` with the values of its wires."""
        brought, inputs = {link.to_port: link.from_node for link in links}, {}
        for link in links:
            port, value = link.to_port, self._delivered(link)
            if takes_text(node, port) and not self._fills_field(node, link):
                inputs[port] = wired_text(value)
            elif not self._fills_field(node, link):
                inputs[port] = self.media.bring(ready, port, link.from_node, js_trim(value) if is_mesh_link(
                    node, link, lambda: value) else value, self.catalog)
        if node.type == "model3d" and "model" in brought:
            inputs = move_views(inputs, model_of(node), model_of(ready), self.catalog)
        inputs = self.media.linked_sound(ready, inputs, brought.get("url"))
        if node.type == "endpoint":
            self.media.check_endpoint(ready, inputs, brought.get("audio"))
        return inputs

    def _work(self, nid, step):
        engine = self.engine
        with engine.step_limit(step.deadline, step.limit_ms and _node_timeout(step)):
            engine.check_cancel()
            node, not_sent = self._ready(step.node, step.links)
            check_motion_targets(node, self.graph, step.links)
            check_design_sources(node, self.graph, step.links)
            fitted, trimmed = with_fitted_prompt(node, node.fields, catalog=self.catalog, learned=self.prompt_caps)
            node = Node(node.id, node.type, fitted, node.name)
            engine.check_cancel()
            self._worker_progress({"type": "node-start", "node_id": nid, "name": self._name(nid)})
            engine.check_cancel()
            self.began[nid] = time.monotonic()
            inputs = self._inputs(node, step.node, step.links)
            engine.check_cancel()
            engine.own_settings(node, ({}, not_sent))
            if trimmed:
                self._note_trim(node, trimmed)
            try:
                out = engine.run_node(node, inputs, lambda usd, balance: self._on_cost(nid, usd, balance))
            except NodeCancelled:
                raise
            except NanoodleError as error:
                learned = learn_prompt_cap(self.prompt_caps, node, str(error))
                # Out of time or stopped: that is the reason, not its symptom. The caller's own
                # object is asked too, for Ctrl-C also ends an ffmpeg before this run has noticed.
                engine.check_cancel()
                if self.cancel is not None and self.cancel.is_set():
                    raise NodeCancelled("run cancelled") from None
                if learned:
                    # A prompt-length rejection is free (nothing was generated) and, once
                    # banked, preventable: the next run fits the prompt before sending. Say
                    # that, rather than relay "please shorten it" about a prompt the caller
                    # never wrote.
                    raise NanoodleError(
                        "%s — noted: nanoodle keeps this model's prompt inside that limit "
                        "from now on, so running again should succeed" % error,
                        code=error.code, status=error.status) from error
                raise
            # Billing has already been recorded. A response that arrives after
            # the deadline must not become a successful output because the
            # scheduler was busy when the worker finished.
            engine.check_cancel()
            return out

    def _note_trim(self, node, trimmed):
        """Prompt length caps (see prompt_caps.py). Many image/video models reject an
        over-long prompt at the route, and in a graph the prompt is WRITTEN by an
        upstream LLM — so the caller has nothing to shorten. Trim it to fit rather
        than send a request certain to 400, and report the trim. The graph's own
        prompts are never rewritten to avoid this."""
        # A fitted prompt changed what this run pays for — never silent, even headless.
        record = {"node_id": node.id, "name": self._name(node.id), "from": trimmed["from"],
                  "to": trimmed["to"], "cap": trimmed["cap"]}
        with self.lock:
            self.engine.check_cancel()
            if not self.closed:
                self.prompt_trims.append(record)
        self._worker_progress(dict(record, type="prompt-trimmed"))
        self.engine.check_cancel()
        _disclose("node %s: prompt trimmed %d -> %d characters — %s rejects prompts over %d"
                  % (node.id, trimmed["from"], trimmed["to"], node.fields.get("model"), trimmed["cap"]))

    def _on_cost(self, nid, usd, balance):
        """Count what an answer said it cost. False when the result is already made without it."""
        with self.lock:
            if self.closed:
                return False
            # A host can report costs through its own hooks, so the total
            # checks them too: only a finite, non-negative figure is money spent.
            if _spent_usd(usd):
                self.cost_usd += usd
                self.runs[nid].cost_usd = (self.runs[nid].cost_usd or 0.0) + usd
                self.engine.settle_bill()       # inside the lock: the result sees one of the two
            else:
                self.cost_known = False
            if balance is not None:
                self.balance = balance
        return True

    def _count_stated(self):
        """Add the prices of answers whose headers came and whose body did not. Called with the lock."""
        for nid, usd, balance in self.engine.take_stated_prices():
            self.cost_usd += usd
            if nid in self.runs:
                self.runs[nid].cost_usd = (self.runs[nid].cost_usd or 0.0) + usd
            if balance is not None:
                self.balance = balance

    # ---- reports --------------------------------------------------------------

    def _progress(self, event):
        if self.on_progress:
            try:
                self.on_progress(event)
            except Exception:   # noqa: BLE001 - a broken callback must never kill the run
                pass

    def _worker_progress(self, event):
        if not self.on_progress:
            return
        with self.lock:
            if self.closed or self.engine.cancelled():
                return
        # An admitted callback can block. Never hold the reporting lock
        # while it runs, so the scheduler can still time out and return.
        self._progress(event)

    def _result(self):
        """(the RunResult, the RunError to raise or None)."""
        runs = self.runs
        for nid, run_id in self.engine.run_ids().items():
            if nid in runs:
                runs[nid].run_id = run_id
        # Catch any deposit that settled after its step was given up on, so no
        # sent XNO is left without a payment id in the result.
        self._note_payments(runs)
        payments = {}
        for payment in self.engine.payments():
            payments.setdefault(payment["node_id"], []).append(payment["payment_id"])
        for nid, ids in payments.items():
            if len(ids) == 1 and nid in self.failures:
                self.failures[nid].setdefault("payment_id", ids[0])
        errors = [{"node_id": nid, "name": self._name(nid), "code": runs[nid].code, "message": runs[nid].error,
                   **self.failures.get(nid, {})}
                  for nid in self.order if runs[nid].error is not None]
        outputs, gated_outputs, failed, skipped = {}, {}, [], []
        specs = derive_outputs(self.graph)
        for spec in specs:
            run = runs[spec.node_id]
            if run.status == "done" or (run.status == "gated" and run.out):
                outputs[spec.key] = outputs[spec.node_id] = (run.out or {}).get(
                    main_port(self.graph.node(spec.node_id), run.out or {}))
            elif run.gated_by:      # a gate said no: not a failure, just no value
                gate = self._name(run.gated_by)
                gated_outputs[folded(spec.key)] = gated_outputs[folded(spec.node_id)] = gate
            elif run.skip_reason == "error":
                skipped.append(spec)
            elif run.skip_reason != "branch":
                failed.append(spec)
        with self.lock:
            # From here on a late price is refused, and its request stays counted as unpriced.
            self.closed = True
            self._count_stated()
            result = RunResult(outputs, runs, errors, cost_usd=self.cost_usd,
                               cost_exact=self.cost_known and not self.engine.unpriced_requests(),
                               remaining_balance=self.balance, prompt_trims=list(self.prompt_trims),
                               payments=self.engine.payments(), gated_outputs=gated_outputs,
                               gated=sorted(self.gated, key=lambda g: self.position[g["node_id"]]),
                               notices=list(self.engine.notices))
        if failed:
            message = "output node%s failed: " % ("s" if len(failed) > 1 else "")
        elif skipped and len(skipped) == len(specs):
            failed, message = skipped, "every output was skipped after failing: "
        elif self.stopped is not None:
            message = str(self.stopped)
        else:
            return result, None
        message += "; ".join('"%s" (%s)' % (spec.key, runs[spec.node_id].error or "did not run") for spec in failed)
        return result, RunError(message + self._root_causes(failed, errors), result,
                                code=self._failure_code())

    def _root_causes(self, failed, errors):
        """"upstream failed: X" only names a neighbour, so name what broke in the first place."""
        shown = {spec.node_id for spec in failed}
        roots = [e for e in errors if e["node_id"] not in shown and e["code"] not in _FOLLOW_ON]
        if self.stopped is not None or not roots:
            return ""
        return " (root cause — %s)" % "; ".join('"%s": %s' % (e["name"], e["message"]) for e in roots)

    def _failure_code(self):
        if self.stopped is not None:
            return self.stopped.code
        errors = [run for run in map(self.runs.get, self.order) if run.error is not None]
        causes = [run for run in errors if run.code not in _FOLLOW_ON]
        # A failure that ended its branch explains more than one the author chose to skip.
        causes.sort(key=lambda run: run.status != "error")
        return (causes or errors)[0].code


def _node_timeout(step):
    return NodeCancelled("node timed out after %sms" % step.limit_ms, code="timeout")
