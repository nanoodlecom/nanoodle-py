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

import sys

from .cli.args import build_parser
from .cli.inspect import inspect_command
from .cli.run import run_command


def main(argv=None):
    """Run one command and return its exit code. Wrong usage raises SystemExit(2)."""
    args = build_parser().parse_args(argv)
    try:
        return run_command(args) if args.cmd == "run" else inspect_command(args)
    except KeyboardInterrupt:
        print("error: interrupted (Ctrl-C)", file=sys.stderr)
        return 130


def program():
    """The console script."""
    sys.exit(main())


if __name__ == "__main__":
    program()
