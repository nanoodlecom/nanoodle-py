"""Exception types for the nanoodle workflow executor."""


class NanoodleError(Exception):
    """Base class for every error raised by this library.

    ``code`` is a short, stable word for the kind of failure ("no-key",
    "http", "timeout", ...), the same in the JavaScript, Python and Rust
    executors: match on it, not on the message. None when the failure has no
    code of its own. ``status`` is the HTTP status when a server answered.
    ``node_id`` and ``node_name`` name the step to blame when a run is refused
    before it starts and one step is the reason.
    """

    code = None
    status = None
    node_id = None
    node_name = None

    def __init__(self, message="", code=None, status=None, node_id=None, node_name=None):
        super().__init__(message)
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status
        if node_id is not None:
            self.node_id, self.node_name = node_id, node_name


class UnsupportedNodeError(NanoodleError):
    """Raised at run start when the graph contains a node this library cannot execute.

    Raised BEFORE any network call is made (fail fast, before spending).
    """

    code = "unknown-node-type"

    def __init__(self, node_id, node_type, message):
        super().__init__(message)
        self.node_id = node_id
        self.node_type = node_type


class RunError(NanoodleError):
    """Raised by Workflow.run() when a sink (output) node failed.

    Carries the partial results in ``.result`` (a RunResult): every node that
    did complete keeps its output, cost and timing there. ``code`` is "timeout"
    or "cancelled" when the run was stopped, else the code of the first step
    that failed by itself.
    """

    def __init__(self, message, result, code=None):
        super().__init__(message, code)
        self.result = result


class GatedOutputError(NanoodleError, KeyError):
    """RunResult[key] for an output a closed ⚖️ Decide gate skipped (it never ran).

    A KeyError too, so ``result.get(key)`` / ``key in result`` behave as for any absent output.
    """

    code = "gated"

    def __str__(self):
        return Exception.__str__(self)   # KeyError would repr() the message
