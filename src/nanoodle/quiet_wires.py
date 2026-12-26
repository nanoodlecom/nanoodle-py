"""Wires that arrive but have nothing to say to the field they are wired to."""

from .endpoint import endpoint_resolve_target
from .fields import is_blank
from .graph import is_field_wire, optional_node


def _field_of(node, link, feeds_prompt):
    """The field whose typed value this wire replaces, None for a data input."""
    port = link.to_port
    if port == "text" and feeds_prompt:
        return "prompt"
    address = node.type == "endpoint" and port in ("url", "mode")
    return port if address or is_field_wire(node, link) else None


def without_quiet_wires(node, supplied, source_of):
    """The links that replace what is typed in the step, or feed its inputs. The value typed there stays for

    - one from an optional Text step that was left empty
    - one from the yes or no of a Decide that had no text to pass on, only its answer. It says whether
      the step runs. Where nothing is typed, the answer goes in.

    A data input has nothing typed below it, so it takes what comes. Two are different: the prompt of a
    custom endpoint is also its text input, and a Decide does not judge the answer of another one.

    ``supplied`` are the links that brought a value, ``source_of(node id)`` is the (node, out) before.
    """
    brought = {link.to_port: source_of(link.from_node)[1].get(link.from_port) for link in supplied}
    target = {port: brought.get(port) for port in ("url", "mode")}
    feeds_prompt = (node.type == "endpoint" and "text" in brought
                    and endpoint_resolve_target(node, target)["mode"] != "json")

    def speaks(link):
        field = _field_of(node, link, feeds_prompt)
        source, out = source_of(link.from_node)
        if source.type == "text" and optional_node(source) and is_blank(out.get("text")):
            return field is None
        decision = out.get("decision") or {}
        if not (source.type == "decide" and decision.get("bare") and link.from_port == decision.get("branch")):
            return True
        if node.type == "decide" and link.to_port == "text":
            return False
        typed = None if field is None else node.fields.get(field)
        return field is None or not (field in node.typed or (isinstance(typed, str) and not is_blank(typed)))
    return [link for link in supplied if speaks(link)]
