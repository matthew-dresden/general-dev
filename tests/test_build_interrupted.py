"""A build interrupted while its container is being built leaves what a failed build
leaves.

Ctrl-C during `devcontainer up` ends the script the same way a failed `up` does
(decision D27): the workspace volume this build seeded is removed when no container
exists for the profile, and kept, with the command that replaces it, when one does.
These cases run the real `make` over a disposable checkout (`tests/build_support.py`)
with stand-ins for `docker`, `devcontainer` and `code` first on PATH
(`tests/docker_stub.py`). A `devcontainer` ahead of the stand-in holds `up` until it is
sent SIGINT, as the group of processes a terminal's Ctrl-C reaches is, so the interrupt
is the signal and not a stand-in that fails. The case reads the build's output until
`up` has begun, which is waiting on an event and not on time, and then signals the
group. However a case ends, the group is killed, so a failed assertion leaves no
stand-in waiting for a signal.
"""

from __future__ import annotations

import os
import select
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from build_support import PROFILE, WORKSPACE_VOLUME, Build, engine_changes
from docker_stub import command_timeout
from test_container_lifecycle import CONTAINER

# What the stand-in prints when `devcontainer up` has begun, then waits for a signal.
UP_BEGUN = f"up-has-begun-{uuid.uuid4().hex}"

_HOLD_UP = """#!{interpreter}
import os
import signal
import sys

if sys.argv[1:2] == ["up"]:
    print({marker!r}, flush=True)
    signal.pause()
os.execv({stand_in!r}, [{stand_in!r}, *sys.argv[1:]])
"""


def _hold_up(build: Build, folder: Path) -> Path:
    """A folder whose `devcontainer` holds `up` for a signal and passes every other call
    on."""
    folder.mkdir()
    holder = folder / "devcontainer"
    holder.write_text(
        _HOLD_UP.format(
            interpreter=sys.executable,
            marker=UP_BEGUN,
            stand_in=str(build.kit.devcontainer.executable),
        ),
        encoding="utf-8",
    )
    holder.chmod(0o755)
    return folder


def _read_until(process: subprocess.Popen[bytes], marker: str) -> str:
    """What the process printed up to and including `marker`, within the configured
    timeout."""
    assert process.stdout is not None
    descriptor = process.stdout.fileno()
    deadline = time.monotonic() + command_timeout()
    seen = ""
    while marker not in seen:
        ready, _, _ = select.select(
            [descriptor], [], [], max(deadline - time.monotonic(), 0)
        )
        assert ready, f"devcontainer up was not reached in time: {seen!r}"
        chunk = os.read(descriptor, 65536)
        assert chunk, f"the build ended before devcontainer up: {seen!r}"
        seen += chunk.decode("utf-8", errors="replace")
    return seen


@contextmanager
def _build_held_in_up(build: Build, folder: Path) -> Iterator[subprocess.Popen[bytes]]:
    """`make build` with `devcontainer up` held for a signal, ended with its whole
    group.

    The build runs in a session of its own, so `make`, the script and the stand-in that
    holds `up` are one group of processes, as the ones a terminal's Ctrl-C reaches are.
    However the block ends, a signal that was sent or a case that failed, the group is
    killed and the leader is waited for, so no stand-in is left holding a signal that
    nobody will send.
    """
    argv, environment = build.invocation("build", ahead=_hold_up(build, folder))
    process = subprocess.Popen(
        argv,
        env=environment,
        cwd=build.root,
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
            # Nothing of the group is left: the build ended, as it does when it was
            # signaled.
            pass
        process.wait()


def _interrupted_in_up(build: Build, folder: Path) -> tuple[int, str]:
    """`make build`, sent SIGINT once `devcontainer up` has begun: its status and its
    output."""
    with _build_held_in_up(build, folder) as process:
        seen = _read_until(process, UP_BEGUN)
        os.killpg(process.pid, signal.SIGINT)
        rest, _ = process.communicate(timeout=command_timeout())
    return process.returncode, seen + rest.decode("utf-8", errors="replace")


def _removals(build: Build) -> list[str]:
    """Every volume the run asked the engine to remove, in order."""
    return [
        line.split()[-1]
        for line in engine_changes(build.kit)
        if line.startswith("volume rm ")
    ]


def test_an_interrupt_during_up_with_no_container_removes_the_volume_the_build_seeded(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)

    status, said = _interrupted_in_up(build, tmp_path / "hold-bin")

    assert status != 0
    assert _removals(build) == [WORKSPACE_VOLUME], (
        "the seed is removed, as for a failed up"
    )
    assert f"{WORKSPACE_VOLUME} was removed" in said, said
    assert "could not be removed" not in said


def test_an_interrupt_during_up_with_a_container_keeps_the_volume_and_names_rebuild(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer(
        "ps",
        "-aq",
        stdout=f"{CONTAINER}\n",
        after=("docker", "volume", "create", WORKSPACE_VOLUME),
    )

    status, said = _interrupted_in_up(build, tmp_path / "hold-bin")

    assert status != 0
    assert _removals(build) == [], (
        "a volume a container mounts is not taken from under it"
    )
    assert f"{WORKSPACE_VOLUME} was kept" in said, said
    assert f"make rebuild PROFILE={PROFILE}" in said


def _ended(process: subprocess.Popen[bytes]) -> bool:
    """Whether nothing of the build's group still holds the pipe its output went to.

    The leader, the script and the stand-in all write to the one pipe, so the read side
    reaches its end only when every one of them has exited: a stand-in that survived
    keeps it open, and the wait for its end times out. That is an event and not a
    stretch of time.
    """
    assert process.stdout is not None
    descriptor = process.stdout.fileno()
    deadline = time.monotonic() + command_timeout()
    while True:
        ready, _, _ = select.select(
            [descriptor], [], [], max(deadline - time.monotonic(), 0)
        )
        if not ready:
            return False
        if not os.read(descriptor, 65536):
            return True


def test_a_case_that_fails_while_up_is_held_leaves_no_stand_in_running(
    tmp_path: Path,
) -> None:
    """A failed assertion between the start of the build and the signal must not leave
    the `devcontainer` that holds `up` waiting for a signal for ever."""
    build = Build(tmp_path)

    with pytest.raises(RuntimeError, match="the case failed"):
        with _build_held_in_up(build, tmp_path / "hold-bin") as process:
            _read_until(process, UP_BEGUN)
            raise RuntimeError("the case failed while up was held")

    assert _ended(process), "a process of the build's group is still running"
