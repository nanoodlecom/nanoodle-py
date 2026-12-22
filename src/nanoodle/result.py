"""What a run returns: a record per step, and the outputs, errors and cost of the whole."""

from .errors import GatedOutputError


class NodeRun(object):
    """Per-node run record: status ('done'|'error'|'gated'|'skipped'), out, error, code, cost, ms.

    'gated': a ⚖️ Decide yes/no gate that answered no. It ran and billed, ``out`` holds its
    answer ({"text": "no", "decision": ...}) and ``gate`` is {"yes", "message"}. Not an error.
    'skipped' with ``gated_by`` = that Decide node's id: downstream of a closed gate — never
    ran, never billed. (Comment nodes are 'skipped' with gated_by None.)

    ``skip_reason`` says why a step was skipped: 'gated', 'branch' (a Decide route not taken)
    or 'error' (it failed and its ``onError`` is "skip": ``error`` and ``code`` are kept and the
    run goes on without its output). None for a comment.
    """

    __slots__ = ("status", "out", "error", "code", "cost_usd", "ms", "gate", "gated_by", "skip_reason",
                 "run_id")

    def __init__(self):
        self.status = "pending"
        self.out = None
        self.error = None
        self.code = None          # the shared error code of ``error``, when it has one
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


class RunResult(object):
    def __init__(self, outputs, nodes, errors, cost_usd, cost_exact, remaining_balance,
                 prompt_trims=None, payments=None, gated=None, gated_outputs=None, notices=None):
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
        # what a step left out of its request because the model does not take it:
        # [{code, message, node_id, name}], code "input-dropped".
        self.notices = notices or []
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
