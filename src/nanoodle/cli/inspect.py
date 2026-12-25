"""nanoodle inspect: what a workflow takes and gives, as text or as JSON with --json."""

import sys

from ..errors import NanoodleError
from ..graph import display_name
from ..inputs import MEDIA_KINDS, fixed_setting_options
from .load import load_workflow
from .report import cli_message, failed_inspect_report, inspect_report, print_json


def inspect_command(args):
    try:
        wf = load_workflow(args)
    except NanoodleError as error:
        if args.json:
            print_json(failed_inspect_report(error))
        print("error: %s" % cli_message(error), file=sys.stderr)
        return 1
    for warning in wf.warnings:
        print("warning: %s" % warning, file=sys.stderr)
    if args.json:
        print_json(inspect_report(wf))
    else:
        _print_text(wf)
    return 0


def _short(value):
    value = str(value)
    return value if len(value) <= 48 else value[:45] + "..."


def _short_media(value, kind):
    """Summarize a media default instead of echoing base64 (data: URLs run to megabytes)."""
    if isinstance(value, dict):
        return "prefilled: a Texture maker picture, drawn when the step runs"
    s = str(value)
    if s[:5].lower() == "data:":
        mime = s[5:].split(";", 1)[0].split(",", 1)[0] or kind
        size = len(s)
        human = "%.1f MB" % (size / 1048576.0) if size >= 1048576 else "%d KB" % max(1, size // 1024)
        return "prefilled inline %s (%s)" % (mime, human)
    return "prefilled %s" % _short(s)


def _section(title, lines):
    print(title + ":")
    for line in lines or ["(none)"]:
        print("  " + line)


def _input_line(s):
    bits = ["%-24s %s.%s  kind=%s" % (s.key, s.node_id, s.field, s.kind)]
    if s.optional:
        bits.append("optional")
    if s.default:
        bits.append(_short_media(s.default, s.kind) if s.kind in MEDIA_KINDS else "default=%r" % _short(s.default))
    elif s.kind in MEDIA_KINDS and not s.optional:
        bits.append('required — supply: --input "%s=@file"' % s.key)
    if s.options:
        bits.append("options=%s" % "|".join(s.options))
    return "  ".join(bits)


def _setting_line(s):
    bits = ["%-24s kind=%s" % (s.key, s.kind)]
    if s.default not in (None, ""):
        bits.append("current=%r" % _short(s.default))
    options = fixed_setting_options(s)
    if options:
        bits.append("options=%s" % "|".join(options))
    elif s.kind == "boolean":
        bits.append("options=true|false")
    if s.locked:
        bits.append("locked")
    return "  ".join(bits)


def _print_text(wf):
    _section("Inputs", [_input_line(s) for s in wf.inputs])
    _section("Outputs", ["%-24s %s  type=%s  ports=%s" % (o.key, o.node_id, o.type, ",".join(o.ports))
                         for o in wf.outputs])
    _section("Settings", [_setting_line(s) for s in wf.settings])
    _section("Nodes", ["%-6s %-12s %s" % (n.id, n.type, display_name(n)) for n in wf.graph.nodes.values()])
