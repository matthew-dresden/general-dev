"""Tests for `devcontainer_config.forwards`, the detached forward lifecycle.

`make connect-start` opens the SSM forward as a daemon and returns once the
transport announces readiness; `status`, `stop`, `refresh` and `list` manage
the daemon from its per-instance record. These tests pin that contract
hermetically: a fake spawner launches a stand-in child that writes whatever
the test queues to the log, aliveness and signal delivery are injected so
no real process is ever probed or signalled, and the port probe is a
callable the test owns. The transport's readiness marker -- the line it
prints only after the docker context answered a handshake through the
tunnel -- is the confirmation the open path accepts, but never on its own:
every spawn empties the log first, so only the current attempt's lines are
readable, and the recorded port must answer a real TCP probe before
success. The tests pin both confirmations and every failure around them: a
child that dies first, a poll limit exhausted (with the child stopped,
never orphaned), a stale line that must not satisfy a new attempt, a port
that never answers, a stop whose port refuses to close, and a record that
cannot be parsed.
"""

from __future__ import annotations

import builtins
import io
import json
import os
import signal
import socket
import subprocess
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from conftest import _repo_root
from deep_json import (
    deep_text,
    names_the_file_and_nothing_in_it,
    over_deep_documents,
    refusal,
)
from devcontainer_config import forwards, instances
from devcontainer_config.forwards import ForwardError, ForwardRecord
from devcontainer_config.hostprobe import CommandResult
from executable_support import (
    MISSING_PROGRAMS,
    REPORTED_STDERR,
    REPORTED_STDOUT,
    child_timeout_seconds,
    only_on_path,
    read_report,
    standard_input_is_a_pipe,
    started_commands,
    tool_reporting_how_it_was_started,
)
from gd_kit.launch import PROGRAM_NOT_FOUND
from refusal_support import name_too_long
from repo_origin_support import context_name, origin_repo

READINESS_LINE = (
    f"{forwards.READINESS_MARKER} docker context 'ctx' -> i-abc over SSM.\n"
)

# A pid no process can hold, for the records and fake daemons whose pid the stop path
# probes with a real `os.kill(pid, 0)`. A small invented pid can belong to a real
# process on the machine that runs the suite, which then looks like a daemon that
# refuses to stop.
_NO_SUCH_PID = 999_999_999


def _fake_pid(ordinal: int) -> int:
    """A process id no machine has, distinct per `ordinal`.

    The lifecycle probes a recorded pid with a real `os.kill(pid, 0)`, which
    answers "alive" for any process this user can signal and for any root-owned
    one it cannot (a PermissionError). A small invented pid can therefore name a
    real process on the machine running the suite. These sit above every
    pid limit a kernel sets, so the probe answers "no such process" everywhere.
    """
    return _NO_SUCH_PID - ordinal


# The fake children registered by pid, so the autouse fixture below can
# route the GROUP signals the production stop sends (`os.killpg`, pid ==
# pgid for a start_new_session daemon) to the fake's own hooks.
_GROUP_SIGNAL_ROUTES: dict[int, _FakePopen] = {}


@pytest.fixture(autouse=True)
def _killpg_reaches_the_fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Route `os.killpg` to the fake children.

    The daemon is stopped by GROUP signal, which a fake child cannot answer
    for real: a signal aimed at a registered fake's pid invokes that fake's
    terminate() (SIGINT/SIGTERM) or kill() (SIGKILL), so the stop
    assertions keep reading the same attributes the production stop sets.
    A pid no fake registered raises ProcessLookupError, the same answer a
    vanished group gives the real call -- which is exactly what the
    lifecycle's stop path expects for the throwaway pids a record carries.
    """

    def fake_killpg(pid: int, sig: int) -> None:
        process = _GROUP_SIGNAL_ROUTES.get(pid)
        if process is None:
            raise ProcessLookupError(f"no fake child registered for pid {pid}")
        if sig == signal.SIGKILL:
            process.kill()
        else:
            process.terminate()

    monkeypatch.setattr(os, "killpg", fake_killpg)


@pytest.fixture(autouse=True)
def _docker_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point DOCKER_CONFIG at a per-test directory.

    The forward record and log live under `instances.certs_dir`, which
    honors DOCKER_CONFIG; setting it here keeps every test's state on
    `tmp_path` and away from the operator's real `~/.docker/certs` (the
    same guard `tests/test_instance_ops.py` installs).
    """
    docker_config = tmp_path / "docker-config"
    docker_config.mkdir()
    monkeypatch.setenv("DOCKER_CONFIG", str(docker_config))
    return docker_config


