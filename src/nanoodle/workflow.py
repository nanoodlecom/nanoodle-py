"""Workflow: load a noodle-graph.json save and re-execute it against NanoGPT."""

import copy
import json
import math
import queue
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, wait

# disclose(): advisory run reports that can never fail the run (see engine.disclose)
from .engine import Engine, disclose as _disclose
from .branches import plan_branches
from .decide import DecideGateClosed
from .endpoint import endpoint_out_port
from .errors import GatedOutputError, NanoodleError, RunError, UnsupportedNodeError
from .graph import (NODE_TYPES, Node, classify_inbound, competing_input_issues,
                    display_name, locked_node, materialize, parse_graph_json,
                    topo_order, unconditional_competing_input_issues,
                    wire_issue, wired_frames_floor)
from .iodef import (derive_inputs, derive_outputs, derive_settings,
                    resolve_input_key, resolve_setting_key)
from .media import MEDIA_INLINE_MAX, MediaRef, make_data_url
from .prompt_caps import learn_prompt_cap, with_fitted_prompt
from .share import decode_share_url, is_share_ref
from .transport import default_http, resolve_api_key
from .x402 import assert_payment_option


class NodeRun(object):
    """Per-node run record: status ('done'|'error'|'gated'|'skipped'), out, error, cost, ms.

    'gated': a ⚖️ Decide yes/no gate that answered no. It ran and billed, ``out`` holds its
    answer ({"text": "no", "decision": ...}) and ``gate`` is {"yes", "message"}. Not an error.
    'skipped' with ``gated_by`` = that Decide node's id: downstream of a closed gate — never
    ran, never billed. (Comment nodes are 'skipped' with gated_by None.)
    """

    __slots__ = ("status", "out", "error", "cost_usd", "ms", "gate", "gated_by", "skip_reason",
                 "run_id")

    def __init__(self):
        self.status = "pending"
        self.out = None
        self.error = None
        self.cost_usd = None
        self.ms = None
        self.gate = None
        self.gated_by = None
        self.skip_reason = None
        # The provider's job id for an async video, 3D or audio step, once the
        # paid submit returned it. A step that timed out or was abandoned keeps
        # it, so the job that may still finish (and bill) can be found.
        self.run_id = None

    def __repr__(self):
        extra = ""
        if self.gate is not None:
            extra = ", gate=%r" % (self.gate,)
        if self.gated_by is not None:
            extra += ", gated_by=%r" % (self.gated_by,)
        return "NodeRun(status=%r, error=%r, cost_usd=%r, ms=%r%s)" % (
            self.status, self.error, self.cost_usd, self.ms, extra)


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

    The surface is only what _execute uses: submit() -> concurrent.futures.Future,
    and shutdown(wait=).
    """

    def __init__(self, max_workers, thread_name_prefix="nanoodle-run"):
        self._q = queue.Queue()
        self._max = max(1, int(max_workers))
        self._threads = []
        self._prefix = thread_name_prefix
        self._closed = False
        self._lock = threading.Lock()

    def submit(self, fn, *args):
        fut = Future()
        with self._lock:
            if self._closed:
                raise RuntimeError("cannot submit to a pool that is shut down")
            self._q.put((fut, fn, args))
            if len(self._threads) < self._max:
                t = threading.Thread(
                    target=self._worker,
                    name="%s_%d" % (self._prefix, len(self._threads)),
                    daemon=True)
                self._threads.append(t)
                t.start()
        return fut

    def _worker(self):
        while True:
            item = self._q.get()
            if item is None:      # shutdown token
                return
            fut, fn, args = item
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(*args))
            except BaseException as e:   # noqa: BLE001 - handed to the future
                fut.set_exception(e)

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


class RunResult(object):
    def __init__(self, outputs, nodes, errors, cost_usd, cost_exact, remaining_balance,
                 prompt_trims=None, payments=None, gated=None, gated_outputs=None):
        self.outputs = outputs                    # friendly key AND node-id key -> value
        self.nodes = nodes                        # node id -> NodeRun
        self.errors = errors                      # [{node_id, name, message}] — never gates
        # every ⚖️ Decide gate that closed this run: [{node_id, name, message, yes, skipped}]
        # (skipped = ids of the nodes it stopped). A closed gate is a deliberate, successful
        # outcome: run() returns normally, it never raises for one.
        self.gated = gated or []
        # friendly key / node id (lowercased) -> gate name, for outputs a gate skipped
        self._gated_outputs = gated_outputs or {}
        self.cost_usd = cost_usd
        self.cost_exact = cost_exact
        self.remaining_balance = remaining_balance
        # every prompt this run trimmed to a model's cap: [{node_id, name, from, to, cap}].
        # A trim changes what the run paid for, so it is disclosed here as well as on the
        # progress stream — never silently.
        self.prompt_trims = prompt_trims or []
        # x402 deposits this run asked the wallet to send (empty on a keyed run):
        # [{node_id, payment_id, amount, pay_to, explorer_url, trace, status,
        #   send_error, redeemed}]. status is "sending" | "sent" | "failed" —
        # see Engine.payments(). redeemed is True only when the request the
        # deposit paid for came back 2xx.
        self.payments = payments or []

    def __getitem__(self, key):
        if key in self.outputs:
            return self.outputs[key]
        normalized = str(key).strip().lower()
        for k in self.outputs:
            if str(k).strip().lower() == normalized:
                return self.outputs[k]
        gate = self._gated_outputs.get(normalized)
        if gate is not None:
            raise GatedOutputError(
                "output %r was skipped — the gate %r answered no, so it never ran "
                "(see result.gated)" % (key, gate))
        raise KeyError("no output %r — available: %s" % (key, ", ".join(sorted(map(str, self.outputs)))))

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def __contains__(self, key):
        return self.get(key, _MISSING) is not _MISSING

    def __repr__(self):
        return "RunResult(outputs=%r, cost_usd=%r, errors=%d)" % (
            sorted(self.outputs, key=str), self.cost_usd, len(self.errors))


_MISSING = object()

# Select settings whose choices depend on the chosen model (an image size, a
# video length) or on the server (an endpoint route, a reasoning level). Their
# listed options are the editor's defaults, not every valid value, so an
# override passes through as typed.
_MODEL_DEPENDENT_SELECTS = {"size", "aspect", "duration", "resolution", "reasoningEffort"}
_OPEN_SELECTS = {("endpoint", "mode")}
_TRUE_WORDS = ("true", "1", "yes", "on")
_FALSE_WORDS = ("false", "0", "no", "off")


def _coerce_setting(spec, value, node_type):
    """Check one setting override before anything runs.

    Each runner reads a setting its own way: a switch is on only for True or
    "true", a mode it does not know falls back to the first mode, and a number
    it cannot read is dropped or fails when that step starts. A typo therefore
    became a different run, or failed after the steps before it had already
    been paid for. Normalize what is clearly meant (True, "yes", "JSON" in any
    case) and refuse the rest before the first request.
    """
    if value is None:
        return value
    if isinstance(value, (dict, list, tuple, set)):
        raise NanoodleError("setting %r expects a single value — got %s"
                            % (spec.key, type(value).__name__))
    if spec.kind == "boolean":
        if isinstance(value, bool):
            return value
        word = str(value).strip().lower()
        if word == "":
            return value
        if word in _TRUE_WORDS:
            return "true"
        if word in _FALSE_WORDS:
            return "false"
        raise NanoodleError("setting %r is a switch — use true or false, got %r" % (spec.key, value))
    if spec.kind == "number":
        if isinstance(value, bool):
            raise NanoodleError("setting %r expects a number — got %r" % (spec.key, value))
        text = str(value).strip()
        if text == "":
            return value
        try:
            number = float(text)
        except (TypeError, ValueError, OverflowError):
            number = math.nan
        if not math.isfinite(number):
            raise NanoodleError("setting %r expects a number — got %r" % (spec.key, value))
        if spec.min is not None and number < spec.min:
            raise NanoodleError("setting %r must be at least %s — got %r"
                                % (spec.key, _plain_number(spec.min), value))
        if spec.max is not None and number > spec.max:
            raise NanoodleError("setting %r must be at most %s — got %r"
                                % (spec.key, _plain_number(spec.max), value))
        return value
    options = fixed_setting_options(spec, node_type)
    if options:
        text = str(value).strip()
        for option in options:
            if text.lower() == option.lower():
                return option
        raise NanoodleError("invalid choice %r for setting %s — options: %s"
                            % (value, spec.key, ", ".join(options)))
    return value


def fixed_setting_options(spec, node_type):
    """The listed options when they are the only values a setting accepts, else None."""
    if (spec.kind == "select" and spec.options and spec.field not in _MODEL_DEPENDENT_SELECTS
            and (node_type, spec.field) not in _OPEN_SELECTS):
        return list(spec.options)
    return None


def _plain_number(n):
    return "%d" % n if float(n).is_integer() else "%s" % n


class Workflow(object):
    """A loaded nanoodle workflow (the downloadable noodle-graph.json save).

    >>> wf = Workflow.load("noodle-graph.json", api_key="...")
    >>> result = wf.run({"Text": "a cozy ramen shop"})
    >>> result["Image"].save("out.png")
    """

    def __init__(self, data, api_key=None, base_url="https://nano-gpt.com",
                 http=None, poll_intervals=None, timeouts=None, payment=None,
                 catalog=None):
        self.warnings = []
        self.graph = materialize(data, self.warnings)
        # accountless x402: a callback that sends the Nano invoice (never a seed).
        # api_key="" stays explicitly keyless — only None falls back to the env var.
        assert_payment_option(payment)
        self._payment = payment
        self._api_key = resolve_api_key(api_key)
        self.base_url = base_url
        self.http = http or default_http
        self.poll_intervals = poll_intervals or {}
        self.timeouts = timeouts or {}
        # opt-in raw model-catalog data ({"audio": [...]}) — data only, never fetched by
        # this library. Today it supplies the audio models' prompt caps
        # (supported_parameters.max_chars); see prompt_caps.prompt_cap.
        self.catalog = catalog
        # Prompt character caps learned from live 400s ("kind:id" -> cap), on top of the
        # probed table in prompt_caps.py. Per-instance and in memory: a run that hits an
        # unknown model's limit teaches the next run of the same Workflow, which is where
        # a retry actually happens.
        self._prompt_caps = {}
        self._inputs = None
        self._outputs = None
        self._settings = None

    # ---- constructors -------------------------------------------------------

    @classmethod
    def load(cls, src, **opts):
        """Load a workflow from a noodle-graph.json file on disk, or from any
        nanoodle share link — a full URL (nanoodle.com/#g=…, /play.html#a=…, a
        da.gd/TinyURL short link) or a bare #g=/#j=/#a= fragment. Direct
        fragment links decode offline; only fragment-less short links touch the
        network (redirect-header reads, no credentials attached).

        Share options ``opener`` (injectable redirect hook), ``max_hops``,
        ``follow_short_links`` and ``salvage`` (see ``decode_share_url``) are
        consumed here and never reach the constructor.
        """
        if is_share_ref(src):
            # follow_short_links and salvage are taken here too: passed on to
            # the constructor, they were refused only after a short link had
            # been fetched.
            share_opts = {}
            for name in ("opener", "max_hops", "follow_short_links", "salvage"):
                if name in opts:
                    share_opts[name] = opts.pop(name)
            decoded = decode_share_url(src, **share_opts)
            wf = cls(decoded["graph"], **opts)
            if decoded.get("recovered"):
                wf.warnings.insert(0, (
                    "share link was damaged (usually a copy/paste artifact) — recovered the "
                    "graph's nodes and wires best-effort; re-copy the link from the editor "
                    "for a pristine version"))
            return wf
        with open(src, "r", encoding="utf-8") as f:
            try:
                data = f.read()
            except UnicodeDecodeError as error:
                raise NanoodleError("workflow file must be UTF-8 — invalid bytes at offset %d" % error.start) from error
        return cls(parse_graph_json(data), **opts)

    @classmethod
    def from_dict(cls, data, **opts):
        """Accepts a parsed dict or a JSON string."""
        if isinstance(data, str):
            data = parse_graph_json(data)
        return cls(data, **opts)

    # ---- public interface ---------------------------------------------------

    @property
    def inputs(self):
        if self._inputs is None:
            self._inputs = derive_inputs(self.graph, self.catalog)
        return self._inputs

    @property
    def outputs(self):
        if self._outputs is None:
            self._outputs = derive_outputs(self.graph)
        return self._outputs

    @property
    def settings(self):
        if self._settings is None:
            self._settings = derive_settings(self.graph)
        return self._settings

    def estimate(self, catalogs=None, strict=False):
        """USD forecast for one run, from a caller-supplied catalog. Nothing is fetched.

        ``catalogs`` defaults to the catalog passed at construction. Each billable
        node is in ``items`` with the basis of its price: "catalog" when the
        catalog prices exactly what the run requests, "guess" (with
        ``guesses`` saying why) when the estimate had to assume something.
        ``strict=True`` counts guessed nodes as unpriced instead, for a server
        that charges strangers. Local nodes are free. An untouched video audio
        switch is priced at the catalog default.
        """
        from .estimate import estimate_graph_cost
        return estimate_graph_cost(self.graph, self.catalog if catalogs is None else catalogs,
                                   strict=strict)

    def check_balance(self):
        """Optional helper: POST /api/check-balance -> usd balance (float)."""
        engine = self._make_engine(None)
        resp = engine._post_json("/api/check-balance", {})
        j = json.loads(resp.text())
        return float(j.get("usd_balance")) if j.get("usd_balance") is not None else None

    # ---- run ----------------------------------------------------------------

    def run(self, inputs=None, settings=None, timeout=None, on_progress=None):
        if timeout is not None:
            if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                    or not 0 <= timeout < math.inf):
                raise NanoodleError("timeout must be a finite non-negative number of seconds or None")
            if timeout > threading.TIMEOUT_MAX:
                raise NanoodleError("timeout cannot exceed %s seconds on this platform"
                                    % threading.TIMEOUT_MAX)
        graph = self._copy_graph()

        # Reject invalid graphs before resolving inputs or starting any node.
        for node in graph.nodes.values():
            if node.type not in NODE_TYPES:
                raise UnsupportedNodeError(
                    node.id, node.type,
                    "unknown node type '%s' (node %s '%s') — this workflow needs a newer "
                    "library or the nanoodle browser app" % (node.type, node.id, display_name(node)))
        for link in graph.links:
            issue = wire_issue(graph, link)
            if issue:
                raise NanoodleError(issue)

        # Network nodes force the ~4 MB MEDIA_INLINE_MAX guard on user media
        # inputs (NanoGPT has no upload endpoint). Local-only graphs (resize /
        # vframes / combine / …) accept larger data: URLs for on-device ffmpeg.
        has_network = any(
            (NODE_TYPES.get(n.type) or {}).get("network") for n in graph.nodes.values())

        # 1. upfront input validation & application
        specs = self.inputs
        supplied = self._normalize_inputs(inputs, specs)
        explicit = set()   # id() of every spec the caller supplied a value for
        for key, value in supplied.items():
            spec = resolve_input_key(specs, key, graph)
            graph.node(spec.node_id).fields[spec.field] = self._coerce_input(
                spec, value, has_network=has_network)
            explicit.add(id(spec))
        for key, value in (settings or {}).items():
            sspec = resolve_setting_key(self.settings, key, graph)
            target = graph.node(sspec.node_id)
            if locked_node(target):
                raise NanoodleError("setting %r targets locked node %s (%s)"
                                    % (key, target.id, display_name(target)))
            target.fields[sspec.field] = _coerce_setting(sspec, value, target.type)

        issues = unconditional_competing_input_issues(graph)
        if issues:
            raise NanoodleError(issues[0])

        # 2. backfill spec defaults into empty fields (play.html run() applies
        #    it.def — e.g. the llm default system prompt), then error on missing
        #    required inputs
        missing = []
        for spec in specs:
            fields = graph.node(spec.node_id).fields
            v = fields.get(spec.field)
            if v is None or str(v).strip() == "":
                # an EXPLICIT empty value clears an optional input (e.g. run with
                # no system prompt) — the default only backfills when the key
                # wasn't supplied at all (the app's prefilled textarea)
                if spec.optional and id(spec) in explicit:
                    continue
                if spec.default is not None and str(spec.default) != "":
                    fields[spec.field] = spec.default
                elif not spec.optional and spec.kind != "choice":
                    # choice falls back to the first option at run time
                    missing.append(spec.key)
        if missing:
            raise NanoodleError("missing required input%s: %s"
                                % ("s" if len(missing) > 1 else "", ", ".join(missing)))

        # A render may depend on a paid 3D step. Check local prerequisites
        # before that step can spend. Inspection never imports Playwright.
        renders = [n for n in graph.nodes.values() if n.type == "render3d"]
        if renders:
            from .render3d import preflight
            preflight(renders)

        # 3. Require credentials before any paid request.
        if has_network and not self._api_key and self._payment is None:
            raise NanoodleError("no API key — pass api_key=, set the NANOGPT_API_KEY "
                                "environment variable, or pass payment= for accountless "
                                "x402 runs (this workflow calls NanoGPT)")

        order = topo_order(graph)  # raises on cycles, naming the cyclic nodes
        return self._execute(graph, order, timeout, on_progress)

    # ---- internals ------------------------------------------------------------

    def _make_engine(self, on_progress):
        return Engine(self._api_key, self.base_url, self.http,
                      poll_intervals=self.poll_intervals, timeouts=self.timeouts,
                      on_progress=on_progress, payment=self._payment)

    def _copy_graph(self):
        g = materialize({"nodes": [], "links": []})
        g.nodes = {nid: copy.deepcopy(n) for nid, n in self.graph.nodes.items()}
        g.links = list(self.graph.links)
        g.warnings = list(self.graph.warnings)
        return g

    def _normalize_inputs(self, inputs, specs):
        if inputs is None:
            return {}
        if isinstance(inputs, dict):
            return inputs
        # bare scalar: allowed when the workflow has exactly one required input
        required = [s for s in specs if not s.optional]
        if len(required) == 1:
            return {required[0].key: inputs}
        raise NanoodleError(
            "a bare input value needs a workflow with exactly one required input — "
            "this one has %d (%s); pass a dict instead"
            % (len(required), ", ".join(s.key for s in required) or "none"))

    @staticmethod
    def _coerce_input(spec, value, has_network=False):
        if isinstance(value, MediaRef):
            value = value.url
        elif isinstance(value, (bytes, bytearray)):
            value = make_data_url(bytes(value))
        elif isinstance(value, dict) and "data" in value:
            value = make_data_url(value["data"], value.get("mime"))
        if spec.kind == "choice":
            v = str(value)
            if spec.options and v not in spec.options:
                raise NanoodleError("invalid choice %r for %s — options: %s"
                                    % (v, spec.key, ", ".join(spec.options)))
            return v
        if spec.kind in ("image", "audio", "video", "model3d"):
            if not isinstance(value, str):
                raise NanoodleError(
                    "input %s expects media: pass a data:/https URL string, bytes, "
                    "{'data': bytes, 'mime': ...} or media_from_file(path)" % spec.key)
            # a bare filename/path would ride verbatim into a PAID request body —
            # refuse anything that isn't a data:/http(s) URL before spending
            if not re.match(r"^(data:|https?:)", value, re.I):
                raise NanoodleError(
                    "input %s: expected a data: URL, an http(s) URL, bytes, or "
                    "media_from_file(path) — got a plain string. For a local file use "
                    "media_from_file(%r)." % (spec.key, value[:60]))
            # MEDIA_INLINE_MAX only applies when the graph talks to NanoGPT.
            # Local-only graphs (ffmpeg resize/vframes/combine/…) can handle larger media.
            if (has_network and value[:5].lower() == "data:"
                    and len(value) > MEDIA_INLINE_MAX):
                raise NanoodleError(
                    "input %s: media is too large to send inline (~4 MB max). nanoodle "
                    "sends media as base64 in the request body (NanoGPT has no upload "
                    "endpoint) — use a smaller file." % spec.key)
            return value
        return str(value)

    def _execute(self, graph, order, timeout, on_progress):
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        runs = {nid: NodeRun() for nid in order}
        for nid, n in graph.nodes.items():
            # comment nodes never run but ARE recorded (status 'skipped'),
            # matching the JS result.nodes shape
            if nid not in runs and n.spec().get("note"):
                rec = NodeRun()
                rec.status = "skipped"
                runs[nid] = rec
        lock = threading.Lock()
        cost = {"total": 0.0, "exact": True, "balance": None, "any": False}
        prompt_trims = []   # every prompt this run had to fit to a model's cap
        reports_closed = False   # returned results must not change as abandoned workers finish

        def progress(evt):
            if on_progress:
                try:
                    on_progress(evt)
                except Exception:
                    pass

        def worker_progress(evt):
            if not on_progress:
                return
            with lock:
                if reports_closed or engine.cancelled():
                    return
            # An admitted callback can block. Never hold the reporting lock
            # while it runs, so the scheduler can still time out and return.
            progress(evt)

        engine = self._make_engine(worker_progress)
        engine.catalog = self.catalog
        engine.set_run_deadline(deadline, timeout)
        gated = []   # closed ⚖️ Decide gates: [{node_id, name, message, yes, skipped}]

        def gate_of(dep):
            r = runs.get(dep)
            if r is None:
                return None
            if r.status == "gated":
                return dep
            if r.status == "skipped" and r.gated_by:
                return r.gated_by
            return None

        deps = {nid: set() for nid in order}
        for link in graph.links:
            if link.from_node in deps and link.to_node in deps:
                deps[link.to_node].add(link.from_node)

        def make_on_cost(nid):
            def on_cost(usd, balance):
                with lock:
                    if reports_closed:
                        return
                    cost["any"] = True
                    # A host can report costs through its own hooks, so the total
                    # checks them too: only a finite, non-negative figure is money spent.
                    if _spent_usd(usd):
                        cost["total"] += usd
                        run = runs[nid]
                        run.cost_usd = (run.cost_usd or 0.0) + usd
                    else:
                        cost["exact"] = False
                    if balance is not None:
                        cost["balance"] = balance
            return on_cost

        active_links = plan_branches(graph, order)

        def exec_node(nid, inbound):
            # Honour deadline before starting (local media especially can be long).
            engine.check_cancel()
            # A selected branch or source mode may leave a declared output absent.
            inbound = [link for link in inbound
                       if (runs[link.from_node].out or {}).get(link.from_port) is not None]
            issues = competing_input_issues(inbound)
            if issues:
                raise NanoodleError(issues[0])
            node = graph.node(nid)
            name = display_name(node)
            worker_progress({"type": "node-start", "node_id": nid, "name": name})
            engine.check_cancel()
            t0 = time.monotonic()
            inputs, overrides = classify_inbound(node, inbound)
            inp = {}
            for port, (src, sport) in inputs.items():
                out = runs[src].out or {}
                inp[port] = out.get(sport)
            if overrides:
                node = copy.deepcopy(node)
                for port, (src, sport) in overrides.items():
                    v = (runs[src].out or {}).get(sport)
                    node.fields[port] = v.url if isinstance(v, MediaRef) else v
            if node.type == "vframes":
                # The effective count can come from a wire. Apply the floor
                # after overrides so a wired frame stays reachable.
                floor = wired_frames_floor(graph, nid)
                try:
                    count = int(node.fields.get("frames") or 1)
                except (TypeError, ValueError):
                    count = 1
                if count < floor:
                    node = Node(node.id, node.type, {**node.fields, "frames": floor}, node.name)
            # Prompt length caps (see prompt_caps.py). Many image/video models reject an
            # over-long prompt at the route, and in a graph the prompt is WRITTEN by an
            # upstream LLM — so the caller has nothing to shorten. Trim it to fit rather
            # than send a request certain to 400, and report the trim. The graph's own
            # prompts are never rewritten to avoid this.
            fitted, trimmed = with_fitted_prompt(node, node.fields, catalog=self.catalog,
                                                 learned=self._prompt_caps)
            if trimmed is not None:
                node = Node(node.id, node.type, fitted, node.name)
                # A fitted prompt changed what this run pays for — never silent, even headless.
                record = {"node_id": nid, "name": name, "from": trimmed["from"],
                          "to": trimmed["to"], "cap": trimmed["cap"]}
                with lock:
                    engine.check_cancel()
                    if not reports_closed:
                        prompt_trims.append(record)
                worker_progress(dict(record, type="prompt-trimmed"))
                engine.check_cancel()
                _disclose(
                    "node %s: prompt trimmed %d -> %d characters — %s rejects prompts over %d"
                    % (nid, trimmed["from"], trimmed["to"],
                       node.fields.get("model"), trimmed["cap"]))
            try:
                out = engine.run_node(node, inp, make_on_cost(nid))
            except DecideGateClosed:
                engine.check_cancel()
                raise
            except NanoodleError as e:
                # A prompt-length rejection is free (nothing was generated) and, once
                # banked, preventable: the next run fits the prompt before sending. Say
                # that, rather than relay "please shorten it" about a prompt the caller
                # never wrote.
                if learn_prompt_cap(self._prompt_caps, node, str(e)):
                    raise NanoodleError(
                        "%s — noted: nanoodle keeps this model's prompt inside that limit "
                        "from now on, so running again should succeed" % e) from e
                raise
            # Billing has already been recorded. A response that arrives after
            # the deadline must not become a successful output because the
            # scheduler was busy when the worker finished.
            engine.check_cancel()
            return out, time.monotonic() - t0

        pool = _DaemonPool(max_workers=max(1, min(8, len(order))),
                           thread_name_prefix="nanoodle-run")
        pending = {}   # future -> node id
        settled = set()
        abandoned = False   # deadline hit with nodes still in flight
        try:
            while len(settled) < len(order):
                timed_out = deadline is not None and time.monotonic() > deadline
                progressed = True
                while progressed:
                    progressed = False
                    for nid in order:
                        if nid in settled or nid in pending.values():
                            continue
                        if not deps[nid] <= settled:
                            continue
                        run = runs[nid]
                        inbound = (active_links(nid, lambda d: runs[d].out if runs[d].status == "done" else None)
                                   if active_links else graph.inbound(nid))
                        active_deps = {link.from_node for link in inbound} & deps[nid] if inbound is not None else set()
                        failed_dep = next((d for d in active_deps
                                           if runs[d].status == "error"), None)
                        if timed_out:
                            # timeout wins the message — an upstream marked
                            # failed BY the timeout must not relabel this node
                            run.status = "error"
                            run.error = "run timed out after %ss" % timeout
                            settled.add(nid)
                            progressed = True
                        elif failed_dep is not None:
                            # a real failure upstream wins over a gate (the browser agrees)
                            run.status = "error"
                            run.error = "upstream failed: " + display_name(graph.node(failed_dep))
                            settled.add(nid)
                            progress({"type": "node-error", "node_id": nid,
                                      "name": display_name(graph.node(nid)), "error": run.error})
                            progressed = True
                        elif inbound is None:
                            run.status = "skipped"
                            run.skip_reason = "branch"
                            settled.add(nid)
                            progress({"type": "node-skipped", "node_id": nid,
                                      "name": display_name(graph.node(nid)), "reason": "branch"})
                            progressed = True
                        elif any(gate_of(d) for d in active_deps):
                            # behind a closed ⚖️ Decide gate: skipped, unbilled — not an error
                            gid = next(gate_of(d) for d in sorted(active_deps, key=order.index)
                                       if gate_of(d))
                            run.status = "skipped"
                            run.gated_by = gid
                            for g in gated:
                                if g["node_id"] == gid:
                                    g["skipped"].append(nid)
                            settled.add(nid)
                            progress({"type": "node-skipped", "node_id": nid,
                                      "name": display_name(graph.node(nid)),
                                      "reason": "gated", "gated_by": gid})
                            progressed = True
                        else:
                            fut = pool.submit(exec_node, nid, inbound)
                            pending[fut] = nid
                if not pending:
                    if len(settled) < len(order):
                        break  # nothing runnable left (should not happen: topo checked)
                    continue
                remaining = None
                if deadline is not None:
                    # Absolute deadline arithmetic can round the initial wait up.
                    remaining = min(timeout, max(0.0, deadline - time.monotonic()))
                done, _ = wait(list(pending.keys()), timeout=remaining,
                               return_when=FIRST_COMPLETED)
                if not done:
                    # deadline expired while nodes were in flight: reflect the
                    # timeout in the result NOW; the worker threads are left to
                    # finish in the pool but their results are discarded.
                    abandoned = True
                    # Tell those threads to stop, so they end in milliseconds
                    # instead of running on to their own node timeout (video:
                    # 600 s). cancel() also latches under the payments lock, so
                    # from here on no worker can open a NEW deposit — every
                    # deposit that will ever exist is already in the ledger and
                    # visible to the sweep below.
                    engine.cancel()
                    # A deposit the wallet already sent must stay traceable. The
                    # worker that sent it is abandoned and its exception reaches
                    # nobody, so name the payment in the node's error instead.
                    owed = {}
                    for p in engine.unredeemed_payments():
                        owed.setdefault(p["node_id"], []).append(p)
                    for fut, nid in list(pending.items()):
                        run = runs[nid]
                        run.status = "error"
                        run.error = "run timed out after %ss" % timeout
                        for p in owed.get(nid, ()):
                            _note_payment(run, p)
                        settled.add(nid)
                        progress({"type": "node-error", "node_id": nid,
                                  "name": display_name(graph.node(nid)),
                                  "error": run.error})
                    pending.clear()
                    continue  # the scheduling pass marks the rest timed out
                for fut in done:
                    nid = pending.pop(fut)
                    run = runs[nid]
                    node = graph.node(nid)
                    try:
                        out, secs = fut.result()
                        run.status = "done"
                        run.out = out
                        run.ms = int(secs * 1000)
                        progress({"type": "node-done", "node_id": nid,
                                  "name": display_name(node), "ms": run.ms,
                                  "cost_usd": run.cost_usd})
                    except DecideGateClosed as e:
                        # the decision ran and billed; "no" stops this branch on purpose
                        run.status = "gated"
                        run.out = e.out
                        yes = (e.decision or {}).get("yes")
                        run.gate = {"yes": yes, "message": str(e)}
                        gated.append({"node_id": nid, "name": display_name(node),
                                      "message": str(e), "yes": yes, "skipped": []})
                        progress({"type": "node-gated", "node_id": nid,
                                  "name": display_name(node), "message": str(e), "yes": yes,
                                  "cost_usd": run.cost_usd})
                    except Exception as e:  # noqa: BLE001 - collected per node
                        run.status = "error"
                        run.error = str(e)
                        progress({"type": "node-error", "node_id": nid,
                                  "name": display_name(node), "error": run.error})
                    settled.add(nid)
        except BaseException:
            # Ctrl-C/SystemExit (including one raised by a worker) must not join
            # an unbounded video poll or let queued nodes begin paid work.
            abandoned = True
            engine.cancel()
            raise
        finally:
            with lock:
                reports_closed = True
                if abandoned:
                    cost["exact"] = False  # in-flight paid work may report cost after return
            # after a timeout, do NOT block on in-flight nodes — return the
            # timed-out result promptly and let the threads drain in background
            pool.shutdown(wait=not abandoned)

        # ---- assemble result -------------------------------------------------
        for nid, run_id in engine.run_ids().items():
            if nid in runs:
                runs[nid].run_id = run_id
        # Catch any deposit that settled after the abandonment pass above, so no
        # sent XNO is left without a payment id in the result.
        for p in engine.unredeemed_payments():
            run = runs.get(p["node_id"])
            if run is not None and run.status == "error":
                _note_payment(run, p)
        outputs = {}
        failed_sinks = []
        gated_outputs = {}
        out_specs = derive_outputs(graph)
        for ospec in out_specs:
            run = runs.get(ospec.node_id)
            if run is not None and run.skip_reason == "branch":
                continue
            if run is not None and run.status == "skipped" and run.gated_by:
                gname = display_name(graph.node(run.gated_by))
                gated_outputs[ospec.key.strip().lower()] = gname
                gated_outputs[str(ospec.node_id).strip().lower()] = gname
                continue   # a gate said no: not a failure, just no value
            if run is not None and (run.status == "done" or (run.status == "gated" and run.out)):
                # ports[0] is normally the primary. A Custom Endpoint can
                # resolve another mode from its inputs after the run starts.
                primary = (ospec.ports[0] if ospec.ports
                           else NODE_TYPES[ospec.type]["outputs"][0][0])
                out = run.out or {}
                if ospec.type == "endpoint":
                    primary = endpoint_out_port(graph.node(ospec.node_id), emitted=out)[0]
                elif ospec.type == "render3d":
                    primary = "video" if "video" in out else "image"
                value = out.get(primary)
                outputs[ospec.key] = value
                outputs[ospec.node_id] = value
            else:
                failed_sinks.append((ospec, run))
        errors = [{"node_id": nid, "name": display_name(graph.node(nid)),
                   "message": runs[nid].error}
                  for nid in order if runs[nid].status == "error"]
        result = RunResult(outputs, runs, errors,
                           cost_usd=cost["total"],
                           cost_exact=cost["exact"],
                           remaining_balance=cost["balance"],
                           prompt_trims=prompt_trims,
                           payments=engine.payments(),
                           gated=gated, gated_outputs=gated_outputs)
        if failed_sinks:
            parts = []
            for ospec, run in failed_sinks:
                parts.append("%s (%s)" % (ospec.key, (run.error if run else None) or "did not run"))
            raise RunError("output node%s failed: %s"
                           % ("s" if len(failed_sinks) > 1 else "", "; ".join(parts)), result)
        return result
