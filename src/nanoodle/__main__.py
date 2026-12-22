"""CLI: python -m nanoodle run|inspect graph.json [...]

  python -m nanoodle inspect graph.json
  python -m nanoodle run graph.json --input Text="a cozy ramen shop" \
      --input n2.system=@sys.txt --set n3.size=2k --out ./out [--json]

A file or a full #g=, #j= or #a= share link decodes locally. Short links
need a lookup. In Bash, read the whole link and inspect it before running.

  read -r link
  python -m nanoodle inspect "$link"
"""

import argparse
import json
import os
import re
import signal
import sys
import tempfile
import threading

from . import (MediaRef, NanoodleError, RunError, Workflow, __version__,
               media_from_file)
from .media import MODEL_FILE_MIMES
from ._step_files import place_file, save_steps, select_steps
from .workflow import fixed_setting_options

_MEDIA_EXT = re.compile(
    r"\.(png|apng|jpe?g|gif|webp|bmp|avif|ico|cur|mp3|wav|ogg|oga|opus|flac|aac|m4a|mp4|webm|mov)$", re.I)


def _parse_kv(pairs, what):
    out = {}
    for item in pairs or []:
        if "=" not in item:
            raise NanoodleError("bad --%s %r — expected NAME=VALUE" % (what, item))
        key, _, value = item.partition("=")
        if value.startswith("@"):
            path = value[1:]
            try:
                if os.path.splitext(path)[1].lower() in MODEL_FILE_MIMES or _MEDIA_EXT.search(path):
                    out[key] = media_from_file(path)
                else:
                    with open(path, "r", encoding="utf-8") as f:
                        out[key] = f.read()
            except OSError as e:
                raise NanoodleError("cannot read --%s file %r: %s" % (what, path, e.strerror or e)) from None
            except UnicodeDecodeError as e:
                raise NanoodleError(
                    "--%s file %r is not UTF-8 text (invalid bytes at offset %d). Media files "
                    "need a media extension such as .png, .mp3 or .mp4" % (what, path, e.start)) from None
        else:
            out[key] = value
    return out