class _FakePopen:
    """A child handle stand-in: pid, poll(), terminate(), kill(), wait()."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        _GROUP_SIGNAL_ROUTES[pid] = self

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = 0

    def wait(self, timeout: float | None = None) -> int:
        return 0


class _Spawner:
    """A spawner double standing in for a healthy child unless told otherwise.

    By default it writes the transport's readiness announcement to the log
    it was handed -- what a real, successful child does -- so the tests that
    exercise the happy path need no log plumbing. Tests that need a silent
    or dying child pass `announce=False` and write (or skip) the log
    themselves.
    """

    def __init__(self, pid: int = _fake_pid(4242), *, announce: bool = True) -> None:
        self.pid = pid
        self.announce = announce
        self.argv: tuple[str, ...] | None = None
        self.log_path: Path | None = None
        self.process = _FakePopen(pid)

    def __call__(self, argv: object, log_path: Path) -> _FakePopen:
        assert isinstance(argv, (list, tuple))
        self.argv = tuple(argv)
        self.log_path = log_path
        if self.announce:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(READINESS_LINE, encoding="utf-8")
        return self.process


def _child_argv() -> tuple[str, ...]:
    return forwards.child_argv("i-abc", "general-dev-x", "profile", "us-east-1")


def _git_root(tmp_path: Path) -> Path:
    """A scratch git checkout with the origin `tests/repo_origin_support.py` fixes."""
    return origin_repo(tmp_path)


def _record(
    tmp_path: Path, instance: str, *, pid: int = _fake_pid(4242), port: int = 50000
) -> None:
    path = forwards.record_path(instance)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = ForwardRecord(
        pid=pid,
        instance=instance,
        instance_id="i-abc",
        context="general-dev-x",
        port=port,
        argv=_child_argv(),
        log=str(forwards.log_path(instance)),
        started_at="2026-09-30T12:00:00+00:00",
    )
    path.write_text(record.to_json(), encoding="utf-8")


# ---------------------------------------------------------------------------
# open: spawn, confirm readiness, record; idempotent when already open.
# ---------------------------------------------------------------------------


_FAKE_PID_ORDINALS = range(10_000)


def test_no_fake_pid_names_a_live_process_on_this_machine() -> None:
    """The invented pids are unreal by construction, so the real liveness probe the
    lifecycle runs on a recorded pid answers dead for every one of them."""
    alive = [
        ordinal
        for ordinal in _FAKE_PID_ORDINALS
        if forwards.process_alive(_fake_pid(ordinal))
    ]
    assert not alive, (
        f"fake pids for ordinals {alive} name live processes on this machine"
    )


def test_open_spawns_the_transport_confirms_and_records(tmp_path: Path) -> None:
    tmp_path = _git_root(tmp_path)
    spawner = _Spawner(pid=_fake_pid(777))
    port_probe_calls: list[str] = []

    def runner(command: Sequence[str], timeout_seconds: float | None) -> CommandResult:
        port_probe_calls.append(" ".join(str(part) for part in command))
        return CommandResult(
            exit_code=0,
            stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}}),
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", runner)
        message = forwards.open_forward(
            "i-abc",
            "general-dev-x",
            "profile",
            "us-east-1",
            tmp_path,
            spawner=spawner,
            poll_clock=lambda _seconds: None,
            port_probe=lambda _port: True,
        )

    assert f"pid {_fake_pid(777)}" in message and "51368" in message
    assert spawner.argv is not None
    assert spawner.argv[1:3] == ("-u", "-m")
    assert spawner.argv[3:5] == ("devcontainer_config.transport", "connect")
    assert "--instance-id" in spawner.argv and "i-abc" in spawner.argv
    assert "--profile" in spawner.argv and "--region" in spawner.argv
    assert any("docker" in call and "context" in call for call in port_probe_calls)
    record = forwards.read_record("x")
    assert record is not None and record.pid == _fake_pid(777) and record.port == 51368
    assert record.argv == spawner.argv


def test_open_polls_until_the_readiness_marker_arrives(tmp_path: Path) -> None:
    tmp_path = _git_root(tmp_path)
    spawner = _Spawner(announce=False)
    polls: list[float] = []

    def runner(_command: object, _timeout: float | None) -> CommandResult:
        return CommandResult(
            exit_code=0,
            stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}}),
        )

    def write_marker_later(_seconds: float) -> None:
        polls.append(_seconds)
        log = spawner.log_path
        assert log is not None
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(READINESS_LINE, encoding="utf-8")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", runner)
        message = forwards.open_forward(
            "i-abc",
            "general-dev-x",
            "profile",
            "us-east-1",
            tmp_path,
            spawner=spawner,
            poll_clock=write_marker_later,
            port_probe=lambda _port: True,
        )

    assert "is open" in message
    assert polls, "the open path must poll, never return before the marker"


def test_open_is_idempotent_when_the_daemon_is_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path = _git_root(tmp_path)
    _record(tmp_path, "x", pid=os.getpid(), port=51368)
    spawner = _Spawner()

    message = forwards.open_forward(
        "i-abc",
        "general-dev-x",
        "profile",
        "us-east-1",
        tmp_path,
        spawner=spawner,
        poll_clock=lambda _seconds: None,
    )

    assert "already open" in message
    assert spawner.argv is None, "a live forward must never be spawned over"


def test_open_replaces_a_stale_record_and_says_so(tmp_path: Path) -> None:
    tmp_path = _git_root(tmp_path)
    _record(tmp_path, "x", pid=_NO_SUCH_PID, port=51368)
    spawner = _Spawner()

    def runner(_command: object, _timeout: float | None) -> CommandResult:
        return CommandResult(
            exit_code=0,
            stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}}),
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", runner)
        message = forwards.open_forward(
            "i-abc",
            "general-dev-x",
            "profile",
            "us-east-1",
            tmp_path,
            spawner=spawner,
            poll_clock=lambda _seconds: None,
            port_probe=lambda _port: True,
        )

    assert "stale record" in message
    assert f"pid {_fake_pid(4242)}" in message


def test_open_raises_with_the_log_tail_when_the_child_dies_first(
    tmp_path: Path,
) -> None:
    tmp_path = _git_root(tmp_path)
    log = tmp_path / "log-will-be-created-by-spawner"

    def fail_fast(_argv: object, log_path: Path) -> _FakePopen:
        nonlocal log
        log = log_path
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("ERROR: expired SSO session\n", encoding="utf-8")
        child = _Spawner().process
        child.returncode = 1
        return child

    with pytest.raises(ForwardError) as exc_info:
        forwards.open_forward(
            "i-abc",
            "general-dev-x",
            "profile",
            "us-east-1",
            tmp_path,
            spawner=fail_fast,
            poll_clock=lambda _seconds: None,
        )

    assert "exited before announcing readiness" in str(exc_info.value)
    assert "expired SSO session" in str(exc_info.value)


def test_open_stops_the_child_and_raises_when_the_limit_is_exhausted(
    tmp_path: Path,
) -> None:
    tmp_path = _git_root(tmp_path)
    spawner = _Spawner(announce=False)

    with pytest.raises(ForwardError, match="announced no readiness"):
        forwards.open_forward(
            "i-abc",
            "general-dev-x",
            "profile",
            "us-east-1",
            tmp_path,
            spawner=spawner,
            poll_clock=lambda _seconds: None,
            poll_limit=2,
        )

    assert spawner.process.terminated, "a hung spawn must be stopped, never orphaned"


def test_open_raises_when_the_forwarded_port_cannot_be_read(tmp_path: Path) -> None:
    tmp_path = _git_root(tmp_path)
    spawner = _Spawner()

    def broken_port_reader(*_args: object) -> int:
        raise instances.InstancesError("docker context 'general-dev-x' not found")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", broken_port_reader)
        with pytest.raises(ForwardError, match="forwarded port"):
            forwards.open_forward(
                "i-abc",
                "general-dev-x",
                "profile",
                "us-east-1",
                tmp_path,
                spawner=spawner,
                poll_clock=lambda _seconds: None,
            )


# ---------------------------------------------------------------------------
# The open budget: FORWARD_OPEN_TIMEOUT_SECONDS governs the open poll, the
# relay kind's default sits above the listener start its connect flow runs
# synchronously (the transport's own 240s budget would always exhaust the
# generic 60s default first), an explicit value wins for every kind, and
# the exhaustion message names the variable that widens the budget.
# ---------------------------------------------------------------------------


def test_open_poll_limit_converts_the_env_timeouts_into_polls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(forwards.OPEN_TIMEOUT_ENV_VAR, "5")
    assert forwards._open_poll_limit() == 10
    monkeypatch.setenv(forwards.STOP_TIMEOUT_ENV_VAR, "4")
    assert forwards._stop_poll_limit() == 8
    monkeypatch.setenv(forwards.OPEN_TIMEOUT_ENV_VAR, "not-a-number")
    with pytest.raises(ForwardError, match="FORWARD_OPEN_TIMEOUT_SECONDS"):
        forwards._open_poll_limit()
    monkeypatch.setenv(forwards.STOP_TIMEOUT_ENV_VAR, "0")
    with pytest.raises(ForwardError, match="FORWARD_STOP_TIMEOUT_SECONDS"):
        forwards._stop_poll_limit()


def test_open_poll_limit_gives_the_relay_kind_the_larger_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(forwards.OPEN_TIMEOUT_ENV_VAR, raising=False)
    assert forwards._open_poll_limit() == forwards._OPEN_POLL_LIMIT_DEFAULT
    relay_default = forwards._open_poll_limit(relay=True)
    assert relay_default == forwards._OPEN_POLL_LIMIT_RELAY_DEFAULT
    assert relay_default * forwards.OPEN_POLL_SECONDS > 240, (
        "the relay default must exceed the listener start's 240-second budget"
    )
    # An explicit value wins for the relay kind too.
    monkeypatch.setenv(forwards.OPEN_TIMEOUT_ENV_VAR, "30")
    assert forwards._open_poll_limit(relay=True) == 60


def test_open_poll_limit_gives_the_iap_kind_the_larger_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The iap transport's own worst case is its boot-race retry loop -- three
    readiness attempts at GCP_TUNNEL_CONNECT_TIMEOUT (default 60) plus the
    paces between them -- so the open budget must sit above that, and an
    explicit FORWARD_OPEN_TIMEOUT_SECONDS wins for the kind as for any
    other."""
    monkeypatch.delenv(forwards.OPEN_TIMEOUT_ENV_VAR, raising=False)
    assert forwards._open_poll_limit() == forwards._OPEN_POLL_LIMIT_DEFAULT
    iap_default = forwards._open_poll_limit(iap=True)
    assert iap_default == forwards._OPEN_POLL_LIMIT_RELAY_DEFAULT
    assert iap_default * forwards.OPEN_POLL_SECONDS > 180, (
        "the iap default must exceed the transport's 3x60s retry worst case "
        "plus the paces between attempts"
    )
    # An explicit value wins for the iap kind too.
    monkeypatch.setenv(forwards.OPEN_TIMEOUT_ENV_VAR, "30")
    assert forwards._open_poll_limit(iap=True) == 60


def test_iap_open_uses_the_larger_budget_and_names_the_env_var_on_exhaustion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cold iap connect can burn its own retry budget before announcing: the
    open must not kill a daemon that was still inside its boot-race
    retries, and the exhaustion must say which variable widens the wait."""
    tmp_path = _git_root(tmp_path)
    _write_gcp_address("x")
    spawner = _Spawner(announce=False)
    polls: list[float] = []
    monkeypatch.delenv(forwards.OPEN_TIMEOUT_ENV_VAR, raising=False)

    with pytest.raises(ForwardError) as exc_info:
        forwards.open_forward(
            "unused-for-iap",
            "general-dev-x",
            "",
            "",
            tmp_path,
            kind=forwards.KIND_IAP,
            engine={"zone": _GCP_ZONE},
            spawner=spawner,
            poll_clock=polls.append,
        )

    assert len(polls) == forwards._OPEN_POLL_LIMIT_RELAY_DEFAULT, (
        "the iap kind runs the 600-poll (300s) default, not the generic 60s one"
    )
    assert forwards.OPEN_TIMEOUT_ENV_VAR in str(exc_info.value)
    assert spawner.process.terminated, (
        "a hung spawn must still be stopped, never orphaned"
    )


def test_ssm_open_exhausts_at_the_default_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path = _git_root(tmp_path)
    spawner = _Spawner(announce=False)
    polls: list[float] = []
    monkeypatch.delenv(forwards.OPEN_TIMEOUT_ENV_VAR, raising=False)

    with pytest.raises(ForwardError, match="announced no readiness"):
        forwards.open_forward(
            "i-abc",
            "general-dev-x",
            "profile",
            "us-east-1",
            tmp_path,
            spawner=spawner,
            poll_clock=polls.append,
        )

    assert len(polls) == forwards._OPEN_POLL_LIMIT_DEFAULT
    assert spawner.process.terminated


def test_relay_open_uses_the_relay_budget_and_names_the_env_var_on_exhaustion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cold relay connect starts the VM listener before the marker prints:
    the open must budget above that start, and the exhaustion must say which
    variable widens the wait."""
    tmp_path = _git_root(tmp_path)
    _write_relay_address("x")
    spawner = _Spawner(announce=False)
    polls: list[float] = []
    monkeypatch.delenv(forwards.OPEN_TIMEOUT_ENV_VAR, raising=False)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", _context_port_stub)
        with pytest.raises(ForwardError) as exc_info:
            forwards.open_forward(
                "unused-for-relay",
                "general-dev-x",
                "",
                "",
                tmp_path,
                kind=forwards.KIND_RELAY,
                spawner=spawner,
                poll_clock=polls.append,
            )

    assert len(polls) == forwards._OPEN_POLL_LIMIT_RELAY_DEFAULT, (
        "the relay kind runs the 600-poll (300s) default, not the generic 60s one"
    )
    assert forwards.OPEN_TIMEOUT_ENV_VAR in str(exc_info.value)
    assert spawner.process.terminated, (
        "a hung spawn must still be stopped, never orphaned"
    )


