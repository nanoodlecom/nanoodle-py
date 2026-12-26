"""The flags, how their values read, and what --help prints. Wrong usage exits with 2."""

import argparse
from pathlib import Path

from .. import __version__
from ..errors import NanoodleError
from ..fields import MAX_TIMEOUT_MS, timeout_ms
from ..scheduler import DEFAULT_MAX_CONCURRENCY
from ..unset import js_trim

DOCS_URL = "https://github.com/nanoodlecom/nanoodle-py#readme"

_EXAMPLES = """\
Try a local workflow without a key or model.
Download https://nanoodle.com/guide/greeting.json and run

  python -m nanoodle inspect greeting.json
  python -m nanoodle run greeting.json --input "n2.text=reader!"

Full #g=, #j= and #a= share links decode locally. Short links need a lookup.
In Bash, type read -r link, paste the link on the next line, then run
python -m nanoodle inspect "$link". Open #library=, #field= and #example= links
in the editor and use Save to get the JSON file. Inspect each workflow before
running paid model steps.

Exit codes: 0 success, 1 the run or the graph failed, 2 wrong usage,
130 stopped with Ctrl-C, SIGTERM, SIGHUP or SIGQUIT (finished outputs, the cost
and job ids are still reported, and hosted results get 5 more seconds to be
saved; a second Ctrl-C does not wait for them)."""


def docs_dir():
    """The folder with the specs: inside an installed package, or beside src in a checkout."""
    package = Path(__file__).resolve().parents[1]
    return next((d for d in (package / "docs", package.parents[1] / "docs") if (d / "SPEC-format.md").is_file()), None)


def _docs_line():
    folder = docs_dir()
    return "Docs: %s%s" % ("%s and " % folder if folder else "", DOCS_URL)


# ---- values ----------------------------------------------------------------------

def _pair(text):
    key, eq, value = text.partition("=")
    if not eq or not key:
        raise argparse.ArgumentTypeError("expected NAME=VALUE, got %r" % text)
    return key, value


def _milliseconds(text):
    """A number of milliseconds, 0 for no limit."""
    try:
        return timeout_ms(js_trim(text) or "blank", "the value") or 0
    except NanoodleError:
        raise argparse.ArgumentTypeError(
            "expected milliseconds between 0 and %d, got %r" % (MAX_TIMEOUT_MS, text)) from None


def _count(text):
    if not (text.isascii() and text.isdecimal() and int(text)):
        raise argparse.ArgumentTypeError("expected a whole number, 1 or more, got %r" % text)
    return int(text)


class _FlagAndPath(argparse.Action):
    """Keeps which spelling was used, for the error messages about that file."""

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, (option_string, values))


class _FullHelp(argparse.Action):
    """``nanoodle --help`` explains every flag of every command, ending with where the docs are."""

    def __init__(self, option_strings, dest, commands=None, **kwargs):
        super().__init__(option_strings, dest, nargs=0, **kwargs)
        self.commands = commands

    def __call__(self, parser, namespace, values, option_string=None):
        print("\n\n".join([p.format_help().rstrip() for p in (parser, *self.commands.choices.values())]
                          + [_EXAMPLES, _docs_line()]))
        parser.exit()


# ---- flags -----------------------------------------------------------------------

def _common_flags(command):
    command.add_argument("graph", metavar="GRAPH",
                         help="a noodle-graph.json save, or a nanoodle share link (URL or #g=/#j=/#a= fragment)")
    command.add_argument("--api-key", "--key", metavar="K",
                         help="NanoGPT API key. The first of this flag, --env-file and $NANOGPT_API_KEY counts, "
                              "and a blank one is no key")
    command.add_argument("--env-file", metavar="PATH",
                         help="read NANOGPT_API_KEY from a .env-style file. It wins over the environment variable. "
                              "Other variables in the file are used unless they are already set")
    command.add_argument("--catalog", "--video-models", metavar="FILE", action=_FlagAndPath,
                         help="a saved model list, so that a step sends what its model supports: a "
                              "/api/v1/video-models response, or {\"chat\": [...], \"image\": [...], \"video\": [...], "
                              "\"audio\": [...], \"model3d\": [...], \"decision\": [...]} with the lists you have")


