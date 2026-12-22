"""CLI: python -m nanoodle run|inspect graph.json [...]

  python -m nanoodle inspect graph.json
  python -m nanoodle run graph.json --input Text="a cozy ramen shop" \
      --input n2.system=@sys.txt --set n3.size=2k --out ./out [--json]

A file or a full #g=, #j= or #a= share link decodes locally. Short links
need a lookup. In Bash, read the whole link and inspect it before running.

  read -r link
  python -m nanoodle inspect "$link"

The flags are in nanoodle/cli/args.py, or in --help.
"""

import os
import sys

from .cli.args import build_parser
from .cli.inspect import inspect_command
from .cli.report import finish, say
from .cli.run import run_command


def main(argv=None):
    """Run one command and return its exit code. Wrong usage raises SystemExit(2)."""
    args = build_parser().parse_args(argv)
    try:
        return run_command(args) if args.cmd == "run" else inspect_command(args)
    except KeyboardInterrupt:
        say("error: interrupted (Ctrl-C)")
        return 130


def _print_anything(stream):
    """A result was paid for, so printing it must not fail on a character. Windows gives
    redirected output an old code page, and a model can answer with half a surrogate pair."""
    if hasattr(stream, "reconfigure"):
        chosen = stream.isatty() or os.environ.get("PYTHONIOENCODING")
        stream.reconfigure(encoding=None if chosen else "utf-8", errors="backslashreplace")


def program():
    """The console script."""
    _print_anything(sys.stdout)
    _print_anything(sys.stderr)
    code = 1
    try:
        code = main()
    except SystemExit as error:     # --help, --version and wrong usage
        code = error.code
    finally:
        # Python turns a stream that cannot be flushed at exit into a code of its own.
        finish()
    sys.exit(code)


if __name__ == "__main__":
    program()
