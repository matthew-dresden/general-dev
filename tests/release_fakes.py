"""A fake git and gh runner shared by the release tests.

`gd_kit.semver`, `gd_kit.release` and `devcontainer_config.plugin_release` all issue
every git and gh command through an injected runner, so each suite drives its decisions
with the same fake: it answers each command from a table and records every command it
was asked to run. Like `tests/gitfixtures.py`, this is a sibling module under `tests/`
that pytest's prepend import mode makes importable by name.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence


def completed(
    argv: Sequence[str], code: int = 0, out: str = "", err: str = ""
) -> subprocess.CompletedProcess[str]:
    """The result of one command, as a runner returns it."""
    return subprocess.CompletedProcess(list(argv), code, stdout=out, stderr=err)


def verb_of(command: Sequence[str]) -> str:
    """The two words that say what a git or gh command does: `tag --list`, `release
    view`."""
    return " ".join(command[3:5] if command[0] == "git" else command[1:3])


class FakeRunner:
    """Answers each command from a table, and records every command it was asked to
    run."""

    def __init__(
        self,
        *,
        tags: Sequence[str],
        subjects: Sequence[str] = (),
        released: Sequence[str] | None = None,
        fail: str | None = None,
        missing: str | None = None,
    ) -> None:
        self.tags = list(tags)
        self.subjects = list(subjects)
        # Every tag has its GitHub Release unless the case says otherwise.
        self.released = set(self.tags if released is None else released)
        self.fail = fail
        self.missing = missing
        self.calls: list[list[str]] = []

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, **_: object
    ) -> subprocess.CompletedProcess[str]:
        command = list(argv)
        self.calls.append(command)
        if command[0] == self.missing:
            raise FileNotFoundError(command[0])
        verb = verb_of(command)
        if verb == self.fail:
            return completed(command, 3, err=f"{verb} refused")
        if verb == "tag --list":
            return completed(command, out="\n".join(self.tags))
        if verb == "log --format=%s":
            return completed(
                command, out="".join(f"{subject}\n" for subject in self.subjects)
            )
        if verb == "release view":
            return completed(command, 0 if command[3] in self.released else 1)
        return completed(command)

    def verbs(self) -> list[str]:
        return [verb_of(call) for call in self.calls]

    def call(self, verb: str) -> list[str]:
        (found,) = [call for call in self.calls if verb_of(call) == verb]
        return found
