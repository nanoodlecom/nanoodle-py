"""Workflow: load a noodle-graph.json save and re-execute it against NanoGPT."""

import json
import math
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any, Optional, Union

from .engine import MAX_POLL_FAILURES, Engine
from .errors import LoadWarning, NanoodleError
from .fields import timeout_ms as read_timeout_ms
from .graph import Graph, Node, materialize, parse_graph_json
from .inputs import fixed_setting_options   # noqa: F401 - imported from here by callers
from .estimate import Estimate, estimate_graph_cost
from .iodef import InputSpec, OutputSpec, SettingSpec, derive_inputs, derive_outputs, derive_settings
from .model_lists import with_model_lists
from .paid_parts import PaidParts
from .preflight import check_access, check_films, check_programs, check_sounds, plan_run
from .result import NodeRun, RunResult   # noqa: F401 - imported from here by callers
from .scheduler import DEFAULT_MAX_CONCURRENCY, GraphRun
from .share import decode_share_url, is_share_ref
from .transport import check_api_key, check_base_url, default_http, resolve_api_key
from .x402 import assert_payment_option

# Not used here. These could be imported from this module in 0.9 and still can.
from .branches import plan_branches   # noqa: F401
from .decide import DecideGateClosed   # noqa: F401
from .endpoint import endpoint_out_port   # noqa: F401
from .errors import GatedOutputError, RunError, UnsupportedNodeError   # noqa: F401
from .graph import (NODE_TYPES, display_name, locked_node, topo_order, wire_issue,   # noqa: F401
                    wired_frames_floor)
from .input_wires import competing_input_issues   # noqa: F401
from .iodef import resolve_input_key, resolve_setting_key   # noqa: F401
from .media import MEDIA_INLINE_MAX, MediaRef, make_data_url   # noqa: F401
from .prompt_caps import learn_prompt_cap, with_fitted_prompt   # noqa: F401