def test_an_env_override_wins_over_every_kind_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path = _git_root(tmp_path)
    spawner = _Spawner(announce=False)
    polls: list[float] = []
    monkeypatch.setenv(forwards.OPEN_TIMEOUT_ENV_VAR, "10")

    with pytest.raises(ForwardError, match="announced no readiness"):
        forwards.open_forward(
            "i-abc",
            "general-dev-x",
            "profile",
            "us-east-1",
            tmp_path,
            spawner=spawner,
            poll_clock=polls.append,
        )

    assert len(polls) == 20, "10 seconds at the 0.5s cadence"


def test_refresh_takes_the_relay_budget_from_the_recorded_engine_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refresh re-runs a relay daemon's recorded command, listener start
    included, so the record's own kind must select the larger budget."""
    tmp_path = _git_root(tmp_path)
    _write_relay_address("x")

    def runner(_command: object, _timeout: float | None) -> CommandResult:
        return CommandResult(
            exit_code=0,
            stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}}),
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", runner)
        forwards.open_forward(
            "unused-for-relay",
            "general-dev-x",
            "",
            "",
            tmp_path,
            kind=forwards.KIND_RELAY,
            spawner=_Spawner(pid=_NO_SUCH_PID),
            poll_clock=lambda _seconds: None,
            port_probe=lambda _port: True,
        )
    record = forwards.read_record("x")
    assert record is not None and record.engine_kind == forwards.KIND_RELAY

    silent = _Spawner(announce=False)
    polls: list[float] = []
    monkeypatch.delenv(forwards.OPEN_TIMEOUT_ENV_VAR, raising=False)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", runner)
        # The refresh first stops the recorded daemon, and the stop checks that its port
        # is closed with a real connection to 127.0.0.1. The recorded port is an
        # invented one, and anything on the machine that happens to answer there, or a
        # connection that reaches itself on an ephemeral port, adds a poll and breaks
        # the exact count below. The stop is not what this test measures, so it finds
        # the port closed.
        mp.setattr(forwards, "port_listening", lambda _port: False)
        with pytest.raises(ForwardError, match="announced no readiness"):
            forwards.refresh_forward(
                "x",
                tmp_path,
                spawner=silent,
                poll_clock=polls.append,
                port_probe=lambda _port: True,
            )

    assert len(polls) == forwards._OPEN_POLL_LIMIT_RELAY_DEFAULT
    assert silent.process.terminated


# ---------------------------------------------------------------------------
# The exhaustion stop: `_stop_child` reaches the daemon's whole process
# group (the spawn detaches with start_new_session=True, so pid == pgid)
# and escalates SIGINT, SIGTERM, SIGKILL -- the same discipline the stop
# path's group stop applies -- so a readiness or verify exhaustion can
# never leave the transport's own children holding the port behind a dead
# wrapper.
# ---------------------------------------------------------------------------


def test_stop_child_signals_the_process_group_with_the_escalation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A child that ignores SIGINT and SIGTERM is answered with SIGKILL, and
    every signal lands on the group, never the bare pid."""
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: sent.append((pid, sig)))
    waits = {"count": 0}

    class _StubbornChild:
        pid = 4711

        def wait(self, timeout: float | None = None) -> int:
            waits["count"] += 1
            if waits["count"] <= 2:
                assert timeout is not None, "a wait with no timeout never expires"
                raise subprocess.TimeoutExpired(cmd="child", timeout=timeout)
            return 0

    forwards._stop_child(_StubbornChild())

    assert sent == [
        (4711, signal.SIGINT),
        (4711, signal.SIGTERM),
        (4711, signal.SIGKILL),
    ], f"the escalation order and the group target are the contract: {sent}"
    assert waits["count"] == 3


def test_stop_child_treats_a_vanished_group_as_already_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A group whose last member already exited ends the stop immediately."""
    sent: list[tuple[int, int]] = []

    def raise_missing(pid: int, sig: int) -> None:
        sent.append((pid, sig))
        raise ProcessLookupError

    monkeypatch.setattr(os, "killpg", raise_missing)
    waits: list[float | None] = []

    class _Child:
        pid = 5

        def wait(self, timeout: float | None = None) -> int:
            waits.append(timeout)
            return 0

    forwards._stop_child(_Child())

    assert sent == [(5, signal.SIGINT)], (
        "only the first signal is sent before the exit wins"
    )
    assert waits == [None], "the vanished group reaps the child and returns"


# ---------------------------------------------------------------------------
# Stale-log regression: readiness can only be satisfied by the current
# attempt. A connect-stop removes the record but leaves the daemon log; an
# open that appended to it and scanned it whole declared the new forward
# open on the previous daemon's `Connected:` line while the tunnel was
# still establishing, and the container check that followed hit a refused
# connection. The fix under test: every spawn empties the log first, and
# the recorded port must answer a real probe before success.
# ---------------------------------------------------------------------------


def _context_port_stub(_command: object, _timeout: float | None) -> CommandResult:
    """The port read the regression tests drive: a context carrying
    tcp://127.0.0.1:51368."""
    return CommandResult(
        exit_code=0, stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}})
    )


def test_open_is_never_satisfied_by_a_stale_logs_readiness_line(tmp_path: Path) -> None:
    """A pre-seeded `Connected:` line with a silent child cannot fake an open.

    The stale line sits in the log exactly as a previous daemon left it
    after its stop; this attempt's child writes nothing and serves nothing.
    The open must keep polling and fail -- never return success on content
    an earlier attempt wrote.
    """
    tmp_path = _git_root(tmp_path)
    log = forwards.log_path("x")
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(READINESS_LINE, encoding="utf-8")
    spawner = _Spawner(announce=False)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", _context_port_stub)
        with pytest.raises(ForwardError, match="announced no readiness"):
            forwards.open_forward(
                "i-abc",
                "general-dev-x",
                "profile",
                "us-east-1",
                tmp_path,
                spawner=spawner,
                poll_clock=lambda _seconds: None,
                poll_limit=3,
            )


def test_second_open_is_satisfied_only_by_the_new_attempts_own_line(
    tmp_path: Path,
) -> None:
    """Truncate semantics across two opens of one instance.

    The first daemon's readiness line survives its stop in the log; the
    second open must begin from an emptied log -- pinned by what the spawn
    finds in the file -- and succeed only once its own attempt has written
    the marker, never on the leftover line.
    """
    tmp_path = _git_root(tmp_path)
    log = forwards.log_path("x")
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(READINESS_LINE, encoding="utf-8")
    contents_at_spawn: list[str] = []
    new_attempt_wrote: list[bool] = []

    class _RecordingSpawner(_Spawner):
        def __call__(self, argv: object, log_path: Path) -> _FakePopen:
            contents_at_spawn.append(log_path.read_text(encoding="utf-8"))
            return super().__call__(argv, log_path)

    def write_the_new_line(_seconds: float) -> None:
        new_attempt_wrote.append(True)
        log.write_text(READINESS_LINE, encoding="utf-8")

    spawner = _RecordingSpawner(announce=False)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", _context_port_stub)
        message = forwards.open_forward(
            "i-abc",
            "general-dev-x",
            "profile",
            "us-east-1",
            tmp_path,
            spawner=spawner,
            poll_clock=write_the_new_line,
            port_probe=lambda _port: True,
        )

    assert "is open" in message
    assert contents_at_spawn == [""], "the second spawn must begin from an emptied log"
    assert new_attempt_wrote, "success must wait for the new attempt's own line"


def test_refresh_is_satisfied_only_by_the_new_attempts_own_line(tmp_path: Path) -> None:
    """Refresh re-runs the recorded argv and polls the same log, so the same
    per-attempt guarantee must hold there: the replaced daemon's leftover
    line can never satisfy the refresh's own readiness wait."""
    tmp_path = _git_root(tmp_path)
    _record(tmp_path, "x", pid=_NO_SUCH_PID, port=51368)
    log = forwards.log_path("x")
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(READINESS_LINE, encoding="utf-8")
    spawner = _Spawner(announce=False)
    new_attempt_wrote: list[bool] = []

    def write_the_new_line(_seconds: float) -> None:
        new_attempt_wrote.append(True)
        log.write_text(READINESS_LINE, encoding="utf-8")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", _context_port_stub)
        message = forwards.refresh_forward(
            "x",
            tmp_path,
            spawner=spawner,
            poll_clock=write_the_new_line,
            port_probe=lambda _port: True,
        )

    assert "refreshed forward" in message
    assert new_attempt_wrote, "the refresh must wait for the new attempt's own line"


def test_open_fails_when_the_port_never_answers_despite_the_marker(
    tmp_path: Path,
) -> None:
    """The belt behind the belt: even a fresh, current-attempt readiness line
    cannot declare a port that refuses connections open. The daemon is
    stopped (never orphaned) and no record is written."""
    tmp_path = _git_root(tmp_path)
    spawner = _Spawner(pid=_fake_pid(555))

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", _context_port_stub)
        with pytest.raises(ForwardError, match="never accepted a connection"):
            forwards.open_forward(
                "i-abc",
                "general-dev-x",
                "profile",
                "us-east-1",
                tmp_path,
                spawner=spawner,
                poll_clock=lambda _seconds: None,
                port_probe=lambda _port: False,
            )

    assert spawner.process.terminated, (
        "a port that never answers must not orphan the daemon"
    )
    assert forwards.read_record("x") is None, "a failed open writes no record"


