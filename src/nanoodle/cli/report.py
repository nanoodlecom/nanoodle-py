"""Printing, and the JSON reports. Every report of `run` has the same keys, whether the run finished, failed
or never started.

Python's own spellings (node_id, payment_id) came first and stay beside the shared ones.
"""

import json
import math
import os
import re
import sys

from .. import MediaRef
from ..graph import display_name, output_ports

CONTRACT = 1
_NO_KEY = ("no API key — this workflow calls the NanoGPT API. Set NANOGPT_API_KEY, or pass --api-key K or "
           "--env-file PATH (get a key at https://nano-gpt.com), or use --pay for an accountless Nano invoice")


# ---- printing --------------------------------------------------------------------
# It cannot end a run. What reads our output can go away, or its disk can fill up, while a step
# that was paid for is still at work.

def _silence(stream):
    """Send what is still to come to nowhere, so that no later flush, at exit either, fails again."""
    try:
        nowhere = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(nowhere, stream.fileno())
        finally:
            os.close(nowhere)
        stream.flush()
    except (OSError, ValueError):
        pass


def _write(stream, text):
    """Whether ``text`` arrived."""
    if stream is None:      # closed before the program began
        return False
    try:
        try:
            stream.write(text)
        except UnicodeEncodeError:
            stream.write(text.encode("ascii", "backslashreplace").decode())
        stream.flush()
        return True
    except (OSError, ValueError):   # ValueError: the stream was closed
        _silence(stream)
        return False


def say(text=""):
    """A line on stderr."""
    _write(sys.stderr, "%s\n" % text)


def put(text):
    """Text on stdout. False when it got lost."""
    return _write(sys.stdout, text)


def finish():
    """Leave nothing in the streams that could fail when the program ends."""
    _write(sys.stdout, "")
    _write(sys.stderr, "")


# ---- values ----------------------------------------------------------------------