def _load_env_file(path):
    """Load KEY=VALUE lines (.env style) into os.environ; existing env wins."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except OSError as e:
        raise NanoodleError("cannot read --env-file %r: %s" % (path, e.strerror or e))
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.startswith("export "):
            key = key[len("export "):]
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _fmt_default(v):
    if v is None:
        return ""
    v = str(v)
    return v if len(v) <= 48 else v[:45] + "..."


_MEDIA_INPUT_KINDS = ("image", "audio", "video", "model3d")


def _fmt_media_default(v, kind):
    """Summarize a media default instead of echoing base64 (data: URLs run to megabytes)."""
    s = str(v)
    if s.lower().startswith("data:"):
        mime = s[5:].split(";", 1)[0].split(",", 1)[0] or kind
        size = len(s)
        human = "%.1f MB" % (size / 1048576.0) if size >= 1048576 else "%d KB" % max(1, size // 1024)
        return "prefilled inline %s (%s)" % (mime, human)
    return "prefilled %s" % _fmt_default(s)


def _video_catalog(args):
    """Accept a saved public endpoint response or its data array, without a fetch."""
    path = getattr(args, "video_models", None)
    if path is None:
        return None
    try:
        with open(path, encoding="utf-8") as src:
            data = json.load(src)
    except (ValueError, OSError):
        raise NanoodleError("Could not read --video-models. Supply a local JSON file from /api/v1/video-models.") from None
    rows = data.get("data") if isinstance(data, dict) else data
    if (not isinstance(rows, list) or not rows
            or any(not isinstance(row, dict) or not isinstance(row.get("id"), str)
                   or not row["id"].strip() for row in rows)
            or not any(isinstance(row.get("supported_parameters"), dict)
                       and isinstance(row["supported_parameters"].get("parameters"), dict)
                       for row in rows)):
        raise NanoodleError("Invalid --video-models file. Save the JSON response from /api/v1/video-models.")
    return {"video": rows}


def cmd_inspect(args):
    wf = Workflow.load(args.graph, api_key=args.api_key or "unused-for-inspect", catalog=_video_catalog(args))
    for w in wf.warnings:
        print("warning: %s" % w, file=sys.stderr)
    print("Inputs:")
    for s in wf.inputs:
        bits = ["  %-24s %s.%s  kind=%s" % (s.key, s.node_id, s.field, s.kind)]
        if s.optional:
            bits.append("optional")
        if s.default:
            bits.append(_fmt_media_default(s.default, s.kind) if s.kind in _MEDIA_INPUT_KINDS
                        else "default=%r" % _fmt_default(s.default))
        elif s.kind in _MEDIA_INPUT_KINDS and not s.optional:
            bits.append('required — supply: --input "%s=@file"' % s.key)
        if s.options:
            bits.append("options=%s" % "|".join(s.options))
        print("  ".join(bits))
    if not wf.inputs:
        print("  (none)")
    print("Outputs:")
    for o in wf.outputs:
        print("  %-24s %s  type=%s  ports=%s" % (o.key, o.node_id, o.type, ",".join(o.ports)))
    if not wf.outputs:
        print("  (none)")
    print("Settings:")
    for s in wf.settings:
        line = "  %-24s kind=%s" % (s.key, s.kind)
        if s.default not in (None, ""):
            line += "  current=%r" % _fmt_default(s.default)
        options = fixed_setting_options(s)
        if options:
            line += "  options=%s" % "|".join(options)
        elif s.kind == "boolean":
            line += "  options=true|false"
        print(line)
    if not wf.settings:
        print("  (none)")
    print("Nodes:")
    for node in wf.graph.nodes.values():
        from .graph import display_name
        print("  %-6s %-12s %s" % (node.id, node.type, display_name(node)))
    return 0


def _output_save_error(output, error):
    return {"node_id": output.node_id, "name": output.key,
            "message": "could not save output %r — %s" % (output.key, error)}


def _sprite_videos(result, outputs):
    # Read actual output ports. A moving sheet creates a video even with
    # turntable off, while a single pose can produce just the poster.
    videos = {}
    for output in outputs:
        if output.type == "sprite-stack-render" and isinstance(result.outputs.get(output.key), MediaRef):
            video = result.nodes[output.node_id].out.get("video")
            if isinstance(video, MediaRef):
                videos[output.node_id] = video
    return videos


def _save_outputs(result, outputs, out_dir, videos):
    try:
        os.makedirs(out_dir, exist_ok=True)
    except (OSError, ValueError) as error:
        return {}, {}, [{"node_id": None, "name": None,
                     "message": "could not create output directory %r — %s" % (out_dir, error)}]
    errors = []
    media = []
    secondary = []
    frame_files = {}
    for output in outputs:
        value = result.outputs.get(output.key)
        if isinstance(value, MediaRef):
            safe = re.sub(r"[^A-Za-z0-9._-]+", "_", output.key).strip("_") or "output"
            try:
                ext = value.suggested_extension()
            except (NanoodleError, OSError, ValueError) as error:
                errors.append(_output_save_error(output, error))
                continue
            media.append((output, value, safe, ext, 1))
            if output.type == "vframes":
                # Read actual ports. A setting or short input can change how
                # many frames were produced. Preserve the primary output path.
                out = result.nodes[output.node_id].out
                frame = 2
                while f"frame{frame}" in out:
                    frame_files.setdefault(output.key, [])
                    secondary.append((output, out[f"frame{frame}"], f"{safe}_frame{frame}", ext, frame))
                    frame += 1
            if output.node_id in videos:
                secondary.append((output, videos[output.node_id], safe + "_video", "mp4", "video"))
    media.extend(secondary)

    # Reserve preferred filenames first, including for outputs saved later.
    reserved = {f"{stem}.{ext}".lower() for _, _, stem, ext, _ in media}
    used = set()

    saved = {}
    for output, value, stem, ext, frame in media:
        try:
            # Download first, then name the file: a hosted video may reveal its
            # type only in the response. place_file never replaces a file, so
            # a second run keeps the first run's paid media (Image_2.png).
            late_type = ext == "bin" and not value.mime
            with tempfile.TemporaryDirectory(dir=out_dir) as temp:
                part = os.path.join(temp, "download")
                value.save(part)
                if late_type:
                    ext = value.suggested_extension()
                path = place_file(part, out_dir, stem, ext, used, reserved)
        except (NanoodleError, OSError, ValueError) as error:
            errors.append(_output_save_error(output, error))
            path = None
        if frame == "video":
            # A tuple cannot collide with a user-supplied output name.
            saved[(output.node_id, "video")] = path
        elif frame == 1 and path:
            saved[output.key] = path
        if output.key in frame_files:
            frame_files[output.key].append(path)
    return saved, frame_files, errors


DEFAULT_OUT = "noodle-out"


def _check_out_dir(out_dir, what):
    try:
        os.makedirs(out_dir, exist_ok=True)
        if not os.access(out_dir, os.W_OK | os.X_OK):
            raise PermissionError("no write access")
    except (OSError, ValueError) as error:
        raise NanoodleError("cannot save %s under %r — %s" % (what, out_dir, error)) from error


def _pay_printer(inv):
    # accountless x402: print the Nano invoice on stderr and let the engine wait
    # for the deposit. The send happens in the user's own wallet — never here.
    print("", file=sys.stderr)
    usd = " (~$%s)" % inv["amountUsd"] if inv.get("amountUsd") is not None else ""
    print("⚡ payment required: %s%s" % (inv.get("amount") or inv.get("amountRaw") + " raw", usd), file=sys.stderr)
    print("send with your Nano wallet:", file=sys.stderr)
    print("  %s" % inv.get("payTo"), file=sys.stderr)
    print("  %s" % inv.get("uri"), file=sys.stderr)
    if inv.get("explorerUrl"):
        print("  explorer: %s" % inv["explorerUrl"], file=sys.stderr)
    print("waiting for the deposit… (Ctrl-C aborts)\n", file=sys.stderr)


def _print_prerun_failure_json(wf, exc):
    """The --json failure payload for a run that never started, then exit code 1.

    A missing input, an unknown node type or an absent API key is caught BEFORE any node
    executes, so there is no RunResult to report. That is the failure an agent caller hits
    most, and printing nothing on stdout left it with no machine-readable answer at all.
    Print the same shape as the post-execution failure, with the fields that describe
    execution empty, because nothing executed: no nodes ran, nothing was spent.
    """
    outputs = {}
    if wf is not None:
        try:
            outputs = dict.fromkeys(o.key for o in wf.outputs)
        except NanoodleError:
            # A cyclic graph cannot derive its outputs. Report the original error.
            pass
    payload = {"outputs": outputs,
               "costUsd": 0.0, "costExact": True, "remainingBalance": None,
               "nodes": {},
               "errors": [{"node_id": None, "name": None, "message": str(exc)}],
               "gated": [], "promptTrims": [], "payments": []}
    print(json.dumps(payload, indent=2))
    print("error: %s" % exc, file=sys.stderr)
    return 1


def _interrupted(error):
    return "interrupted (%s)" % (str(error) or "Ctrl-C")


def _on_sigterm(signum, frame):
    """Take the way out that Ctrl-C takes: stop the steps, clean up and still say what was paid."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)     # a second one must not cut the report short
    raise KeyboardInterrupt("SIGTERM")