# ---------------------------------------------------------------------------
# status and list.
# ---------------------------------------------------------------------------


def test_status_reports_no_forward_without_a_record(tmp_path: Path) -> None:
    status = forwards.status_forward("x")
    assert status.record is None and not status.listening


def test_status_reports_listening_only_when_process_and_port_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record(tmp_path, "x", pid=os.getpid(), port=51368)
    monkeypatch.setattr(forwards, "port_listening", lambda _port: True)
    assert forwards.status_forward("x").listening

    monkeypatch.setattr(forwards, "port_listening", lambda _port: False)
    status = forwards.status_forward("x")
    assert status.process_alive and not status.listening


def test_status_reports_a_stale_record_when_the_process_is_gone(tmp_path: Path) -> None:
    _record(tmp_path, "x", pid=_NO_SUCH_PID, port=51368)
    status = forwards.status_forward("x")
    assert not status.process_alive and not status.listening
    assert status.port_listening is None, "the port is not probed for a dead daemon"


def test_list_covers_every_discovered_instance_in_discover_order(
    tmp_path: Path,
) -> None:
    (tmp_path / "remote-instances" / "beta").mkdir(parents=True)
    (tmp_path / "remote-instances" / "alpha").mkdir(parents=True)
    statuses = forwards.list_forwards(tmp_path)
    assert [status.instance for status in statuses] == sorted(["beta", "alpha"])


# ---------------------------------------------------------------------------
# stop: SIGINT first, escalation, port-closed verification, record removal.
# ---------------------------------------------------------------------------


def test_stop_sends_sigint_first_then_verifies_the_port_closed(tmp_path: Path) -> None:
    _record(tmp_path, "x", pid=_fake_pid(4242), port=51368)
    sent: list[tuple[int, int]] = []
    alive = {"value": True}

    def send(pid: int, sig: int) -> None:
        sent.append((pid, sig))
        alive["value"] = False

    message = forwards.stop_forward(
        "x",
        send_signal=send,
        alive_probe=lambda _pid: alive["value"],
        listening_probe=lambda _port: False,
        poll_clock=lambda _seconds: None,
    )

    assert sent == [(_fake_pid(4242), signal.SIGINT)]
    assert "stopped forward" in message
    assert forwards.read_record("x") is None


def test_stop_escalates_sigint_sigterm_sigkill_until_the_process_dies(
    tmp_path: Path,
) -> None:
    _record(tmp_path, "x", pid=_fake_pid(4242), port=51368)
    sent: list[tuple[int, int]] = []
    alive = {"value": True}

    def send(pid: int, sig: int) -> None:
        sent.append((pid, sig))
        if sig == signal.SIGKILL:
            alive["value"] = False

    message = forwards.stop_forward(
        "x",
        send_signal=send,
        alive_probe=lambda _pid: alive["value"],
        listening_probe=lambda _port: False,
        poll_clock=lambda _seconds: None,
    )

    assert "stopped forward" in message
    assert [sig for _pid, sig in sent] == [
        signal.SIGINT,
        signal.SIGTERM,
        signal.SIGKILL,
    ]


def test_stop_reports_nothing_to_stop_without_a_record(tmp_path: Path) -> None:
    message = forwards.stop_forward("x", poll_clock=lambda _seconds: None)
    assert "nothing to stop" in message


def test_stop_signals_a_stale_records_group_to_catch_orphaned_members(
    tmp_path: Path,
) -> None:
    """A dead wrapper does not mean a dead tunnel: the group is signalled anyway.

    The wrapper can die while its session-manager-plugin -- still inside the
    daemon's process group -- keeps the port listening, so the stop path
    signals the group best-effort even for a stale record, then verifies the
    port actually closed before removing anything.
    """
    _record(tmp_path, "x", pid=_NO_SUCH_PID, port=51368)
    sent: list[tuple[int, int]] = []

    message = forwards.stop_forward(
        "x",
        send_signal=lambda pid, sig: sent.append((pid, sig)),
        alive_probe=lambda _pid: False,
        listening_probe=lambda _port: False,
        poll_clock=lambda _seconds: None,
    )

    assert "was not running" in message
    assert sent == [(_NO_SUCH_PID, signal.SIGINT)]
    assert forwards.read_record("x") is None


def test_stop_raises_when_the_port_never_closes(tmp_path: Path) -> None:
    _record(tmp_path, "x", pid=_fake_pid(4242), port=51368)

    with pytest.raises(ForwardError, match="still listening") as exc_info:
        forwards.stop_forward(
            "x",
            send_signal=lambda _pid, _sig: None,
            alive_probe=lambda _pid: False,
            listening_probe=lambda _port: True,
            poll_clock=lambda _seconds: None,
            poll_limit=2,
        )

    assert "lsof" in str(exc_info.value)
    assert forwards.read_record("x") is not None, (
        "a stop that could not verify the tunnel closed must leave the record in "
        "place: the failure is the report, and the record is what a retry works from"
    )


def test_stop_raises_when_the_port_probe_cannot_answer(tmp_path: Path) -> None:
    _record(tmp_path, "x", pid=_fake_pid(4242), port=51368)

    with pytest.raises(ForwardError, match="could not be probed"):
        forwards.stop_forward(
            "x",
            send_signal=lambda _pid, _sig: None,
            alive_probe=lambda _pid: False,
            listening_probe=lambda _port: None,
            poll_clock=lambda _seconds: None,
        )


def test_stop_reads_its_budget_from_forward_stop_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop path's port-closed wait is the env var's, not a silent default."""
    _record(tmp_path, "x", pid=_fake_pid(4242), port=51368)
    probes: list[int] = []
    monkeypatch.setenv(forwards.STOP_TIMEOUT_ENV_VAR, "2")

    def listening_probe(port: int) -> bool:
        probes.append(port)
        return True

    with pytest.raises(ForwardError, match="still listening"):
        forwards.stop_forward(
            "x",
            send_signal=lambda _pid, _sig: None,
            alive_probe=lambda _pid: False,
            listening_probe=listening_probe,
            poll_clock=lambda _seconds: None,
        )

    assert len(probes) == 4, "2 seconds at the 0.5s cadence"


# ---------------------------------------------------------------------------
# refresh: stop, re-spawn the recorded command, re-record.
# ---------------------------------------------------------------------------


def test_refresh_respawns_the_recorded_command_and_re_records(tmp_path: Path) -> None:
    tmp_path = _git_root(tmp_path)
    _record(tmp_path, "x", pid=_NO_SUCH_PID, port=51368)
    spawner = _Spawner(pid=_fake_pid(8888))

    def runner(_command: object, _timeout: float | None) -> CommandResult:
        return CommandResult(
            exit_code=0,
            stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}}),
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", runner)
        message = forwards.refresh_forward(
            "x",
            tmp_path,
            spawner=spawner,
            poll_clock=lambda _seconds: None,
            port_probe=lambda _port: True,
        )

    assert "refreshed forward" in message and f"pid {_fake_pid(8888)}" in message
    assert spawner.argv == _child_argv()
    record = forwards.read_record("x")
    assert record is not None and record.pid == _fake_pid(8888) and record.port == 51368


def test_refresh_raises_naming_the_remedy_without_a_record(tmp_path: Path) -> None:
    with pytest.raises(ForwardError, match="make connect-start"):
        forwards.refresh_forward("x", tmp_path, poll_clock=lambda _seconds: None)


# ---------------------------------------------------------------------------
# The record survives a round trip; malformed records fail loudly.
# ---------------------------------------------------------------------------


def test_record_round_trips_through_json(tmp_path: Path) -> None:
    _record(tmp_path, "x", pid=_fake_pid(4242), port=51368)
    record = forwards.read_record("x")
    assert record is not None
    again = ForwardRecord.from_json(record.to_json(), forwards.record_path("x"))
    assert again == record


def test_malformed_record_raises_instead_of_reading_as_absent(tmp_path: Path) -> None:
    path = forwards.record_path("x")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ForwardError, match="not valid JSON"):
        forwards.read_record("x")


@over_deep_documents
def test_record_nested_too_deeply_raises_naming_the_file(
    shape: str, depth: int
) -> None:
    marker = uuid.uuid4().hex
    path = forwards.record_path("x")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(deep_text(shape, depth, json.dumps(marker)), encoding="utf-8")

    message = refusal(lambda: forwards.read_record("x"), ForwardError)

    names_the_file_and_nothing_in_it(message, path, marker)


# ---------------------------------------------------------------------------
# The module entry point.
# ---------------------------------------------------------------------------


def test_main_open_prints_the_message_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _git_root(tmp_path)
    spawner = _Spawner(pid=_fake_pid(777))

    def runner(_command: object, _timeout: float | None) -> CommandResult:
        return CommandResult(
            exit_code=0,
            stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}}),
        )

    monkeypatch.setattr(forwards, "_context_port_runner", runner)
    monkeypatch.setattr(forwards, "_default_spawner", spawner)
    monkeypatch.setattr(forwards, "_default_port_probe", lambda _port: True)
    monkeypatch.chdir(root)
    exit_code = forwards.main(
        [
            "open",
            "--instance-id",
            "i-abc",
            "--context",
            "general-dev-x",
            "--profile",
            "profile",
            "--region",
            "us-east-1",
        ]
    )

    assert exit_code == 0
    assert "is open" in capsys.readouterr().out


def test_main_status_reports_any_state_as_a_success(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A correct report -- even `no forward` -- is the outcome, not an error."""
    exit_code = forwards.main(["status", "x"])
    assert exit_code == 0
    assert "no forward" in capsys.readouterr().out


