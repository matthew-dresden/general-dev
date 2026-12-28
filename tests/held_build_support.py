"""Run a build in a group of processes of its own, and read its output while it runs.

A case about what a build prints while `devcontainer up` is still running, or about what
the build does when it is signaled, cannot wait for the build to end: the stand-in for
`devcontainer` holds `up` until the case lets it go. The build then runs in a session of
its own, so `make`, the script and the stand-in are one group of processes, as the ones
a terminal's Ctrl-C reaches are, and the case reads the output until it has seen what it
waits for, which is an event and not a stretch of time.

A stand-in that waits for the case to let it go reads an anonymous pipe that the case
made before the build started (`a_release`). The case passes the read end to the group
with `pass_fds`, names its descriptor to the stand-in in `RELEASE_VARIABLE`, and lets
the stand-in go by closing the write end. Nothing can be lost, since the pipe exists
from the start and an end of file reaches a reader that begins after it, as it would
not reach one of a named pipe, which keeps nothing while it has no reader and no
writer.

However a case ends, the group is killed and its leader is waited for, so a failed
assertion leaves no stand-in holding `up` for a release or a signal that nobody will
send. Every wait has the deadline `docker_stub.command_timeout` reads from the
environment, and a wait that passes it fails naming the variable
(`ends_within_the_deadline`).
"""

from __future__ import annotations

import os
import select
import signal
import subprocess
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
from build_support import Build
from docker_stub import TIMEOUT_ENV_VAR, command_timeout

# The environment variable that names, to the stand-in, the descriptor it reads the
# release from.
RELEASE_VARIABLE = "HELD_BUILD_RELEASE_FD"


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


def ends_within_the_deadline(
    process: subprocess.Popen[bytes], waiting_for: str
) -> bytes:
    """What the process printed after what the case has read, once it has ended.

    The case fails when the deadline passes first, naming the variable that sets it and
    what the process was `waiting_for`, and not with the bare timeout of the wait.
    """
    try:
        output, _ = process.communicate(timeout=command_timeout())
    except subprocess.TimeoutExpired:
        pytest.fail(
            f"the build did not end within {command_timeout():g} s, the deadline "
            f"{TIMEOUT_ENV_VAR} sets: it is waiting for {waiting_for}"
        )
    return output


def _closed(descriptor: int | None) -> None:
    if descriptor is not None:
        os.close(descriptor)


@dataclass
class Release:
    """An anonymous pipe a held stand-in reads until the case ends it.

    The ends are `None` once the case has closed them. The descriptors are not
    inheritable, so only the read end, passed with `pass_fds`, reaches the build, and
    the write end stays the case's alone: the stand-in sees the end of the file the
    moment the case closes it.
    """

    read_end: int | None
    write_end: int | None

    @property
    def environment(self) -> dict[str, str]:
        """What names the descriptor of the read end to the stand-in."""
        assert self.read_end is not None, "the case gave up the read end at the start"
        return {RELEASE_VARIABLE: str(self.read_end)}

    @property
    def pass_fds(self) -> tuple[int, ...]:
        """The descriptors the build's group is given, for `pass_fds`."""
        assert self.read_end is not None, "the case gave up the read end at the start"
        return (self.read_end,)

    def started(self) -> None:
        """The group has its own copy of the read end, so the case closes its own, and
        the pipe has no reader of the case's to keep it open."""
        _closed(self.read_end)
        self.read_end = None

    def release(self) -> None:
        """Let the stand-in go: close the write end, which it reads the end of."""
        _closed(self.write_end)
        self.write_end = None


@contextmanager
def a_release() -> Iterator[Release]:
    """A `Release`, whose ends are closed however the block ends."""
    read_end, write_end = os.pipe()
    release = Release(read_end, write_end)
    try:
        yield release
    finally:
        release.started()
        release.release()


@contextmanager
def group_of_its_own(
    argv: Sequence[str],
    environment: Mapping[str, str],
    cwd: Path,
    pass_fds: Sequence[int] = (),
) -> Iterator[subprocess.Popen[bytes]]:
    """`argv` with exactly `environment`, in a group of processes of its own, killed
    with its whole group however the block ends. The descriptors in `pass_fds` are the
    only ones, besides the three standard ones, the process is given.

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
        pass_fds=tuple(pass_fds),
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
        process.wait(timeout=command_timeout())


@contextmanager
def build_in_its_own_group(
    build: Build,
    ahead: Path,
    target: str = "build",
    env: Mapping[str, str] | None = None,
    pass_fds: Sequence[int] = (),
) -> Iterator[subprocess.Popen[bytes]]:
    """`make <target>` with the commands in `ahead` first on PATH, in a group of its
    own, killed with its whole group however the block ends.

    `env` is what the case adds to the environment, and `pass_fds` the descriptors the
    group is given.
    """
    argv, environment = build.invocation(target, ahead=ahead, env=env)
    with group_of_its_own(argv, environment, build.root, pass_fds) as process:
        yield process