def _report_interrupted(wf, finished, as_json, error):
    """Ctrl-C or SIGTERM stopped the run. Say so plainly, with what the finished steps cost.

    wf.run() raises KeyboardInterrupt with no RunResult, so the report comes
    from the progress events. A step still in flight may have been charged
    already and may still finish on the provider's side, so the total is a floor.
    """
    known = [n["costUsd"] for n in finished.values() if isinstance(n.get("costUsd"), (int, float))]
    usd = float(sum(known))
    message = _interrupted(error) + (" — steps already sent may still be billed and "
                                     "may still finish on NanoGPT's side")
    if as_json:
        try:
            outputs = dict.fromkeys(o.key for o in wf.outputs)
        except NanoodleError:
            outputs = {}
        payload = {"outputs": outputs, "costUsd": usd, "costExact": False,
                   "remainingBalance": None, "nodes": finished,
                   "errors": [{"node_id": None, "name": None, "message": message}],
                   "gated": [], "promptTrims": [], "payments": []}
        print(json.dumps(payload, indent=2))
    print("error: %s" % message, file=sys.stderr)
    print("cost of finished steps: at least $%s" % (("%.4f" % usd) if (usd == 0 or usd >= 0.0001)
                                                     else ("%.8f" % usd).rstrip("0")),
          file=sys.stderr)
    return 130


def _node_json(r):
    d = {"status": r.status, "error": r.error, "costUsd": r.cost_usd, "ms": r.ms}
    if r.gate is not None:
        d["gate"] = r.gate
    if r.gated_by is not None:
        d["gatedBy"] = r.gated_by
    if getattr(r, "run_id", None) is not None:
        d["runId"] = r.run_id   # the provider's async job id, as nanoodle-js reports it
    return d


def _print_job_notes(result):
    """Name the NanoGPT job of every async step that stopped after its paid submit."""
    for node_id, record in result.nodes.items():
        if record.status == "error" and getattr(record, "run_id", None) is not None:
            print("note: step %s started NanoGPT job %s before it stopped — the job may still "
                  "finish and bill" % (node_id, record.run_id), file=sys.stderr)


