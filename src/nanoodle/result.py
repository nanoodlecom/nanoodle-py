"""What a run returns: a record per step, and the outputs, errors and cost of the whole."""

from typing import Any, Optional

from .endpoint import endpoint_out_port
from .errors import GatedOutputError
from .graph import outputs_of
from .unset import folded


# The steps that need not fill their first output, which only the run knows.
_FILLS_SOME = ("render3d", "model3d", "splitsong", "videosound", "compare")


def main_port(node, out):
    """The port of ``out``, a step's results, that is the step's output. It is the first one its
    type declares, except where a wire or a setting decides what the step makes."""
    if node.type == "endpoint":
        return endpoint_out_port(node, emitted=out)[0]
    ports = [port for port, _type in outputs_of(node)]
    made = [port for port in ports if port in out] if node.type in _FILLS_SOME else ()
    return (made or ports)[0]


class NodeRun(object):
    """Per-node run record: status ('done'|'error'|'gated'|'skipped'), out, error, code, cost, ms.

    'gated': a ⚖️ Decide yes/no gate that answered no. It ran and billed, ``out`` holds its
    answer ({"text": "no", "decision": ...}) and ``gate`` is {"yes", "message"}. Not an error.
    'skipped' with ``gated_by`` = that Decide node's id: downstream of a closed gate — never
    ran, never billed. (Comment nodes are 'skipped' with gated_by None.)

    ``skip_reason`` says why a step was skipped: 'gated', 'branch' (a yes or no routed the run elsewhere,
    its "run only if" said no, or a custom endpoint returned another kind of result) or 'error' (it failed
    and its ``onError`` is "skip": ``error`` and ``code`` are kept and the run goes on without its output).
    None for a comment.
    """

    __slots__ = ("status", "out", "error", "code", "cost_usd", "ms", "gate", "gated_by", "skip_reason",
                 "run_id")

    def __init__(self) -> None:
        self.status: str = "pending"
        self.out: Optional[dict] = None
        self.error: Optional[str] = None
        self.code: Optional[str] = None          # the shared error code of ``error``, when it has one
        self.cost_usd: Optional[float] = None
        self.ms: Optional[int] = None
        self.gate: Optional[dict] = None
        self.gated_by: Optional[str] = None
        self.skip_reason: Optional[str] = None
        # The provider's job id for an async video, 3D or audio step, once the
        # paid submit returned it. A step that timed out or was abandoned keeps
        # it, so the job that may still finish (and bill) can be found.
        self.run_id: Optional[str] = None

    def __repr__(self):
        extra = ""
        if self.gate is not None:
            extra = ", gate=%r" % (self.gate,)
        if self.gated_by is not None:
            extra += ", gated_by=%r" % (self.gated_by,)
        return "NodeRun(status=%r, error=%r, cost_usd=%r, ms=%r%s)" % (
            self.status, self.error, self.cost_usd, self.ms, extra)


class RunResult(object):
    """What a run made and what it cost.

    ``result["Image"]`` is an output by its key or step ID: text, or a MediaRef for media.
    ``errors`` can hold entries on a run that succeeded, for steps no output needed.
    ``cost_exact`` is False when a request that can bill was sent and no price came back.
    """

    def __init__(self, outputs: dict[str, Any], nodes: dict[str, NodeRun], errors: list[dict],
                 cost_usd: float, cost_exact: bool, remaining_balance: Optional[float],
                 prompt_trims: Optional[list[dict]] = None, payments: Optional[list[dict]] = None,
                 gated: Optional[list[dict]] = None, gated_outputs: Optional[dict[str, str]] = None,
                 notices: Optional[list[dict]] = None) -> None:
        self.outputs = outputs                    # friendly key AND node-id key -> value
        self.nodes = nodes                        # node id -> NodeRun
        self.errors = errors                      # [{node_id, name, code, message}] in topological order — never gates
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
        # what a step left out of its request or sent otherwise than wired or set, and files that
        # got lost: [{code, message, node_id, name}], code "input-dropped", "setting-dropped",
        # "image-resized", "audio-trimmed" or "download".
        self.notices = notices or []
        # x402 deposits this run asked the wallet to send (empty on a keyed run):
        # [{node_id, payment_id, amount, pay_to, explorer_url, trace, status,
        #   send_error, redeemed}]. status is "sending" | "sent" | "failed" —
        # see Engine.payments(). redeemed is True only when the request the
        # deposit paid for came back 2xx.
        self.payments = payments or []

    def __getitem__(self, key: str) -> Any:
        if key in self.outputs:
            return self.outputs[key]
        normalized = folded(key)
        for k in self.outputs:
            if folded(k) == normalized:
                return self.outputs[k]
        gate = self._gated_outputs.get(normalized)
        if gate is not None:
            raise GatedOutputError(
                "output %r was skipped — the gate %r answered no, so it never ran "
                "(see result.gated)" % (key, gate))
        raise KeyError("no output %r — available: %s" % (key, ", ".join(sorted(map(str, self.outputs)))))

    def get(self, key: str, default: Any = None) -> Any:
        """The output, or ``default`` when the run has none under this key."""
        try:
            return self[key]
        except KeyError:
            return default

    def __contains__(self, key: object) -> bool:
        return self.get(key, _MISSING) is not _MISSING

    def __repr__(self):
        return "RunResult(outputs=%r, cost_usd=%r, errors=%d)" % (
            sorted(self.outputs, key=str), self.cost_usd, len(self.errors))


_MISSING = object()
