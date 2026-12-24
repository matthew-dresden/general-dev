"""Conventional Commit titles: which are approved, and what each means for the next
release.

A pull request merges by squash with its title as the commit's subject, so the title is
what lands on the default branch and what decides the release. One definition serves
both readers, so they always agree:

- the pull request title check, which runs this module's command on every pull request
  and fails one whose title is not approved;
- `gd_kit.semver`, which reads the subjects merged since the last release and calculates
  the version at the highest level among them; `gd_kit.release` then publishes that
  version.

An approved title is `<type>(<scope>)!: <description>`. `<type>` is one of `TYPES`,
`(<scope>)` and `!` are optional, and the whole title is at most `MAX_TITLE_LENGTH`
characters. `!` makes a major release, `feat` a minor one, and every other type a patch.

A scope is looser than the name grammar of `gd_kit.semver` (`[a-z0-9]+(-[a-z0-9]+)*`).
It starts with a lowercase letter or a digit and admits `.`, `_` and `/` as well as `-`,
so `release.v2/tags` is a scope and is not a name. A caller that uses a scope as a name,
a file name or part of a tag must validate it itself; this module approves a title and
promises nothing more about its scope.

Run the check with the title in an environment variable so it never becomes part of a
shell command:

    PYTHONPATH=packages/gd-kit/src python3 -m gd_kit.conventional --title-env PR_TITLE
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import IntEnum

TYPES: tuple[str, ...] = (
    "feat",
    "fix",
    "perf",
    "refactor",
    "docs",
    "test",
    "build",
    "ci",
    "chore",
    "style",
    "revert",
)

MAX_TITLE_LENGTH = 100

_TITLE = re.compile(r"^([a-z]+)(?:\(([a-z0-9][a-z0-9._/-]*)\))?(!)?: (\S.*)$")


class Level(IntEnum):
    """How far a change moves the version; a higher value outranks a lower one."""

    PATCH = 0
    MINOR = 1
    MAJOR = 2


@dataclass(frozen=True)
class Title:
    """An approved title, taken apart.

    `scope` is the text between the parentheses, as written: it is not a name. It admits
    characters a name does not (`.`, `_`, `/`), so validate it before using it as one.
    """

    type: str
    scope: str | None
    breaking: bool
    description: str

    @property
    def level(self) -> Level:
        """The release this title makes on its own."""
        if self.breaking:
            return Level.MAJOR
        return Level.MINOR if self.type == "feat" else Level.PATCH


def parse_title(title: str) -> Title | None:
    """The parts of `title`, or None when it does not start with an approved prefix."""
    match = _TITLE.match(title)
    if match is None or match[1] not in TYPES:
        return None
    return Title(
        type=match[1], scope=match[2], breaking=match[3] == "!", description=match[4]
    )


def title_errors(title: str) -> list[str]:
    """Every reason `title` is not an approved title; empty when it is."""
    errors: list[str] = []
    if parse_title(title) is None:
        errors.append(
            f"{title!r} does not start with an approved prefix. Use "
            f"<type>(<scope>)!: <description>, with <type> one of: {', '.join(TYPES)}. "
            "The (<scope>) and ! parts are optional; ! marks a breaking change."
        )
    if len(title) > MAX_TITLE_LENGTH:
        errors.append(
            f"the title is {len(title)} characters; the limit is {MAX_TITLE_LENGTH}"
        )
    return errors


def release_level(subjects: Iterable[str]) -> Level | None:
    """The highest level among the approved subjects; None when no subject is
    approved."""
    levels = [
        parsed.level for parsed in map(parse_title, subjects) if parsed is not None
    ]
    return max(levels, default=None)


def main(
    argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None
) -> int:
    """Check the title in the environment variable `--title-env`; exit 0 when it is
    approved."""
    parser = argparse.ArgumentParser(
        prog="conventional",
        description="Check that a pull request title is an approved Conventional "
        "Commit title.",
    )
    parser.add_argument(
        "--title-env",
        required=True,
        help="the environment variable that holds the title",
    )
    args = parser.parse_args(argv)
    environment = os.environ if env is None else env
    if args.title_env not in environment:
        print(
            f"ERROR: the environment variable {args.title_env} is not set",
            file=sys.stderr,
        )
        return 1
    title = environment[args.title_env]
    errors = title_errors(title)
    parsed = parse_title(title)
    if errors or parsed is None:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"approved: {title!r} makes a {parsed.level.name.lower()} release")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