def _base_url(args):
    """The --base-url flag, then $NANOGPT_BASE_URL, then NanoGPT. A blank one counts as not given."""
    return (args.base_url or "").strip() or os.environ.get("NANOGPT_BASE_URL", "").strip() or "https://nano-gpt.com"


def _timeouts(args):
    if args.submit_timeout_ms is None:
        return None
    if not 0 < args.submit_timeout_ms < float("inf"):
        raise NanoodleError("--submit-timeout-ms must be a number above 0", code="invalid-timeout")
    return {"submit": args.submit_timeout_ms / 1000}


def cmd_run(args):
    # --pay = accountless x402: the key is deliberately dropped (api_key="" stays
    # explicitly keyless — None would fall back to $NANOGPT_API_KEY and charge an account).
    pay = getattr(args, "pay", False)
    try:
        wf = Workflow.load(args.graph,
                           api_key="" if pay else args.api_key,
                           catalog=_video_catalog(args),
                           payment=_pay_printer if pay else None,
                           base_url=_base_url(args),
                           timeouts=_timeouts(args))
        inputs = _parse_kv(args.input, "input")
        settings = _parse_kv(args.set, "set") or None
        steps = select_steps(wf.graph, getattr(args, "save_step", None))
        if steps:
            args.out = args.out or DEFAULT_OUT
            _check_out_dir(args.out, "steps")
        elif args.out:
            # Check before the run: a folder that cannot be written is found
            # now, not after the models have been paid for.
            _check_out_dir(args.out, "outputs")
    except (NanoodleError, OSError) as e:
        # the graph would not even load (bad path, unreadable file, malformed save), or an
        # --input/--set argument is malformed. The human path keeps raising exactly as
        # before; only --json gains the payload it was documented to print.
        if not args.json:
            raise
        return _print_prerun_failure_json(None, e)

    # Steps run on worker threads. Write each progress line whole, so two
    # steps finishing together cannot splice their lines.
    say_lock = threading.Lock()

    def say(line):
        with say_lock:
            sys.stderr.write(line + "\n")
            sys.stderr.flush()

    # What finished, for a run stopped with Ctrl-C: wf.run() then returns no result.
    finished = {}

    def progress(evt):
        kind = evt["type"]
        if kind == "node-start":
            finished.setdefault(evt["node_id"], {
                "status": "error", "error": "interrupted while this step was running",
                "costUsd": None, "ms": None})
        elif kind in ("node-done", "node-error", "node-gated", "node-skipped"):
            status = {"node-done": "done", "node-error": "error",
                      "node-gated": "gated", "node-skipped": "skipped"}[kind]
            finished[evt["node_id"]] = {"status": status, "error": evt.get("error"),
                                        "costUsd": evt.get("cost_usd"), "ms": evt.get("ms")}
        if args.json:
            return
        if kind == "node-start":
            say("▶ %s (%s)" % (evt["name"], evt["node_id"]))
        elif kind == "node-done":
            say("✓ %s — %d ms" % (evt["name"], evt.get("ms") or 0))
        elif kind == "node-error":
            say("✗ %s — %s" % (evt["name"], evt.get("error")))
        elif kind == "node-gated":
            say("⛔ %s (%s) gated: %s" % (evt["name"], evt["node_id"], evt["message"]))
        elif kind == "node-skipped" and evt.get("gated_by") is not None:
            say("⤼ %s (%s) skipped — gate %s said no" % (evt["name"], evt["node_id"],
                                                       evt["gated_by"]))
        elif kind == "node-skipped" and evt.get("reason") == "branch":
            say("⤼ %s (%s) skipped — its branch was not chosen" % (evt["name"], evt["node_id"]))
        elif kind == "node-skipped" and evt.get("reason") == "error":
            say("⤼ %s (%s) skipped after failing — %s" % (evt["name"], evt["node_id"], evt["error"]))
        elif kind == "node-note":
            # e.g. a fixed-batch model billed for 4 images and the node keeps 1
            say("⚠ %s — %s" % (evt["name"], evt["message"]))
        elif kind == "prompt-trimmed":
            say("✂ %s — prompt trimmed %d → %d characters (cap %d)"
                % (evt["name"], evt["from"], evt["to"], evt["cap"]))

    # A graph recovered from a damaged link, a media path that could not be
    # used, or a wire that was dropped changes what the run sends. inspect
    # showed these; run said nothing.
    for w in wf.warnings:
        print("warning: %s" % w, file=sys.stderr)

    failure = None
    try:
        result = wf.run(inputs, settings=settings, timeout=args.timeout, on_progress=progress)
    except RunError as e:
        # A failed run still carries a full RunResult: per-node status and error, the
        # outputs that DID complete, and the cost already spent. With --json an agent
        # reads the failure detail from stdout, so print the same payload and exit 1.
        if not args.json and not steps:
            _print_job_notes(e.result)
            raise
        failure = e
        result = e.result
    except NanoodleError as e:
        # pre-run validation: a missing required input, an unknown node type, no API key.
        # RunError is the only error raised once execution has begun, so anything else out
        # of run() means no node ran and there is no RunResult to print.
        if not args.json:
            raise
        return _print_prerun_failure_json(wf, e)
    except KeyboardInterrupt as e:
        return _report_interrupted(wf, finished, args.json, e)

    friendly = [o.key for o in wf.outputs]
    videos = _sprite_videos(result, wf.outputs)
    if (not args.out and not args.json
            and (videos or any(isinstance(result.outputs.get(k), MediaRef) for k in friendly))):
        # Without --out the text output can only show a link, and an inline
        # picture has none: printing its first characters lost a paid image.
        # Save media where --save-step and the JavaScript CLI do. --json keeps
        # returning the full URL in the payload instead.
        args.out = DEFAULT_OUT
        print("saving media under ./%s (choose another folder with --out DIR)" % DEFAULT_OUT,
              file=sys.stderr)
    saved, frame_files, save_errors = _save_outputs(result, wf.outputs, args.out, videos) if args.out else ({}, {}, [])
    step_files = save_steps(steps, result, wf.outputs, args.out, saved, frame_files, save_errors) if steps else {}
    if args.json:
        payload = {"outputs": {}, "costUsd": result.cost_usd, "costExact": result.cost_exact,
                   "remainingBalance": result.remaining_balance,
                   "nodes": {nid: _node_json(r) for nid, r in result.nodes.items()},
                   "errors": result.errors + save_errors,
                   # closed ⚖️ Decide gates — a deliberate stop, not a failure (exit 0)
                   "gated": result.gated,
                   "promptTrims": result.prompt_trims,
                   # every x402 deposit this run asked for (empty on a keyed run). A
                   # deposit is the one thing an agent caller cannot re-derive from the
                   # run, so the payment id and explorer URL belong on stdout, not only
                   # in the RunResult a --json caller never sees.
                   "payments": result.payments}
        for key in friendly:
            value = result.outputs.get(key)
            if isinstance(value, MediaRef):
                path = saved.get(key)
                payload["outputs"][key] = {"url": None if path else value.url,
                                           "mime": value.mime, "file": path}
            else:
                payload["outputs"][key] = value
        if frame_files:
            payload["frameFiles"] = frame_files
        if step_files:
            payload["stepFiles"] = step_files
        for node_id, video in videos.items():
            path = saved.get((node_id, "video"))
            payload.setdefault("extraOutputs", {})[node_id] = {
                "video": {"url": None if path else video.url, "mime": video.mime, "file": path}
            }
        print(json.dumps(payload, indent=2))
    else:
        for key in friendly:
            value = result.outputs.get(key)
            if isinstance(value, MediaRef):
                if saved.get(key):
                    shown = saved[key]
                elif value.url.startswith("data:"):
                    shown = "(not saved — inline %s)" % (value.mime or "media")
                else:
                    shown = value.url   # whole: a cut link cannot be opened
                print("%s: %s" % (key, shown))
                for i, path in enumerate(frame_files.get(key, [])[1:], 2):
                    if path:
                        print("%s_frame%d: %s" % (key, i, path))
            elif value is None and key.strip().lower() in result._gated_outputs:
                print("%s: (skipped — the gate %r answered no)"
                      % (key, result._gated_outputs[key.strip().lower()]))
            else:
                print("%s:\n%s" % (key, value))
        for node_id in videos:
            path = saved.get((node_id, "video"))
            if path:
                print("%s.video: %s" % (node_id, path))
            elif not args.out:
                print("%s.video: use --out DIR to save the MP4" % node_id)
        for node_id, ports in step_files.items():
            for port, path in ports.items():
                if path:
                    print(f"{node_id}.{port}: {path}")
        approx = "" if result.cost_exact else "~"
        usd = result.cost_usd or 0.0
        # sub-cent calls (a ⚖️ Decide answer is ~$0.000002) must not print as $0.0000
        cost_line = "cost: %s$%s" % (approx, ("%.4f" % usd) if (usd == 0 or usd >= 0.0001)
                                     else ("%.8f" % usd).rstrip("0"))
        if result.remaining_balance is not None:
            cost_line += " · balance: $%s" % result.remaining_balance
        print(cost_line, file=sys.stderr)
    if failure is not None:
        print("run failed: %s" % failure, file=sys.stderr)
    _print_job_notes(result)
    for error in save_errors:
        print("error: %s" % error["message"], file=sys.stderr)
    return 1 if failure is not None or save_errors else 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="nanoodle", description="Run or inspect a saved nanoodle workflow",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Try a local workflow without a key or model.