def test_main_stop_reports_and_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = forwards.main(["stop", "x"])
    assert exit_code == 0
    assert "nothing to stop" in capsys.readouterr().out


def test_main_rejects_unknown_commands_and_wrong_argument_counts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert forwards.main(["frobnicate"]) == 2
    assert forwards.main([]) == 2
    assert forwards.main(["status"]) == 1
    captured = capsys.readouterr()
    assert "usage:" in captured.err
    assert "takes exactly 1 argument" in captured.err


def test_main_list_exits_zero_for_a_known_down_forward_and_one_for_a_failed_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _git_root(tmp_path)
    (root / "remote-instances" / "x").mkdir(parents=True)
    monkeypatch.chdir(root)
    assert forwards.main(["list"]) == 0, "a known-down forward is a valid answer"
    _record(root, "x", pid=os.getpid(), port=51368)
    monkeypatch.setattr(forwards, "port_listening", lambda _port: None)
    assert forwards.main(["list"]) == 1, (
        "a probe that cannot answer on a live daemon is the error case"
    )
    assert "port probe failed" in capsys.readouterr().out
    _record(root, "x", pid=_NO_SUCH_PID, port=51368)
    monkeypatch.setattr(forwards, "port_listening", lambda _port: None)
    assert forwards.main(["list"]) == 0, (
        "a stale record's port is never probed, so it is a valid answer, not a probe "
        "failure"
    )
    assert "port probe failed" not in capsys.readouterr().out


def test_module_entry_point_invokes_main_under_the_dunder_guard() -> None:
    """`python3 -m devcontainer_config.forwards` must actually run `main`.

    A module entry point without its `__main__` guard imports and exits 0
    silently -- every make target it backs would then succeed while doing
    nothing, which is the quietest failure a CLI can have. This pins the
    guard's presence and that it calls this module's own main.
    """
    import ast

    source = Path(forwards.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    guards = [
        node
        for node in tree.body
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and ast.unparse(node.test).replace("'", '"') == '__name__ == "__main__"'
    ]
    assert len(guards) == 1, "exactly one __main__ guard must exist on the module"
    calls = [
        ast.unparse(statement)
        for statement in guards[0].body
        if isinstance(statement, (ast.Expr, ast.Raise))
    ]
    assert any("sys.exit(main())" in call for call in calls), (
        "the __main__ guard must exit through this module's own main()"
    )


# ---------------------------------------------------------------------------
# The ssh kind: the child argv, the record's engine kind and endpoint, and
# the open dispatch that accepts the ssh flag form.
# ---------------------------------------------------------------------------

_SSH_ENGINE = {
    "kind": instances.ENGINE_KIND_SSH,
    "host": "engine-x.example.invalid",
    "user": "dev-x",
    "port": 2222,
    "docker_addr": "/var/run/docker-x.sock",
}
_SSH_ENDPOINT = "ssh://dev-x@engine-x.example.invalid:2222"


def test_child_argv_ssh_form_builds_the_transport_ssh_connect_command() -> None:
    argv = forwards.child_argv(
        "x", "general-dev-x", "", "", kind=instances.ENGINE_KIND_SSH, engine=_SSH_ENGINE
    )

    assert argv[1:3] == ("-u", "-m")
    assert argv[3:5] == ("devcontainer_config.transport_ssh", "connect")
    assert argv[5:] == (
        "--name",
        "x",
        "--host",
        "engine-x.example.invalid",
        "--port",
        "2222",
        "--user",
        "dev-x",
        "--docker-addr",
        "/var/run/docker-x.sock",
        "--context",
        "general-dev-x",
    )


def test_child_argv_ssm_form_is_unchanged_by_the_kind_parameter() -> None:
    """The default kind builds the byte-identical ssm vector it always built."""
    assert (
        forwards.child_argv("i-abc", "general-dev-x", "profile", "us-east-1")
        == _child_argv()
    )


def test_child_argv_ssh_requires_the_engine_values() -> None:
    with pytest.raises(ForwardError, match="engine manifest values"):
        forwards.child_argv(
            "x", "general-dev-x", "", "", kind=instances.ENGINE_KIND_SSH
        )


def test_record_round_trips_engine_kind_and_defaults_old_records_to_ssm() -> None:
    record = ForwardRecord(
        pid=_fake_pid(4242),
        instance="x",
        instance_id=_SSH_ENDPOINT,
        context="general-dev-x",
        port=51368,
        argv=_child_argv(),
        log="/log",
        started_at="2026-10-01T12:00:00+00:00",
        engine_kind=instances.ENGINE_KIND_SSH,
    )
    source = forwards.record_path("x")
    again = ForwardRecord.from_json(record.to_json(), source)
    assert again == record

    payload = json.loads(record.to_json())
    del payload["engine_kind"]
    old = ForwardRecord.from_json(json.dumps(payload), source)
    assert old.engine_kind == forwards.KIND_SSM, (
        "a record written before the field existed must read back as the ssm kind"
    )


def test_open_forward_ssh_kind_records_the_endpoint_and_engine_kind(
    tmp_path: Path,
) -> None:
    tmp_path = _git_root(tmp_path)
    spawner = _Spawner(pid=_fake_pid(778))

    def runner(_command: object, _timeout: float | None) -> CommandResult:
        return CommandResult(
            exit_code=0,
            stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}}),
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", runner)
        message = forwards.open_forward(
            "unused-for-ssh",
            "general-dev-x",
            "",
            "",
            tmp_path,
            kind=instances.ENGINE_KIND_SSH,
            engine=_SSH_ENGINE,
            spawner=spawner,
            poll_clock=lambda _seconds: None,
            port_probe=lambda _port: True,
        )

    assert _SSH_ENDPOINT in message
    record = forwards.read_record("x")
    assert record is not None
    assert record.engine_kind == instances.ENGINE_KIND_SSH
    assert record.instance_id == _SSH_ENDPOINT
    assert spawner.argv is not None
    assert spawner.argv[3:5] == ("devcontainer_config.transport_ssh", "connect")


def test_open_forward_ssh_kind_reads_the_manifest_when_no_values_are_given(
    tmp_path: Path,
) -> None:
    tmp_path = _git_root(tmp_path)
    manifest = tmp_path / "remote-instances" / "x" / "engine.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps(_SSH_ENGINE), encoding="utf-8")
    spawner = _Spawner(pid=_fake_pid(779))

    def runner(_command: object, _timeout: float | None) -> CommandResult:
        return CommandResult(
            exit_code=0,
            stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}}),
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", runner)
        forwards.open_forward(
            "unused-for-ssh",
            "general-dev-x",
            "",
            "",
            tmp_path,
            kind=instances.ENGINE_KIND_SSH,
            engine=None,
            spawner=spawner,
            poll_clock=lambda _seconds: None,
            port_probe=lambda _port: True,
        )

    assert spawner.argv is not None
    assert "--host" in spawner.argv and "engine-x.example.invalid" in spawner.argv


def test_open_forward_ssh_kind_refuses_invalid_engine_values(tmp_path: Path) -> None:
    tmp_path = _git_root(tmp_path)

    with pytest.raises(ForwardError, match="unusable"):
        forwards.open_forward(
            "unused-for-ssh",
            "general-dev-x",
            "",
            "",
            tmp_path,
            kind=instances.ENGINE_KIND_SSH,
            engine={**_SSH_ENGINE, "docker_addr": "var/run/docker.sock"},
            spawner=_Spawner(),
            poll_clock=lambda _seconds: None,
        )


def test_main_open_accepts_the_ssh_flag_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _git_root(tmp_path)
    spawner = _Spawner(pid=_fake_pid(780))

    def runner(_command: object, _timeout: float | None) -> CommandResult:
        return CommandResult(
            exit_code=0,
            stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}}),
        )

    monkeypatch.setattr(forwards, "_context_port_runner", runner)
    monkeypatch.setattr(forwards, "_default_spawner", spawner)
    monkeypatch.setattr(forwards, "_default_port_probe", lambda _port: True)
    monkeypatch.chdir(root)

    exit_code = forwards.main(
        [
            "open",
            "--name",
            "x",
            "--host",
            "engine-x.example.invalid",
            "--port",
            "2222",
            "--user",
            "dev-x",
            "--docker-addr",
            "/var/run/docker-x.sock",
            "--context",
            "general-dev-x",
        ]
    )

    assert exit_code == 0
    assert "is open" in capsys.readouterr().out
    record = forwards.read_record("x")
    assert record is not None
    assert record.engine_kind == instances.ENGINE_KIND_SSH
    assert record.instance_id == _SSH_ENDPOINT