class Workflow(object):
    """A loaded nanoodle workflow (the downloadable noodle-graph.json save).

    >>> wf = Workflow.load("noodle-graph.json", api_key="...")
    >>> result = wf.run({"Text": "a cozy ramen shop"})
    >>> result["Image"].save("out.png")

    ``warnings`` lists what looked wrong while loading: text with a ``code`` and a ``node_id``.
    """

    def __init__(self, data: Mapping[str, Any], api_key: Optional[str] = None,
                 base_url: str = "https://nano-gpt.com", http: Optional[Callable[..., Any]] = None,
                 poll_intervals: Optional[Mapping[str, float]] = None,
                 timeouts: Optional[Mapping[str, Optional[float]]] = None,
                 payment: Optional[Callable[[dict], Any]] = None,
                 catalog: Optional[Mapping[str, list]] = None,
                 max_poll_failures: int = MAX_POLL_FAILURES, parts: Optional[PaidParts] = None) -> None:
        """``data`` is a parsed save. ``load`` and ``from_dict`` pass their options on to here.

        ``api_key``: None reads $NANOGPT_API_KEY, "" is no key. ``payment``: called with a Nano
        invoice for each paid request of a run without a key. ``http``: sends the requests in
        place of the built-in transport. ``poll_intervals`` and ``timeouts`` are in seconds, by
        kind of job ("video", "model3d", "audio"); ``timeouts["submit"]`` limits one request that
        can bill. ``catalog``: NanoGPT's model lists by kind. A run asks for one only when a wire into a setting
        or a voice sample needs it.
        ``max_poll_failures``: failed status checks in a row before a job is given up on.
        ``parts``: where the paid parts of long texts and recordings are kept until their step is done. None keeps
        them in memory for this Workflow. A PaidParts can be shared by several, and a PartsFolder outlives the process.
        """
        self.warnings: list[str] = []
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
        # Failed status checks in a row before a running job is given up on.
        self.max_poll_failures = max_poll_failures
        # opt-in raw model-catalog data ({"audio": [...]}). Loading, inspecting and estimating
        # never fetch any.
        self.catalog = catalog
        # Prompt character caps learned from live 400s ("kind:id" -> cap), on top of the
        # probed table in prompt_caps.py. Per-instance and in memory: a run that hits an
        # unknown model's limit teaches the next run of the same Workflow, which is where
        # a retry actually happens.
        self._prompt_caps = {}
        self._parts = PaidParts() if parts is None else parts
        self._input_lists = None      # (inputs, unlisted ones), set together: runs may share a Workflow
        self._outputs = None
        self._settings = None

    # ---- constructors -------------------------------------------------------

    @classmethod
    def load(cls, src: str, **opts: Any) -> "Workflow":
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
                wf.warnings.insert(0, LoadWarning(
                    "share link was damaged (usually a copy/paste artifact) — recovered the "
                    "graph's nodes and wires best-effort; re-copy the link from the editor "
                    "for a pristine version", "share-link-recovered"))
            return wf
        with open(src, "r", encoding="utf-8") as f:
            try:
                data = f.read()
            except UnicodeDecodeError as error:
                raise NanoodleError("workflow file must be UTF-8 — invalid bytes at offset %d" % error.start,
                                    code="invalid-json") from error
        return cls(parse_graph_json(data), **opts)

    @classmethod
    def from_dict(cls, data: Union[Mapping[str, Any], str], **opts: Any) -> "Workflow":
        """Load a workflow from a parsed dict or a JSON string. Options as in the constructor."""
        if isinstance(data, str):
            data = parse_graph_json(data)
        return cls(data, **opts)

    # ---- public interface ---------------------------------------------------

    @property
    def inputs(self) -> list[InputSpec]:
        """What a run accepts, in the order the app shows it. ``key`` names an input for run()."""
        return self._all_inputs()[0]

    @property
    def outputs(self) -> list[OutputSpec]:
        """What a run returns: one entry per step that no other step uses."""
        if self._outputs is None:
            self._outputs = derive_outputs(self.graph)
        return self._outputs

    @property
    def settings(self) -> list[SettingSpec]:
        """What ``settings=`` of run() can override: models, sizes, switches and so on."""
        if self._settings is None:
            self._settings = derive_settings(self.graph)
        return self._settings

    def estimate(self, catalogs: Optional[Mapping[str, list]] = None, strict: bool = False) -> Estimate:
        """USD forecast for one run, from a caller-supplied catalog. Nothing is fetched.

        ``catalogs`` defaults to the catalog passed at construction. Each billable
        node is in ``items`` with the basis of its price: "catalog" when the
        catalog prices exactly what the run requests, "guess" (with
        ``guesses`` saying why) when the estimate had to assume something.
        ``strict=True`` counts guessed nodes as unpriced instead, for a server
        that charges strangers. Local nodes are free. An untouched video audio
        switch is priced at the catalog default.
        """
        return estimate_graph_cost(self.graph, self.catalog if catalogs is None else catalogs,
                                   strict=strict)

    def check_balance(self) -> Optional[float]:
        """The balance of the API key's account in USD, asked from NanoGPT."""
        engine = self._make_engine(None)
        check_api_key(self._api_key)
        check_base_url(engine.base_url)
        resp = engine._post_json("/api/check-balance", {})
        j = json.loads(resp.text())
        return float(j.get("usd_balance")) if j.get("usd_balance") is not None else None

    # ---- run ----------------------------------------------------------------

    def run(self, inputs: Any = None, settings: Optional[Mapping[str, Any]] = None,
            timeout: Optional[float] = None, on_progress: Optional[Callable[[dict], Any]] = None, *,
            cancel: Any = None, max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
            timeout_ms: Optional[float] = None) -> RunResult:
        """Run the workflow and return a RunResult. Raises RunError (with ``.result``)
        when an output could not be made or the run was stopped.

        ``inputs`` maps the keys in ``Workflow.inputs`` to text, a MediaRef or a media URL; a
        workflow with one required input takes the bare value. ``settings`` maps the keys in
        ``Workflow.settings`` to values. ``on_progress`` is called with a dict per event,
        whose "type" is node-start, node-done, node-error and so on.
        ``timeout`` is in seconds; None means no limit and 0 starts no work.
        ``timeout_ms`` is the same limit as the ``timeoutMs`` of the other executors
        and of a step: milliseconds, where 0 and None mean no limit. The nearer one applies.
        ``cancel`` is a threading.Event, or anything with ``is_set()``: once set, the
        run ends promptly and reports what it already paid for.
        ``max_concurrency`` is how many steps may be in flight at once.
        """
        limit = _run_seconds(timeout, timeout_ms)
        if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int) or max_concurrency < 1:
            raise NanoodleError("max_concurrency must be a whole number of 1 or more", code="invalid-setting")
        if cancel is not None and not callable(getattr(cancel, "is_set", None)):
            raise NanoodleError("cancel must be a threading.Event or an object with is_set()",
                                code="invalid-setting")
        deadline = None if limit is None else time.monotonic() + limit
        catalog, engine = self.catalog, self._make_engine(None)
        values = {"specs": self.inputs, "unlisted": self._unlisted_inputs, "setting_specs": self.settings,
                  "inputs": self._normalize_inputs(inputs), "settings": settings, "base_url": engine.base_url,
                  "prompt_caps": self._prompt_caps}
        plan = plan_run(self._copy_graph(), catalog=catalog, **values)
        check_access(plan.graph, bool(self._api_key) or self._payment is not None, self._api_key, engine.base_url)
        check_programs(plan.steps, catalog, deadline, cancel)
        check_films(plan.steps, deadline, cancel)
        if plan.missing:
            engine.set_run_deadline(deadline, limit)
            catalog = with_model_lists(engine, catalog, plan.missing, cancel)
            if not engine.cancelled():      # else the run ends before its first step
                plan = plan_run(self._copy_graph(), catalog=catalog, is_last=True, **values)
                check_programs(plan.steps, catalog, deadline, cancel)
        check_sounds(plan.steps, catalog, deadline, cancel)
        return GraphRun(plan.graph, plan.order, plan.wires, self._make_engine, catalog=catalog,
                        prompt_caps=self._prompt_caps, parts=self._parts, asked_lists=plan.missing,
                        on_progress=on_progress, timeout=limit,
                        deadline=deadline, cancel=cancel, max_concurrency=max_concurrency).run()

    # ---- internals ------------------------------------------------------------

    @property
    def _unlisted_inputs(self):
        return self._all_inputs()[1]

    def _all_inputs(self):
        if self._input_lists is None:
            unlisted = []
            self._input_lists = derive_inputs(self.graph, self.catalog, unlisted), unlisted
        return self._input_lists

    def _make_engine(self, on_progress):
        return Engine(self._api_key, self.base_url, self.http,
                      poll_intervals=self.poll_intervals, timeouts=self.timeouts,
                      max_poll_failures=self.max_poll_failures,
                      on_progress=on_progress, payment=self._payment)

    def _copy_graph(self):
        """This run's own nodes and field maps. Values are shared: no run changes one in
        place, and a field can hold megabytes of media."""
        nodes = {nid: Node(n.id, n.type, dict(n.fields), n.name) for nid, n in self.graph.nodes.items()}
        return Graph(nodes, list(self.graph.links), list(self.graph.warnings))

    def _normalize_inputs(self, inputs):
        if inputs is None or isinstance(inputs, dict):
            return inputs
        # bare scalar: allowed when the workflow has exactly one required input
        required = [s for s in self.inputs if not s.optional]
        if len(required) == 1:
            return {required[0].key: inputs}
        raise NanoodleError(
            "a bare input value needs a workflow with exactly one required input — "
            "this one has %d (%s); pass a dict instead"
            % (len(required), ", ".join(s.key for s in required) or "none"), code="invalid-input")


def _run_seconds(timeout, timeout_ms):
    """The run's time limit in seconds, or None."""
    if timeout is not None:
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not 0 <= timeout < math.inf):
            raise NanoodleError("timeout must be a finite non-negative number of seconds or None",
                                code="invalid-timeout")
        if timeout > threading.TIMEOUT_MAX:
            raise NanoodleError("timeout cannot exceed %s seconds on this platform"
                                % threading.TIMEOUT_MAX, code="invalid-timeout")
    limit_ms = read_timeout_ms(timeout_ms, "timeout_ms")
    limits = [seconds for seconds in (timeout, limit_ms and limit_ms / 1000.0) if seconds is not None]
    return min(limits) if limits else None
