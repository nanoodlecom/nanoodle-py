"""Exception types for the nanoodle workflow executor."""

from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from .result import RunResult


class NanoodleError(Exception):
    """Base class for every error raised by this library.

    ``code`` is a short, stable word for the kind of failure ("no-key",
    "http", "timeout", ...), the same in the JavaScript, Python and Rust
    executors: match on it, not on the message. None when the failure has no
    code of its own. ``status`` is the HTTP status when a server answered.
    ``node_id`` and ``node_name`` name the step to blame when a run is refused
    before it starts and one step is the reason. ``payment_id`` is the x402 payment a failed
    request belongs to. ``url`` is the link of a result that could not be fetched. It may be
    signed, so it is in no message: keep it private.
    """

    code: Optional[str] = None
    status: Optional[int] = None
    node_id: Optional[str] = None
    node_name: Optional[str] = None
    payment_id: Optional[str] = None
    url: Optional[str] = None

    def __init__(self, message: str = "", code: Optional[str] = None, status: Optional[int] = None,
                 node_id: Optional[str] = None, node_name: Optional[str] = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status
        if node_id is not None:
            self.node_id, self.node_name = node_id, node_name


class MediaProgramStopped(NanoodleError):
    """A signal may have stopped a media program. A failure unless the run was stopped too."""

    code = "media-failed"


class UnsupportedNodeError(NanoodleError):
    """Raised at run start when the graph contains a node this library cannot execute.

    Raised BEFORE any network call is made (fail fast, before spending).
    """

    code = "unknown-node-type"

    def __init__(self, node_id: str, node_type: str, message: str) -> None:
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

    def __init__(self, message: str, result: "RunResult", code: Optional[str] = None) -> None:
        super().__init__(message, code)
        self.result = result


class GatedOutputError(NanoodleError, KeyError):
    """RunResult[key] for an output a closed ⚖️ Decide gate skipped (it never ran).

    A KeyError too, so ``result.get(key)`` / ``key in result`` behave as for any absent output.
    """

    code = "gated"

    def __str__(self) -> str:
        return Exception.__str__(self)   # KeyError would repr() the message


class LoadWarning(str):
    """One entry of ``Workflow.warnings``: the text itself, with the shared ``code`` of the
    problem ("media-placeholder", "cycle", ...) and the ``node_id`` it is about, if any."""

    code: str
    node_id: Optional[str]

    def __new__(cls, message: str, code: str, node_id: Optional[str] = None) -> "LoadWarning":
        self = super().__new__(cls, message)
        self.code, self.node_id = code, node_id
        return self


def file_error_code(error: OSError) -> str:
    """The shared code for a file that could not be read: it is missing, or it is there and
    unusable (a folder, no permission)."""
    return "file-not-found" if isinstance(error, FileNotFoundError) else "file-unreadable"