def test_main_open_refuses_mixed_or_incomplete_flag_forms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(_git_root(tmp_path))

    mixed = [
        "open",
        "--instance-id",
        "i-abc",
        "--name",
        "x",
        "--context",
        "general-dev-x",
    ]
    assert forwards.main(mixed) == 1
    assert "exactly one transport form" in capsys.readouterr().err

    incomplete = [
        "open",
        "--name",
        "x",
        "--host",
        "engine-x.example.invalid",
        "--context",
        "general-dev-x",
    ]
    assert forwards.main(incomplete) == 1
    err = capsys.readouterr().err
    assert "missing required flags" in err
    for missing in ("port", "user", "docker-addr"):
        assert missing in err


def test_main_open_refuses_a_non_integer_ssh_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(_git_root(tmp_path))

    exit_code = forwards.main(
        [
            "open",
            "--name",
            "x",
            "--host",
            "engine-x.example.invalid",
            "--port",
            "ssh",
            "--user",
            "dev-x",
            "--docker-addr",
            "/var/run/docker-x.sock",
            "--context",
            "general-dev-x",
        ]
    )

    assert exit_code == 1
    assert "--port" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# The relay kind: the child argv, the record's relay pair, and the open
# dispatch that accepts the bare --name/--context form. The relay transport
# reads the engine address record itself, so these tests only prove the
# lifecycle wires the right command and fails fast on a missing record.
# ---------------------------------------------------------------------------

_RELAY_NAMESPACE = "gd-x.servicebus.windows.net"
_RELAY_HYBRID_CONNECTION = "gd-x"
_RELAY_PAIR = f"relay://{_RELAY_NAMESPACE}/{_RELAY_HYBRID_CONNECTION}"


def _write_relay_address(instance: str) -> None:
    instances.write_engine_address(
        _repo_root(),
        instance,
        {
            "relay_namespace": _RELAY_NAMESPACE,
            "hybrid_connection": _RELAY_HYBRID_CONNECTION,
            "vault_name": "gd-vault",
        },
    )


def test_kind_relay_constant_is_the_string_the_make_dispatch_routes_on() -> None:
    assert forwards.KIND_RELAY == "relay"


def test_child_argv_relay_form_builds_the_transport_azure_connect_command() -> None:
    argv = forwards.child_argv("x", "general-dev-x", "", "", kind=forwards.KIND_RELAY)

    assert argv[1:3] == ("-u", "-m")
    assert argv[3:5] == ("devcontainer_config.transport_azure", "connect")
    assert argv[5:] == ("--name", "x", "--context", "general-dev-x")
    assert "--instance-id" not in argv, (
        "the relay route must never carry the ssm form's id"
    )


def test_open_forward_relay_kind_records_the_relay_pair_and_engine_kind(
    tmp_path: Path,
) -> None:
    tmp_path = _git_root(tmp_path)
    _write_relay_address("x")
    spawner = _Spawner(pid=_fake_pid(781))

    def runner(_command: object, _timeout: float | None) -> CommandResult:
        return CommandResult(
            exit_code=0,
            stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}}),
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", runner)
        message = forwards.open_forward(
            "unused-for-relay",
            "general-dev-x",
            "",
            "",
            tmp_path,
            kind=forwards.KIND_RELAY,
            spawner=spawner,
            poll_clock=lambda _seconds: None,
            port_probe=lambda _port: True,
        )

    assert _RELAY_PAIR in message
    record = forwards.read_record("x")
    assert record is not None
    assert record.engine_kind == forwards.KIND_RELAY
    assert record.instance_id == _RELAY_PAIR
    assert spawner.argv is not None
    assert spawner.argv[3:5] == ("devcontainer_config.transport_azure", "connect")
    assert "--name" in spawner.argv and "x" in spawner.argv
    assert "--host" not in spawner.argv, "the relay form carries no ssh engine values"


def test_open_forward_relay_kind_fails_fast_without_the_address_record(
    tmp_path: Path,
) -> None:
    tmp_path = _git_root(tmp_path)
    spawner = _Spawner(pid=_fake_pid(782))

    with pytest.raises(ForwardError) as exc_info:
        forwards.open_forward(
            "unused-for-relay",
            "general-dev-x",
            "",
            "",
            tmp_path,
            kind=forwards.KIND_RELAY,
            spawner=spawner,
            poll_clock=lambda _seconds: None,
            port_probe=lambda _port: True,
        )

    assert "unusable" in str(exc_info.value)
    assert "make instance-deploy INSTANCE=x" in str(exc_info.value), (
        "a missing record names the deploy that writes it, before anything is spawned"
    )
    assert spawner.argv is None, "the failure must precede the spawn"


def test_parse_open_flags_identifies_the_relay_form_by_name_without_host() -> None:
    values, kind = forwards._parse_open_flags(
        ["--name", "x", "--context", "general-dev-x"]
    )
    assert kind == forwards.KIND_RELAY
    assert values == {"name": "x", "context": "general-dev-x"}


def test_parse_open_flags_keeps_the_ssh_form_when_host_is_present() -> None:
    _, kind = forwards._parse_open_flags(
        [
            "--name",
            "x",
            "--host",
            "engine-x.example.invalid",
            "--port",
            "2222",
            "--user",
            "dev-x",
            "--docker-addr",
            "/var/run/docker-x.sock",
            "--context",
            "general-dev-x",
        ]
    )
    assert kind == instances.ENGINE_KIND_SSH


def test_parse_open_flags_refuses_relay_form_carrying_another_forms_flags() -> None:
    with pytest.raises(ForwardError, match="the relay form takes only"):
        forwards._parse_open_flags(
            ["--name", "x", "--context", "general-dev-x", "--port", "22"]
        )


def test_parse_open_flags_refuses_mixed_or_unidentified_forms() -> None:
    with pytest.raises(ForwardError, match="exactly one transport form"):
        forwards._parse_open_flags(
            ["--instance-id", "i-abc", "--name", "x", "--context", "general-dev-x"]
        )
    with pytest.raises(ForwardError, match="exactly one transport form"):
        forwards._parse_open_flags(["--context", "general-dev-x"])


def test_parse_open_flags_refuses_an_incomplete_relay_form() -> None:
    with pytest.raises(ForwardError) as exc_info:
        forwards._parse_open_flags(["--name", "x"])
    assert "missing required flags" in str(exc_info.value)
    assert "context" in str(exc_info.value)


def test_main_open_accepts_the_relay_flag_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _git_root(tmp_path)
    _write_relay_address("x")
    spawner = _Spawner(pid=_fake_pid(783))

    def runner(_command: object, _timeout: float | None) -> CommandResult:
        return CommandResult(
            exit_code=0,
            stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}}),
        )

    monkeypatch.setattr(forwards, "_context_port_runner", runner)
    monkeypatch.setattr(forwards, "_default_spawner", spawner)
    monkeypatch.setattr(forwards, "_default_port_probe", lambda _port: True)
    monkeypatch.chdir(root)

    exit_code = forwards.main(["open", "--name", "x", "--context", "general-dev-x"])

    assert exit_code == 0
    assert "is open" in capsys.readouterr().out
    record = forwards.read_record("x")
    assert record is not None
    assert record.engine_kind == forwards.KIND_RELAY
    assert record.instance_id == _RELAY_PAIR


def test_main_open_relay_form_fails_fast_without_the_address_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(_git_root(tmp_path))

    exit_code = forwards.main(["open", "--name", "x", "--context", "general-dev-x"])

    assert exit_code == 1
    stderr = capsys.readouterr().err
    assert "unusable" in stderr
    assert "make instance-deploy INSTANCE=x" in stderr


def test_default_spawner_creates_the_log_parent_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The daemon's log directory springs into existence with the daemon.

    A first-ever forward on a machine has no `~/.docker/certs/<name>/`
    behind it yet; the production spawner must create it before opening the
    log, or `make connect-start` ends in a bare FileNotFoundError instead
    of a daemon. This is the one test that drives the real spawner: the
    child is a trivial interpreter exit, never a transport.
    """
    log_file = tmp_path / "fresh" / "engine-x" / "forward.log"
    assert not log_file.parent.exists()

    process = forwards._default_spawner(["true"], log_file)
    process.wait()

    assert process.returncode == 0
    assert log_file.parent.is_dir()


def _opened_handles(
    monkeypatch: pytest.MonkeyPatch, path: Path
) -> list[io.BufferedWriter]:
    """The handle of every `open(path, ...)` from now on, so a test can say whether the
    code under test closed it. The file still opens."""
    handles: list[io.BufferedWriter] = []
    real_open = builtins.open

    def recording_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        handle = real_open(file, *args, **kwargs)
        if isinstance(file, str | os.PathLike) and Path(file) == path:
            handles.append(handle)
        return handle

    monkeypatch.setattr(builtins, "open", recording_open)
    return handles


def test_default_spawner_starts_a_detached_child_whose_output_is_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new session, stdin the null device, stdout and stderr the log the caller
    opened and closed, and the program started by the path that was found."""
    name = f"transport-stand-in-{uuid.uuid4().hex}"
    directory = tool_reporting_how_it_was_started(tmp_path, name)
    only_on_path(monkeypatch, directory)
    started = started_commands(monkeypatch)
    log_file = tmp_path / "state" / "forward.log"
    report_file = tmp_path / "report.json"
    opened = _opened_handles(monkeypatch, log_file)

    with standard_input_is_a_pipe():
        process = forwards._default_spawner([name, str(report_file)], log_file)
    try:
        process.wait(timeout=child_timeout_seconds())
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()

    report = read_report(report_file)
    assert started == [[str(directory / name), str(report_file)]]
    assert process.returncode == 0
    assert report["session"] == report["pid"] == process.pid
    assert report["group"] == process.pid
    assert report["session"] != os.getsid(0)
    assert report["stdin_is_the_null_device"]
    assert log_file.read_bytes() == (REPORTED_STDOUT + REPORTED_STDERR).encode()
    assert report["streams"][1]["inode"] == log_file.stat().st_ino
    assert report["streams"][2]["inode"] == log_file.stat().st_ino
    assert [handle.closed for handle in opened] == [True]