Download https://nanoodle.com/guide/greeting.json and run

  python -m nanoodle inspect greeting.json
  python -m nanoodle run greeting.json --input "n2.text=reader!"

Full #g=, #j= and #a= share links decode locally. Short links need a lookup.
Open #library=, #field= and #example= links in the editor and use Save to
get the JSON file. Inspect each workflow before running paid model steps.""",
    )
    parser.add_argument("--version", action="version", version="nanoodle " + __version__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="execute a workflow. Model calls can spend credit")
    p_run.add_argument("graph", metavar="GRAPH",
                       help="a noodle-graph.json save, or a nanoodle share link "
                            "(URL or #g=/#j=/#a= fragment)")
    p_run.add_argument("--input", action="append", metavar="NAME=VALUE",
                       help="input value; @file reads a file (repeatable)")
    p_run.add_argument("--set", action="append", metavar="NODE.FIELD=VALUE",
                       help="setting override (repeatable)")
    p_run.add_argument("--out", metavar="DIR", help="save media outputs, sprite videos and all extracted frames into DIR "
                            "(default ./noodle-out; with --json, media URLs are returned instead)")
    p_run.add_argument("--save-step", action="append", metavar="ID",
                       help="keep this step's result under --out (default ./noodle-out), even if another "
                            "step uses it. Repeat for more steps. Find IDs under Nodes in inspect")
    p_run.add_argument("--json", action="store_true", help="print a machine-readable result")
    p_run.add_argument("--api-key", default=None, help="NanoGPT API key (default: $NANOGPT_API_KEY)")
    p_run.add_argument("--env-file", default=None, metavar="PATH",
                       help="read NANOGPT_API_KEY (and other vars) from a .env-style file; "
                            "existing environment variables win")
    p_run.add_argument("--base-url", default=None)
    p_run.add_argument("--pay", action="store_true",
                       help="accountless run — no API key or account: each paid call prints a "
                            "Nano (XNO) invoice (nano: URI + address) on stderr and waits for "
                            "the deposit (x402; ignores any configured key; your own "
                            "self-custody wallet does the send)")
    p_run.add_argument("--submit-timeout-ms", type=float, default=None,
                       help="longest wait for the answer to one request that can bill (default 1800000)")
    p_run.add_argument("--timeout", type=float, default=None, help="overall run timeout (seconds)")
    p_run.set_defaults(fn=cmd_run)

    p_ins = sub.add_parser("inspect", help="print inputs/outputs/settings + node table")
    p_ins.add_argument("graph", metavar="GRAPH",
                       help="a noodle-graph.json save, or a nanoodle share link "
                            "(URL or #g=/#j=/#a= fragment)")
    p_ins.add_argument("--api-key", default=None)
    p_ins.add_argument("--env-file", default=None, metavar="PATH",
                       help="read NANOGPT_API_KEY (and other vars) from a .env-style file; "
                            "existing environment variables win")
    p_ins.set_defaults(fn=cmd_inspect)
    for command in (p_run, p_ins):
        command.add_argument("--video-models", metavar="FILE",
                             help="use a local /api/v1/video-models response for supported video settings")

    args = parser.parse_args(argv)
    try:
        if getattr(args, "env_file", None):
            _load_env_file(args.env_file)
        return args.fn(args)
    except NanoodleError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    except OSError as e:
        # e.g. a workflow path that does not exist or is a directory
        if e.filename is not None:
            print("error: cannot read %r: %s" % (e.filename, e.strerror or e), file=sys.stderr)
        else:
            print("error: %s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt as e:
        print("error: %s" % _interrupted(e), file=sys.stderr)
        return 130


def program():
    """The command: main() in a process of its own."""
    signal.signal(signal.SIGTERM, _on_sigterm)
    sys.exit(main())


if __name__ == "__main__":
    program()
