"""The resolver as processes: several at once on one cache, and one that is ended from
outside.

A build runs `tool-resolve` as a child of `make`, and two builds of profiles that pin
the same new tag run two of them on one cache folder. A build that does not hear from
origin in time is ended by `timeout`, which sends SIGTERM. Both are about what the
processes leave behind, so these cases run the real command in real child processes
against real git, and read the folders.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import FrameType

import pytest
from gitfixtures import generated_root
from profile_select_support import child_environment
from tool_ref_support import (
    FLOOR,
    Origin,
    command_timeout,
    run_cli,
    run_module,
    secret_text,
    seeded_origin,
    tool_ref_module,
)

# How many builds start together on one empty cache. Two were enough to make one of them
# fail.
PARALLEL_RESOLVES = 6


@pytest.fixture
def origin(tmp_path: Path) -> Origin:
    return seeded_origin(tmp_path)


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    return generated_root(tmp_path)


def _resolve_command(cache: Path) -> list[str]:
    return [
        sys.executable,
        "-m",
        "devcontainer_config.cli",
        "tool-resolve",
        "--ref",
        FLOOR,
        "--cache-dir",
        str(cache),
    ]


def _start(cache: Path, environment: dict[str, str]) -> subprocess.Popen[str]:
    """A `tool-resolve` that is up and waiting for the origin URL on its standard
    input."""
    return subprocess.Popen(
        _resolve_command(cache),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
    )


def _release(child: subprocess.Popen[str], url: str) -> None:
    """Hand `child` the origin URL, which is what it has been waiting for.

    The input is closed and given up, so that `communicate` has no input left to flush
    and does not touch a closed file.
    """
    assert child.stdin is not None
    child.stdin.write(f"{url}\n")
    child.stdin.close()
    child.stdin = None


def _finish(child: subprocess.Popen[str]) -> tuple[int, str, str]:
    """The status, standard output and standard error of a child whose input was given.

    Both pipes are read together under a deadline, so a child that does not end fails
    the case with `TimeoutExpired` and does not hold the run.
    """
    out, err = child.communicate(timeout=command_timeout())
    return child.returncode, out, err


def test_resolves_started_together_on_empty_cache_all_succeed_with_one_verified_entry(
    origin: Origin, cache: Path
) -> None:
    environment = child_environment({})
    children = [_start(cache, environment) for _ in range(PARALLEL_RESOLVES)]
    for child in children:
        _release(child, origin.url)

    outcomes = [_finish(child) for child in children]

    failures = [(code, err) for code, _, err in outcomes if code != 0]
    assert failures == [], (
        f"{len(failures)} of {PARALLEL_RESOLVES} failed: {failures[:2]}"
    )
    answers = {out for _, out, _ in outcomes}
    assert len(answers) == 1, "every resolve names the same commit and folder"
    commit = origin.rev(FLOOR)
    assert sorted(path.name for path in (cache / "export").iterdir()) == [commit], (
        "one finished entry, and no partial folder of a resolve that lost the race"
    )
    again = run_module(
        ["tool-resolve", "--ref", FLOOR, "--cache-dir", str(cache)], origin.url
    )
    assert again.returncode == 0, again.stderr
    assert again.stdout == next(iter(answers)), (
        "the entry the resolves made passes its check"
    )


@contextmanager
def _origin_that_never_answers() -> Iterator[tuple[int, threading.Event]]:
    """A port that accepts connections and says nothing, and an event set once one has
    come.

    A git that is connected to it is waiting, so the event is readiness of the
    resolver's call.
    """
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port: int = listener.getsockname()[1]
    connected = threading.Event()
    held: list[socket.socket] = []

    def accept() -> None:
        try:
            connection, _ = listener.accept()
        except OSError:
            return
        held.append(connection)
        connected.set()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        yield port, connected
    finally:
        listener.close()
        for connection in held:
            connection.close()
        thread.join(timeout=command_timeout())


def test_a_resolver_ended_by_sigterm_removes_the_user_name_file_it_made(
    cache: Path, tmp_path: Path
) -> None:
    """The user name of an https origin is given to git in a file, which a password
    never is."""
    name = secret_text()
    scratch = generated_root(tmp_path)
    environment = {**child_environment({}), "TMPDIR": str(scratch)}

    with _origin_that_never_answers() as (port, connected):
        child = _start(cache, environment)
        _release(child, f"http://{name}@127.0.0.1:{port}/repo.git")
        assert connected.wait(timeout=command_timeout()), "git never reached the origin"
        assert list(scratch.glob("tool-ref-*")), (
            "the file with the name exists while git runs"
        )
        child.send_signal(signal.SIGTERM)
        status, out, err = _finish(child)

    assert status != 0
    assert out == ""
    assert name not in err
    assert list(scratch.glob("tool-ref-*")) == [], (
        "a resolver that timeout ended leaves no folder with the user name in it"
    )


def test_sigterm_ends_the_command_with_the_signal_status_and_gives_the_handler_back(
    cache: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def reached_no_handler_of_the_command(signum: int, frame: FrameType | None) -> None:
        raise AssertionError("the command had no handler of its own for SIGTERM")

    def ended(*arguments: object, **keywords: object) -> object:
        os.kill(os.getpid(), signal.SIGTERM)
        raise AssertionError("the signal was not delivered as an exit")

    # This handler stands where the command's would, so a command with none fails the
    # case instead of ending the run that is testing it.
    before = signal.signal(signal.SIGTERM, reached_no_handler_of_the_command)
    try:
        monkeypatch.setattr(tool_ref_module(), "resolve", ended)

        done = run_cli(
            capsys,
            monkeypatch,
            ["tool-resolve", "--ref", FLOOR, "--cache-dir", str(cache)],
            "",
        )

        assert done.code == 128 + signal.SIGTERM
        assert signal.getsignal(signal.SIGTERM) == reached_no_handler_of_the_command, (
            "the command's handler is for its run only and the one before it is given "
            "back"
        )
    finally:
        signal.signal(signal.SIGTERM, before)