@pytest.mark.parametrize("kind", MISSING_PROGRAMS)
def test_default_spawner_raises_a_missing_tool_error_and_closes_the_log(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = MISSING_PROGRAMS[kind](tmp_path, monkeypatch)
    log_file = tmp_path / "state" / "forward.log"
    opened = _opened_handles(monkeypatch, log_file)

    with pytest.raises(PROGRAM_NOT_FOUND):
        forwards._default_spawner([program], log_file)

    assert [handle.closed for handle in opened] == [True]


# ---------------------------------------------------------------------------
# The iap kind: the child argv, the record's gcp triple, and the open
# dispatch that accepts the --zone-distinguished form. The iap transport
# reads the engine address record itself, so these tests only prove the
# lifecycle wires the right command, cross-checks the zone flag against the
# record, and fails fast on a missing or mismatched one.
# ---------------------------------------------------------------------------

_GCP_ZONE = "us-east1-b"
_GCP_PROJECT = "proj-123456"
_GCP_TRIPLE = f"iap://{_GCP_PROJECT}/{_GCP_ZONE}/x"


def _write_gcp_address(instance: str) -> None:
    instances.write_engine_address(
        _repo_root(),
        instance,
        {
            "instance_name": instance,
            "zone": _GCP_ZONE,
            "project_id": _GCP_PROJECT,
            "region": "us-east1",
            "secrets_prefix": instance,
            "state_bucket": f"{instance}-state",
        },
    )


def test_kind_iap_constant_is_the_string_the_make_dispatch_routes_on() -> None:
    assert forwards.KIND_IAP == "iap"


def test_child_argv_iap_form_builds_the_transport_gcp_connect_command() -> None:
    argv = forwards.child_argv("x", "general-dev-x", "", "", kind=forwards.KIND_IAP)

    assert argv[1:3] == ("-u", "-m")
    assert argv[3:5] == ("devcontainer_config.transport_gcp", "connect")
    assert argv[5:] == ("--name", "x", "--context", "general-dev-x")
    assert "--instance-id" not in argv, (
        "the iap route must never carry the ssm form's id"
    )
    assert "--zone" not in argv, (
        "the zone lives in the engine address record the transport reads; "
        "the --zone flag only distinguishes the form at the CLI"
    )


def test_open_forward_iap_kind_records_the_triple_and_engine_kind(
    tmp_path: Path,
) -> None:
    tmp_path = _git_root(tmp_path)
    _write_gcp_address("x")
    spawner = _Spawner(pid=_fake_pid(784))

    def runner(_command: object, _timeout: float | None) -> CommandResult:
        return CommandResult(
            exit_code=0,
            stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}}),
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(forwards, "_context_port_runner", runner)
        message = forwards.open_forward(
            "unused-for-iap",
            "general-dev-x",
            "",
            "",
            tmp_path,
            kind=forwards.KIND_IAP,
            engine={"zone": _GCP_ZONE},
            spawner=spawner,
            poll_clock=lambda _seconds: None,
            port_probe=lambda _port: True,
        )

    assert _GCP_TRIPLE in message
    record = forwards.read_record("x")
    assert record is not None
    assert record.engine_kind == forwards.KIND_IAP
    assert record.instance_id == _GCP_TRIPLE
    assert spawner.argv is not None
    assert spawner.argv[3:5] == ("devcontainer_config.transport_gcp", "connect")
    assert "--name" in spawner.argv and "x" in spawner.argv
    assert "--host" not in spawner.argv, "the iap form carries no ssh engine values"


def test_open_forward_iap_kind_fails_fast_without_the_address_record(
    tmp_path: Path,
) -> None:
    tmp_path = _git_root(tmp_path)
    spawner = _Spawner(pid=_fake_pid(785))

    with pytest.raises(ForwardError) as exc_info:
        forwards.open_forward(
            "unused-for-iap",
            "general-dev-x",
            "",
            "",
            tmp_path,
            kind=forwards.KIND_IAP,
            engine={"zone": _GCP_ZONE},
            spawner=spawner,
            poll_clock=lambda _seconds: None,
            port_probe=lambda _port: True,
        )

    assert "unusable" in str(exc_info.value)
    assert "make instance-deploy INSTANCE=x" in str(exc_info.value), (
        "a missing record names the deploy that writes it, before anything is spawned"
    )
    assert spawner.argv is None, "the failure must precede the spawn"


def test_open_forward_iap_kind_refuses_a_zone_flag_that_disagrees_with_the_record(
    tmp_path: Path,
) -> None:
    """A stale --zone flag fails at open time naming the mismatch, never as a
    daemon dialing the wrong place a spawn later."""
    tmp_path = _git_root(tmp_path)
    _write_gcp_address("x")
    spawner = _Spawner(pid=_fake_pid(786))

    with pytest.raises(ForwardError) as exc_info:
        forwards.open_forward(
            "unused-for-iap",
            "general-dev-x",
            "",
            "",
            tmp_path,
            kind=forwards.KIND_IAP,
            engine={"zone": "europe-west4-c"},
            spawner=spawner,
            poll_clock=lambda _seconds: None,
            port_probe=lambda _port: True,
        )

    message = str(exc_info.value)
    assert "does not match" in message
    assert "europe-west4-c" in message and _GCP_ZONE in message
    assert spawner.argv is None, "the mismatch must precede the spawn"


def test_open_forward_iap_kind_requires_the_zone(tmp_path: Path) -> None:
    spawner = _Spawner(pid=_fake_pid(787))

    with pytest.raises(ForwardError, match="requires the zone"):
        forwards.open_forward(
            "unused-for-iap",
            context_name("x"),
            "",
            "",
            origin_repo(tmp_path),
            kind=forwards.KIND_IAP,
            spawner=spawner,
            poll_clock=lambda _seconds: None,
            port_probe=lambda _port: True,
        )


def test_parse_open_flags_identifies_the_iap_form_by_zone() -> None:
    values, kind = forwards._parse_open_flags(
        ["--name", "x", "--zone", _GCP_ZONE, "--context", "general-dev-x"]
    )
    assert kind == forwards.KIND_IAP
    assert values == {"name": "x", "zone": _GCP_ZONE, "context": "general-dev-x"}


def test_parse_open_flags_keeps_the_relay_form_when_zone_is_absent() -> None:
    _, kind = forwards._parse_open_flags(["--name", "x", "--context", "general-dev-x"])
    assert kind == forwards.KIND_RELAY


def test_parse_open_flags_refuses_a_vector_carrying_both_identifying_flags() -> None:
    """`--host` beside `--zone` is genuine ambiguity: the mixed-forms refusal
    fires, never a quiet pick of whichever branch is checked first."""
    with pytest.raises(ForwardError, match="exactly one transport form"):
        forwards._parse_open_flags(
            [
                "--name",
                "x",
                "--zone",
                _GCP_ZONE,
                "--context",
                "general-dev-x",
                "--host",
                "h",
            ]
        )


def test_parse_open_flags_refuses_iap_form_carrying_a_stray_flag() -> None:
    with pytest.raises(ForwardError, match="the iap form takes only"):
        forwards._parse_open_flags(
            [
                "--name",
                "x",
                "--zone",
                _GCP_ZONE,
                "--context",
                "general-dev-x",
                "--port",
                "22",
            ]
        )


def test_parse_open_flags_refuses_an_incomplete_iap_form() -> None:
    with pytest.raises(ForwardError) as exc_info:
        forwards._parse_open_flags(["--name", "x", "--zone", _GCP_ZONE])
    assert "missing required flags" in str(exc_info.value)
    assert "context" in str(exc_info.value)


def test_main_open_accepts_the_iap_flag_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _git_root(tmp_path)
    _write_gcp_address("x")
    spawner = _Spawner(pid=_fake_pid(788))

    def runner(_command: object, _timeout: float | None) -> CommandResult:
        return CommandResult(
            exit_code=0,
            stdout=json.dumps({"docker": {"Host": "tcp://127.0.0.1:51368"}}),
        )

    monkeypatch.setattr(forwards, "_context_port_runner", runner)
    monkeypatch.setattr(forwards, "_default_spawner", spawner)
    monkeypatch.setattr(forwards, "_default_port_probe", lambda _port: True)
    monkeypatch.chdir(root)

    exit_code = forwards.main(
        ["open", "--name", "x", "--zone", _GCP_ZONE, "--context", "general-dev-x"]
    )

    assert exit_code == 0
    assert "is open" in capsys.readouterr().out
    record = forwards.read_record("x")
    assert record is not None
    assert record.engine_kind == forwards.KIND_IAP
    assert record.instance_id == _GCP_TRIPLE


