"""The `validate` command: approve a profile, or list every problem in it.

`python3 -m gd_kit.profile validate <profile.json>` loads the file the way every other
caller does, so what it approves is what `load_profile` returns. The path is either an
argument or, with `--path-env NAME`, the value of an environment variable, which is how
`make profile-check` passes it: a path from a make variable never becomes shell text.
The command reads one file and changes nothing, and its exit status is one of three:

- 0, and one `approved: <name>` line, when the profile is valid;
- 1, and one `ERROR:` line per problem on standard error, when the file was read and is
  not a valid profile, JSON that does not parse included;
- 2, and an `ERROR:` line, when the command cannot run: the command line is wrong
  (argparse's own message), the variable is not set or is empty, or the file cannot be
  read.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence

from gd_kit.profile.loader import load_profile
from gd_kit.profile.model import Profile
from gd_kit.profile.validate import ProfileError, UnreadableProfileError

PROG = "python3 -m gd_kit.profile"
COMMAND_VALIDATE = "validate"

EXIT_INVALID = 1
EXIT_CANNOT_RUN = 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG, description="Check a container profile."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser(
        COMMAND_VALIDATE,
        help="approve a profile.json, or list every problem in it",
        description=(
            "Print `approved: <name>` and exit 0, print every problem and exit 1, or, "
            "when the command cannot run, print the reason and exit 2."
        ),
    )
    source = validate.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "path",
        nargs="?",
        help="the profile.json to check; its folder names the profile",
    )
    source.add_argument(
        "--path-env",
        metavar="NAME",
        help="read the path of the profile.json from the environment variable NAME",
    )
    return parser


def approval(profile: Profile) -> str:
    """The line that says a profile is approved, which a caller that adds checks of its
    own prints once they pass as well."""
    return f"approved: {profile.name}"


def _path_from(name: str, environment: Mapping[str, str]) -> str:
    """The path the variable `name` holds.

    Raises:
        UnreadableProfileError: the variable is not set, or is empty or only spaces.
    """
    value = environment.get(name)
    if value is None:
        raise UnreadableProfileError([f"the environment variable {name} is not set"])
    if not value.strip():
        raise UnreadableProfileError([f"the environment variable {name} is empty"])
    return value


def main(
    argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None
) -> int:
    """Run the command line and return its exit status.

    `env` is the environment `--path-env` reads, and is the process environment when not
    given.
    """
    arguments = _parser().parse_args(argv)
    environment = os.environ if env is None else env
    try:
        path = (
            arguments.path
            if arguments.path is not None
            else _path_from(arguments.path_env, environment)
        )
        profile = load_profile(path)
    except UnreadableProfileError as error:
        print(error, file=sys.stderr)
        return EXIT_CANNOT_RUN
    except ProfileError as error:
        print(error, file=sys.stderr)
        return EXIT_INVALID
    print(approval(profile))
    return 0
