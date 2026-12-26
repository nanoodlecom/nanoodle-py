"""What is known before a run about the wires into "run only if" that are no yes or no. How a run reads them:
branches.py."""

from .branches import takes_run_if
from .fields import is_blank
from .graph import outputs_of
from .input_wires import can_omit_output
from .media import as_url
from .missing_outputs import MAY_LACK
from .planned_settings import UNKNOWN, sure_text
from .requirements import UPLOAD_FIELDS


def opens_run_if(link, graph, wires):
    """Does this wire open "run only if"? True or False when that is sure, None when only the run can tell."""
    source, port = graph.node(link.from_node), link.from_port
    if source.fields.get("onError") == "skip":
        return None
    if takes_run_if(source.type):
        # Most files are there when their step has finished. A text can be blank.
        main, kind = next(iter(outputs_of(source)), (None, None))
        sure = main == port and kind != "text" and not can_omit_output(source, port) and source.type not in MAY_LACK
        return True if sure else None
    if wires.inbound(source.id):
        return None
    if source.type in UPLOAD_FIELDS and port != "text":
        held = as_url(source.fields.get(UPLOAD_FIELDS[source.type]))
    else:
        held = sure_text(source, port, source.fields, False)
    return None if held is UNKNOWN else not is_blank(held)