def _strict(value):
    """The same value without NaN and Infinity, which are not JSON. JavaScript writes null too."""
    if isinstance(value, dict):
        return {key: _strict(v) for key, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_strict(v) for v in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


def print_json(report):
    """Whether the report arrived on stdout."""
    return put(json.dumps(_strict(report), indent=2, allow_nan=False) + "\n")


def cli_message(error):
    """The library speaks to Python callers. Say the same thing in terms of the flags."""
    message = str(error)
    return _NO_KEY if message.startswith("no API key") else message


def run_error(error):
    return {"code": getattr(error, "code", None) or "error", "message": cli_message(error)}


def _camel(key):
    return re.sub(r"_([a-z])", lambda m: m[1].upper(), key)


def _both_spellings(entry):
    return {**{_camel(key): value for key, value in entry.items()}, **entry}


def _error_entry(entry):
    return _both_spellings({**entry, "code": entry.get("code") or "error"})


def _warning_entry(warning):
    """One of Workflow.warnings (a LoadWarning, or text a caller added) or of RunResult.notices."""
    if isinstance(warning, dict):
        code, message, node_id = warning["code"], warning["message"], warning.get("node_id")
        url = warning.get("url")
    else:
        code, message, node_id = getattr(warning, "code", "graph"), str(warning), getattr(warning, "node_id", None)
        url = None
    return {"code": code, "message": message, **({"nodeId": node_id} if node_id is not None else {}),
            **({"url": url} if url else {})}


def _node_entry(node, run):
    entry = {"status": run.status, "ms": run.ms, "costUsd": run.cost_usd, "error": run.error, "runId": run.run_id}
    for key, value in (("skipReason", run.skip_reason), ("gate", run.gate), ("gatedBy", run.gated_by),
                       ("thinking", (run.out or {}).get("thinking") if node.type == "llm" else None)):
        if value is not None:
            entry[key] = value
    return entry


def _result_entry(value, path):
    """Text as it is. Media as a saved file, or as the link when there is none: it may have been paid for."""
    if not isinstance(value, MediaRef):
        return value
    return {"url": None if path else value.url, "mime": value.mime, "file": path}


def run_report(wf, result, saved, error, notices=()):
    """``saved`` is the ResultSaver, ``error`` what made the run fail or None, ``notices`` are the program's own."""
    report = {"contract": CONTRACT, "outputs": {
        output.key: _result_entry(result.outputs.get(output.key), saved.outputs.get(output.key))
        for output in wf.outputs}}
    if saved.extras:
        report["extraOutputs"] = {
            node_id: {port: None if saved.lost(node_id, port) else _result_entry(*result_and_path)
                      for port, result_and_path in ports.items()}
            for node_id, ports in saved.extras.items()}
    if saved.frame_files:
        report["frameFiles"] = saved.frame_files
    if saved.step_files:
        report["stepFiles"] = saved.step_files
    report.update({
        "costUsd": result.cost_usd, "costExact": result.cost_exact, "remainingBalance": result.remaining_balance,
        "errors": [_error_entry(e) for e in [*result.errors, *saved.errors]],
        # closed ⚖️ Decide gates — a deliberate stop, not a failure (exit 0)
        "gated": [_both_spellings(g) for g in result.gated],
        "promptTrims": [_both_spellings(t) for t in result.prompt_trims],
        # every x402 deposit this run asked for: the one thing a caller cannot find out again
        "payments": [_both_spellings(p) for p in result.payments],
        "warnings": [_warning_entry(w) for w in [*wf.warnings, *notices, *result.notices]],
        "runError": run_error(error) if error is not None else None,
        "nodes": {node_id: _node_entry(wf.graph.node(node_id), run) for node_id, run in result.nodes.items()}})
    return report


def refused_report(error, wf=None):
    """The report of a run that never started: nothing was sent and nothing was billed."""
    node_id = getattr(error, "node_id", None)
    node = wf.graph.node(node_id) if wf else None
    failure = run_error(error)
    return {"contract": CONTRACT, "outputs": dict.fromkeys(o.key for o in wf.outputs) if wf else {},
            "costUsd": 0.0, "costExact": True, "remainingBalance": None,
            "errors": [_error_entry({"node_id": node_id, "name": display_name(node) if node else None, **failure})],
            "gated": [], "promptTrims": [], "payments": [],
            "warnings": [_warning_entry(w) for w in wf.warnings] if wf else [],
            "runError": failure, "nodes": {}}


# ---- inspect ---------------------------------------------------------------------

def _spec_entry(wf, spec, *keys):
    node = wf.graph.node(spec.node_id)
    entry = {"key": spec.key, "nodeId": spec.node_id, "field": spec.field, "kind": spec.kind, "label": spec.label}
    for name in keys:
        entry[name] = getattr(spec, name)
    if spec.default is not None or (node.type in ("motiondirector", "artdirector") and spec.field == "target"):
        entry["def"] = spec.default
    if spec.options is not None:
        entry["options"] = spec.options
    return {**entry, "title": display_name(node)}


def _setting_entry(wf, spec):
    entry = _spec_entry(wf, spec)
    for name in ("open", "min", "max", "when", "locked"):
        value = getattr(spec, name)
        if value is not None and value is not False:
            entry[name] = value
    return entry


def inspect_report(wf):
    return {"contract": CONTRACT,
            "inputs": [_spec_entry(wf, s, "optional") for s in wf.inputs],
            "outputs": [{"key": o.key, "nodeId": o.node_id, "type": o.type,
                         "ports": [{"name": port, "type": kind} for port, kind in output_ports(o.type, o.ports)]}
                        for o in wf.outputs],
            "settings": [_setting_entry(wf, s) for s in wf.settings],
            "nodes": [{"id": n.id, "type": n.type, "name": n.name} for n in wf.graph.nodes.values()],
            "warnings": [_warning_entry(w) for w in wf.warnings]}


def failed_inspect_report(error):
    return {"contract": CONTRACT, "inputs": [], "outputs": [], "settings": [], "nodes": [], "warnings": [],
            "runError": run_error(error)}
