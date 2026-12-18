"""The `validate` command: approve a profile, or list every problem in it.

`python3 -m gd_kit.profile validate <profile.json>` loads the file the way every other caller
does, so what it approves is what `load_profile` returns. It prints one `approved: <name>` line
and exits 0, or one `ERROR:` line per problem on standard error and exits 1. A command line that
is wrong is argparse's own exit 2. The command reads one file and changes nothing.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from gd_kit.profile.loader import load_profile
from gd_kit.profile.validate import ProfileError

PROG = "python3 -m gd_kit.profile"
COMMAND_VALIDATE = "validate"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG, description="Check a container profile.")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser(
        COMMAND_VALIDATE,
        help="approve a profile.json, or list every problem in it",
        description="Print `approved: <name>` and exit 0, or print every problem and exit 1.",
    )
    validate.add_argument("path", help="the profile.json to check; its folder names the profile")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return its exit status."""
    arguments = _parser().parse_args(argv)
    try:
        profile = load_profile(arguments.path)
    except ProfileError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"approved: {profile.name}")
    return 0