def _run_flags(run):
    _common_flags(run)
    run.add_argument("--input", action="append", type=_pair, metavar="NAME=VALUE", default=[],
                     help="input value (repeatable). @PATH reads a file: UTF-8 text for a text input, the bytes for "
                          "a picture, sound, video or 3D input. Write @@ for a value that starts with @")
    run.add_argument("--set", action="append", type=_pair, metavar="NODE.FIELD=VALUE", default=[],
                     help="setting override (repeatable). @PATH reads a text file and @@ stands for @ here too")
    run.add_argument("--out", metavar="DIR",
                     help="save media outputs, sprite videos and all extracted frames into DIR (default "
                          "./noodle-out; with --json and no --out, media URLs are returned instead). A folder that "
                          "cannot be written is refused before anything is paid for")
    run.add_argument("--save-step", action="append", metavar="ID",
                     help="keep all results of this step under --out (default ./noodle-out), even if another step uses it. "
                          "Repeat for more steps. Find IDs under Nodes in inspect")
    run.add_argument("--json", action="store_true",
                     help="print one JSON report on stdout, also when the run fails, and no "
                          "progress on stderr except job IDs")
    run.add_argument("--base-url", metavar="URL",
                     help="API address (default: $NANOGPT_BASE_URL, then https://nano-gpt.com)")
    run.add_argument("--pay", action="store_true",
                     help="accountless run, no API key or account: each paid call prints a Nano (XNO) invoice (nano: "
                          "URI + address) on stderr and waits for the deposit (x402; ignores any configured key; "
                          "your own self-custody wallet does the send)")
    run.add_argument("--timeout-ms", type=_milliseconds, metavar="N",
                     help="stop the run after N milliseconds (0 is no limit, the default)")
    run.add_argument("--timeout", type=float, metavar="SECONDS",
                     help="the same in seconds, where 0 starts no work. The nearer limit applies")
    run.add_argument("--submit-timeout-ms", type=_milliseconds, metavar="N",
                     help="longest wait for the answer to one request that can bill (default 1800000, 0 is no "
                          "limit). It may still be billed after that")
    run.add_argument("--max-concurrency", type=_count, metavar="N", default=DEFAULT_MAX_CONCURRENCY,
                     help="steps that work at the same time (default %(default)s)")
    run.add_argument("--poll-interval-ms", type=_milliseconds, metavar="N",
                     help="wait between two status checks of a video, 3D or audio job")


def build_parser():
    # The text after the flags is printed as it is: a wrapped path or link cannot be copied.
    shared = {"allow_abbrev": False, "formatter_class": argparse.RawDescriptionHelpFormatter,
              "epilog": _docs_line().replace("%", "%%")}
    parser = argparse.ArgumentParser(prog="nanoodle-py", description="Run or inspect a saved nanoodle workflow",
                                     allow_abbrev=False, add_help=False)
    parser.add_argument("--version", action="version", version="nanoodle " + __version__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    parser.add_argument("-h", "--help", action=_FullHelp, commands=commands,
                        help="show this help, with the flags of both commands")
    _run_flags(commands.add_parser("run", **shared,
                                   help="execute a workflow. Model calls can spend credit",
                                   description="Execute a workflow. Local steps are free, model calls can spend credit."))
    inspect = commands.add_parser("inspect", **shared,
                                  help="print inputs/outputs/settings + node table",
                                  description="Show inputs, outputs, settings and steps without running anything.")
    _common_flags(inspect)
    inspect.add_argument("--json", action="store_true", help="print one JSON object on stdout")
    return parser
