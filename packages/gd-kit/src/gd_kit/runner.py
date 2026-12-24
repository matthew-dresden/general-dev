"""The command runner every release and settings function takes, and the failures it
reports.

A function that runs `git` or `gh` takes a `Runner` instead of calling `subprocess`
itself, so a test drives it with a fake and the command line asserts what would have
run. `subprocess_runner` is the production one. `run` and `run_checked` are the two ways
a caller reads a result: `run` hands back the finished process for a caller that
branches on the exit status, and `run_checked` returns stdout and turns a non-zero exit
into a `CommandError` that names the command and its stderr. Nothing here waits or
retries.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence

# The environment variable GitHub Actions sets to `owner/name`. Every module that lets
# gh act on a repository named in the environment reads it by this one name.
REPOSITORY_ENV_VAR = "GITHUB_REPOSITORY"

# `(argv, stdin)` to the finished process; stdin is None when the command reads nothing.
Runner = Callable[[Sequence[str], str | None], subprocess.CompletedProcess[str]]


class CommandError(RuntimeError):
    """A command could not run, or ran and failed; the message says which and why."""


def subprocess_runner(
    argv: Sequence[str], stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    """The production Runner: a real subprocess, fed `stdin` on its standard input.

    Decoding is pinned to UTF-8 with strict errors, so output decodes identically on
    every host whatever the ambient locale. A non-zero exit is returned, not raised: the
    caller decides what it means.
    """
    return subprocess.run(
        list(argv),
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def run(
    runner: Runner, argv: Sequence[str], stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    """One command, with a missing binary reported as the cause instead of a
    traceback."""
    try:
        return runner(argv, stdin)
    except FileNotFoundError as exc:
        raise CommandError(f"ERROR: {argv[0]} is not installed or not on PATH") from exc


def run_checked(runner: Runner, argv: Sequence[str], stdin: str | None = None) -> str:
    """The stdout of `argv`, which must exit 0; a failure carries the command and its
    stderr."""
    done = run(runner, argv, stdin)
    if done.returncode != 0:
        raise CommandError(
            f"ERROR: {' '.join(argv)} exited {done.returncode}: {done.stderr.strip()}"
        )
    return done.stdout
