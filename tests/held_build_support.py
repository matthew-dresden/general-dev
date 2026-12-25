"""Run a build in a group of processes of its own, and read its output while it runs.

A case about what a build prints while `devcontainer up` is still running, or about what
the build does when it is signaled, cannot wait for the build to end: the stand-in for
`devcontainer` holds `up` until the case lets it go. The build then runs in a session of
its own, so `make`, the script and the stand-in are one group of processes, as the ones
a terminal's Ctrl-C reaches are, and the case reads the output until it has seen what it
waits for, which is an event and not a stretch of time.

However a case ends, the group is killed and its leader is waited for, so a failed
assertion leaves no stand-in holding `up` for a release or a signal that nobody will
send. Every wait has the deadline `docker_stub.command_timeout` reads from the
environment.
"""

from __future__ import annotations

import os
import select
import signal
import subprocess
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

from build_support import Build
from docker_stub import command_timeout


def read_until_all(
    process: subprocess.Popen[bytes], markers: Sequence[str], waiting_for: str
) -> str:
    """What the process printed until every one of `markers` has been printed, within
    the configured timeout.

    The case fails, saying what it `waiting_for` and what was printed so far, when the
    output ends or the deadline passes first.
    """
    assert process.stdout is not None
    descriptor = process.stdout.fileno()
    deadline = time.monotonic() + command_timeout()
    seen = ""
    while not all(marker in seen for marker in markers):
        ready, _, _ = select.select(
            [descriptor], [], [], max(deadline - time.monotonic(), 0)
        )
        assert ready, f"{waiting_for} was not reached in time: {seen!r}"
        chunk = os.read(descriptor, 65536)
        assert chunk, f"the build ended before {waiting_for}: {seen!r}"
        seen += chunk.decode("utf-8", errors="replace")
    return seen


def read_until(process: subprocess.Popen[bytes], marker: str, waiting_for: str) -> str:
    """What the process printed up to and including `marker`, within the configured
    timeout."""
    return read_until_all(process, [marker], waiting_for)


@contextmanager
def group_of_its_own(
    argv: Sequence[str], environment: Mapping[str, str], cwd: Path
) -> Iterator[subprocess.Popen[bytes]]:
    """`argv` with exactly `environment`, in a group of processes of its own, killed
    with its whole group however the block ends.

    Standard error is read through the same pipe as standard output, in the order the
    process wrote them.
    """
    process = subprocess.Popen(
        list(argv),
        env=dict(environment),
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        yield process
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            # Nothing of the group is left: the process ended, as it does when it was
            # signaled or released.
            pass
        process.wait()


@contextmanager
def build_in_its_own_group(
    build: Build,
    ahead: Path,
    target: str = "build",
    env: Mapping[str, str] | None = None,
) -> Iterator[subprocess.Popen[bytes]]:
    """`make <target>` with the commands in `ahead` first on PATH, in a group of its
    own, killed with its whole group however the block ends.

    `env` is what the case adds to the environment.
    """
    argv, environment = build.invocation(target, ahead=ahead, env=env)
    with group_of_its_own(argv, environment, build.root) as process:
        yield process
