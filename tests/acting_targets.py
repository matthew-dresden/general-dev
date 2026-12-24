"""The make targets that act on one profile's container, and how to read a command that
names one.

A container belongs to a profile, so every target that acts on a container needs
`PROFILE=<name>` to say which. A document that tells a reader to run such a target
without it tells them to run a command that refuses. `ACTING_TARGETS` is the one list of
those targets, and `commands` reads every `make <acting target>` command out of a
Markdown text, so the tests over the skills and over the other documents ask the same
question the same way:

- A command is `make`, an acting target, and the `NAME=value` words on either side of
  them: the words that follow it up to the first one that is not a variable, and the
  words that precede it without a break, as in `ENGINE=local make build`. `` `make clean
  PROFILE=<name>` `` is `clean` with `PROFILE`, and `` `make clean`, then `make start`
  `` is two commands with no variable at all.
- A command wrapped across lines is read as one, because a Markdown file wraps at 80
  columns and a command can fall across the break.
- `make build-no-cache` is the target `build-no-cache` and never `build`.
- A command names a profile with `PROFILE=<name>`. The targets of `FLEET_TARGETS` also
  take `ALL=1`, which acts on every container of the project and refuses `PROFILE`
  beside it, so a command that carries both is a problem of its own.

Nothing here decides which files to read or what to do about a finding: a caller passes
the text and gets back what is in it, with the line each command starts on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from markdown_blocks import blocks

# Every target that acts on one profile's container, the three that act on a profile
# itself (`profile-init`, `profile-validate` and `profile-diff`), and the one that signs
# a CI runner's git in for a profile's accounts (`ci-git-credentials`). The test that
# reads `make help` fails when a target here stops advertising a `PROFILE=` argument, so
# this list cannot go stale.
ACTING_TARGETS: tuple[str, ...] = (
    "build",
    "rebuild",
    "start",
    "stop",
    "restart",
    "clean",
    "reopen",
    "exec",
    "push-creds",
    "verify-container",
    "check",
    "up",
    "vscode-server",
    "build-no-cache",
    "rebuild-no-cache",
    "creds-init",
    "profile-init",
    "profile-validate",
    "profile-diff",
    "ci-git-credentials",
)

# The acting targets that also take `ALL=1`, the fleet form that `PROFILE` may not
# accompany.
FLEET_TARGETS: tuple[str, ...] = ("clean", "start", "stop", "restart", "check")

_PROFILE = "PROFILE"
_FLEET = ("ALL", "1")

_COMMAND = re.compile(
    r"(?<![\w-])make (?P<target>"
    + "|".join(re.escape(target) for target in ACTING_TARGETS)
    + ")"
    r"(?![\w-])"
)
_ASSIGNMENT = re.compile(r"(?P<name>[A-Z][A-Z0-9_]*)=(?P<value>\S*)")
_TRAILING_PUNCTUATION = "`.,;:)'\""

Assignments = tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Command:
    """One `make <acting target>` command as a text reads it."""

    target: str
    # The `NAME=value` words before `make`, then after the target, each as a `(name,
    # value)` pair.
    prefix: Assignments
    suffix: Assignments
    # The 1-based line of the text the command starts on.
    line: int

    @property
    def assignments(self) -> Assignments:
        return self.prefix + self.suffix

    @property
    def text(self) -> str:
        """The command as written: its leading variables, `make`, the target, its
        variables."""
        words = [f"{name}={value}" for name, value in self.prefix]
        words += ["make", self.target]
        words += [f"{name}={value}" for name, value in self.suffix]
        return " ".join(words)

    @property
    def names_a_profile(self) -> bool:
        return any(name == _PROFILE for name, _ in self.assignments)

    @property
    def names_the_fleet(self) -> bool:
        return self.target in FLEET_TARGETS and _FLEET in self.assignments

    @property
    def selects_a_container(self) -> bool:
        """True when the command says which container it acts on: a profile, or the
        fleet."""
        return self.names_a_profile or self.names_the_fleet

    @property
    def names_both(self) -> bool:
        """True when the command names a profile and the fleet, which the target
        refuses."""
        return self.names_a_profile and self.names_the_fleet


def _assignment(word: str) -> tuple[str, str] | None:
    """`(name, value)` when `word` is a `NAME=value` word, `None` when it is anything
    else."""
    match = _ASSIGNMENT.fullmatch(word)
    if match is None:
        return None
    return match["name"], match["value"].rstrip(_TRAILING_PUNCTUATION)


def _following(after_target: str) -> Assignments:
    """The leading `NAME=value` words of `after_target`, up to the first word that is
    not one."""
    pairs: list[tuple[str, str]] = []
    for word in after_target.split():
        pair = _assignment(word)
        if pair is None:
            break
        pairs.append(pair)
    return tuple(pairs)


def _preceding(before_make: str) -> Assignments:
    """The `NAME=value` words that end `before_make`, in order, as in `ENGINE=local make
    build`.

    An opening backtick belongs to the code span and not to the first variable, so it is
    dropped.
    """
    pairs: list[tuple[str, str]] = []
    for word in reversed(before_make.split()):
        pair = _assignment(word.lstrip("`"))
        if pair is None:
            break
        pairs.append(pair)
    return tuple(reversed(pairs))


def _position(
    text: str, prefix: Assignments, target: str, suffix: Assignments, start: int
) -> re.Match[str]:
    """Where the command with these words first appears in `text` at or after `start`.

    The command was read from `text` with its whitespace collapsed, so each of its words
    is searched for with any run of whitespace between them, which finds it across a
    line break. A command the raw text does not hold means the two readings disagree,
    which is a defect here and never a case to skip.
    """
    words = [re.escape(f"{name}=") + r"\S*" for name, _ in prefix]
    words += ["make", re.escape(target)]
    words += [re.escape(f"{name}=") + r"\S*" for name, _ in suffix]
    found = re.compile(r"\s+".join(words)).search(text, start)
    if found is None:
        raise LookupError(
            f"make {target} was read from the text but is not in it after {start}"
        )
    return found


def commands(text: str) -> list[Command]:
    """Every `make <acting target>` command in `text`, in the order the text holds
    them."""
    found: list[Command] = []
    cursor = 0
    for block in blocks(text):
        for match in _COMMAND.finditer(block):
            prefix = _preceding(block[: match.start()])
            suffix = _following(block[match.end() :])
            where = _position(text, prefix, match["target"], suffix, cursor)
            cursor = where.end()
            line = text.count("\n", 0, where.start()) + 1
            found.append(Command(match["target"], prefix, suffix, line))
    return found


def unselected(text: str) -> list[Command]:
    """The commands of `text` that do not say which container they act on."""
    return [command for command in commands(text) if not command.selects_a_container]


def refused(text: str) -> list[Command]:
    """The commands of `text` that name a profile and the fleet, which the target
    refuses."""
    return [command for command in commands(text) if command.names_both]