# ---------------------------------------------------------------------------
# the last refusals, probes and tails the lifecycle's seams carry
# ---------------------------------------------------------------------------


def test_the_production_poll_clock_is_a_real_sleep_of_the_seconds_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one place a real sleep happens, named so nothing else reaches `time`
    directly: the clock the polls are paced by. The bound is the seconds
    given, passed to `time.sleep` whole."""
    seen: list[float] = []
    monkeypatch.setattr(time, "sleep", seen.append)
    forwards.time_sleep(0)
    forwards.time_sleep(3)
    assert seen == [0, 3]


def test_a_record_that_is_not_an_object_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "record.json"
    path.write_text('["a list"]', encoding="utf-8")

    with pytest.raises(ForwardError, match="not a JSON object"):
        ForwardRecord.from_json(path.read_text(encoding="utf-8"), path)


def test_a_record_missing_a_field_is_refused_naming_the_field(tmp_path: Path) -> None:
    path = tmp_path / "record.json"
    path.write_text('{"pid": 1, "instance": "x"}', encoding="utf-8")

    with pytest.raises(ForwardError, match="missing or malformed"):
        ForwardRecord.from_json(path.read_text(encoding="utf-8"), path)


def test_a_record_the_disk_refuses_is_an_error_naming_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = tmp_path / name_too_long(tmp_path)
    monkeypatch.setattr(forwards, "record_path", lambda _instance: refused)

    with pytest.raises(ForwardError, match="could not read"):
        forwards.read_record("x")


def test_removing_a_record_that_is_not_there_is_nothing_to_remove() -> None:
    assert forwards._remove_record("never-opened-abc123") is False


def test_a_process_the_probe_may_not_signal_is_a_live_process() -> None:
    """`os.kill(pid, 0)` on a running process owned by someone else raises
    `PermissionError`, which is the answer "it runs", never "it is gone"."""
    assert forwards.process_alive(1) is True


def test_a_port_probe_that_cannot_ask_answers_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """None is the answer "the probe itself failed", and a caller treats it as
    a loud problem, never as a closed port."""

    def failing_connect(*_args: object, **_kwargs: object) -> object:
        raise OSError("the probe cannot ask")

    monkeypatch.setattr(socket, "create_connection", failing_connect)

    assert forwards.port_listening(51368) is None


def test_a_daemon_log_that_cannot_be_read_is_said_so_in_the_tail(
    tmp_path: Path,
) -> None:
    said = forwards._log_tail(tmp_path / name_too_long(tmp_path))

    assert "could not be read" in said


def test_a_poll_whose_log_has_not_been_written_yet_keeps_polling(
    tmp_path: Path,
) -> None:
    """The child has not written anything yet: a missing log is not an error,
    the poll paces itself, and the limit ends the wait."""
    child = _FakePopen(_fake_pid(31))
    polls: list[float] = []

    with pytest.raises(ForwardError, match="announced no readiness"):
        forwards._poll_open(
            child,
            tmp_path / "absent.log",
            poll_clock=polls.append,
            poll_seconds=0.01,
            poll_limit=2,
        )

    assert child.terminated, "a hung spawn is stopped before the error propagates"
    assert polls == [0.01, 0.01]


def test_a_poll_whose_log_cannot_be_read_ends_naming_the_log(tmp_path: Path) -> None:
    child = _FakePopen(_fake_pid(32))

    with pytest.raises(ForwardError, match="could not read the daemon log"):
        forwards._poll_open(
            child,
            tmp_path / name_too_long(tmp_path),
            poll_clock=lambda _seconds: None,
            poll_seconds=0.01,
            poll_limit=2,
        )


def test_a_child_whose_waits_never_answer_is_waited_for_one_last_time() -> None:
    """Every bounded wait of the escalation ends in `TimeoutExpired`, so the
    stop ends with one unbounded wait: the last thing that can end it."""

    class _Unwaitable(_FakePopen):
        def wait(self, timeout: float | None = None) -> int:
            if timeout is not None:
                raise subprocess.TimeoutExpired(cmd="forward", timeout=timeout)
            return 0

    child = _Unwaitable(_fake_pid(33))

    forwards._stop_child(child)

    assert child.killed, "the escalation reached SIGKILL"


def test_a_group_that_outlives_every_signal_is_reported() -> None:
    with pytest.raises(ForwardError, match="refused to stop"):
        forwards._terminate_tree(
            _fake_pid(34),
            send=lambda _pid, _sig: None,
            alive=lambda _pid: True,
            poll_clock=lambda _seconds: None,
            poll_seconds=0.0,
        )


def test_a_signal_to_a_vanished_group_is_the_stopped_state() -> None:
    forwards._send_to_group_quietly(
        _fake_pid(35),
        send=lambda _pid, _sig: (_ for _ in ()).throw(ProcessLookupError()),
        sig=signal.SIGINT,
    )


def test_a_liveness_probe_that_cannot_answer_keeps_the_group_treated_alive() -> None:
    assert (
        forwards._alive_quiet(
            _fake_pid(36), alive=lambda _pid: (_ for _ in ()).throw(OSError("refused"))
        )
        is True
    )


def test_an_invalid_instance_name_is_refused_naming_it() -> None:
    with pytest.raises(ForwardError, match="invalid instance name"):
        forwards._validated("../escape")


def test_the_port_probe_answers_a_listening_loopback_port() -> None:
    import socket as socket_module

    with socket_module.socket(
        socket_module.AF_INET, socket_module.SOCK_STREAM
    ) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        assert forwards._default_port_probe(listener.getsockname()[1]) is True


def test_the_production_port_probe_runner_is_transports_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[object, float | None]] = []

    def runner(command: object, timeout_seconds: float | None) -> object:
        seen.append((command, timeout_seconds))
        return CommandResult(exit_code=0)

    import devcontainer_config.transport as transport_module

    monkeypatch.setattr(transport_module, "subprocess_command_runner", runner)

    assert forwards._context_port_runner(("docker", "version"), 1.0).exit_code == 0
    assert seen == [(("docker", "version"), 1.0)]


def test_an_open_flag_at_the_end_without_its_value_is_refused() -> None:
    with pytest.raises(ForwardError, match="each with a value"):
        forwards._parse_open_flags(["--name"])


def test_a_port_that_is_not_positive_is_refused_naming_the_value() -> None:
    with pytest.raises(ForwardError, match="positive integer"):
        forwards._positive_port("0")


def test_main_refresh_reopens_the_recorded_command_and_rewrites_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`refresh` through the command line: the stale daemon is reported gone,
    the recorded argv runs again through the same spawn, poll and port
    verification an open takes, and the record names the new daemon."""
    tmp_path = _git_root(tmp_path)
    _record(tmp_path, "x", pid=_NO_SUCH_PID, port=51368)
    monkeypatch.setattr(forwards, "_context_port_runner", _context_port_stub)
    spawner = _Spawner(pid=_fake_pid(555))
    monkeypatch.setattr(forwards, "_default_spawner", spawner)
    monkeypatch.setattr(forwards, "_default_port_probe", lambda _port: True)
    monkeypatch.chdir(tmp_path)

    exit_code = forwards.main(["refresh", "x"])

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "refreshed forward for 'x'" in out
    assert "was not running" in out
    fresh = forwards.read_record("x")
    assert fresh is not None and fresh.pid == _fake_pid(555)
    assert spawner.argv == _child_argv()


def test_a_port_with_nothing_listening_is_reported_closed() -> None:
    """The one answered "no": a bound-then-released loopback port refuses the
    connection, which is the answer "closed", distinct from the unknown one."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])

    assert forwards.port_listening(port) is False


def test_a_listening_port_is_reported_listening() -> None:
    """The one answered "yes": a loopback port with a live listener accepts
    the probe's connect, which is the answer "listening"."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = int(listener.getsockname()[1])

        assert forwards.port_listening(port) is True


def test_main_list_with_no_instances_configured_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tmp_path = _git_root(tmp_path)
    (tmp_path / "remote-instances").mkdir(exist_ok=True)
    monkeypatch.chdir(tmp_path)

    assert forwards.main(["list"]) == 0
    assert "No instances configured under remote-instances/" in capsys.readouterr().out


def test_main_list_renders_a_listening_forward_as_listening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The one row a live daemon earns: the record is there, the process
    answers and the port accepts, so the state column says `listening` and
    the exit is 0."""
    tmp_path = _git_root(tmp_path)
    (tmp_path / "remote-instances" / "x").mkdir(parents=True, exist_ok=True)
    (tmp_path / "remote-instances" / "x" / "terragrunt.hcl").write_text(
        'inputs = {\n  instance_name = "x"\n}\n', encoding="utf-8"
    )
    _record(tmp_path, "x", pid=_fake_pid(11), port=51368)
    record = forwards.read_record("x")
    assert record is not None
    monkeypatch.setattr(
        forwards,
        "status_forward",
        lambda _instance: forwards.ForwardStatus(
            instance="x", record=record, process_alive=True, port_listening=True
        ),
    )
    monkeypatch.chdir(tmp_path)

    assert forwards.main(["list"]) == 0
    row = capsys.readouterr().out
    assert "listening" in row
    assert "x" in row and "51368" in row
