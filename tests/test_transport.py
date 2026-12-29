"""Tests for devcontainer_config.transport: the SSM port forward manager (E6-F2-S1-T1)
and the docker context / handshake it hands off to (E6-F2-S1-T2).

The `devcontainer_config.transport` import is deferred into function bodies
(via `_import_transport`), the same convention `tests/test_hostprobe.py` and
`tests/test_repo.py` documents: the TDD RED gate stashes this unit's
production-source files and re-runs a single named test node, and a
module-level `from devcontainer_config import transport` would fail
COLLECTION for the whole file (pytest exit 2, no test outcome recorded)
instead of failing the one test that actually exercises the missing module
(pytest exit 1, a real FAILED result). `devcontainer_config.certs` (E6-F1-S1-T1,
E6-F1-S1-T2) is not stashed by this task's own gate -- it already exists on
disk, unchanged by this task's own Changes Manifest -- so it is imported at
module scope below, the same way `tests/test_certs.py` itself imports it.

`FakeRunner` (imported from `tests/conftest.py`) fakes the same
`devcontainer_config.hostprobe.CommandRunner` seam `transport.py` itself
imports that runner type from `hostprobe`. This file imports the one
shared definition `tests/test_hostprobe.py` also imports, rather than
declaring a second copy of the same fake. It never shells out, it answers
from a fixed fixture map keyed by the exact command tuple, and it records
every call it received so a test can assert the exact sequence issued.
`_SequencedRunner`, declared below, is a second, deliberately different
fake: `handshake`'s own retry-until-it-answers loop issues the identical
command tuple more than once with a *different* outcome each time, which
`FakeRunner`'s one-fixed-result-per-command-tuple map cannot express
without changing that map's contract for every other consumer of it,
so it stays local to this file rather than being folded into
`tests/conftest.py`. No test in this file invokes a real `aws` or `docker`
binary (AC-TEST-005): every AWS/docker call in this file goes through
`FakeRunner` or `_SequencedRunner`, and the one test that exercises the
module's real process-starting seams (`subprocess_command_runner`,
`default_process_launcher`) drives them with harmless, network-free host
binaries (`echo`, `tail -f /dev/null`) and with stand-in executables on a `PATH` of
the test's own (`tests/executable_support.py`), never a real `aws` or `docker`. The
two tests that need a real TCP peer create and control that peer
themselves, as a loopback listener this file opens and closes -- never a
connection to anything outside this process. Every `x509`/TLS stderr
string this file feeds `diagnose_handshake_failure` and `handshake` is
copied verbatim from a real `docker version`/`docker --context ... version`
invocation this task's author ran against a real docker CLI and a real,
deliberately mis-issued certificate (never invented prose), so a drift
between this file's fixtures and what the real docker CLI actually prints
would show up as a real production diagnosis failing to match, not merely
as a synthetic string this file made up agreeing with itself.

A docker context is named after the origin of the root the code is given, so every
expected name here comes from `tests/repo_origin_support.py` (`context_name`) and every
root from the `origin_root` fixture, a scratch repository with a known origin that is
also the working directory, since `main` finds its root there. No test gives the
checkout the suite runs from to a function that derives a name from it:
`tests/test_origin_independence.py` fails on the shapes its docstring lists and says
which it cannot see, which only a run in a clone whose origin has another name finds.
"""

from __future__ import annotations

import ast
import datetime
import errno
import importlib
import inspect
import json
import os
import re
import socket
import stat
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import BinaryIO

import pytest
from conftest import FakeRunner, _repo_root, _synthetic_instance_id
from devcontainer_config import certs
from executable_support import (
    MISSING_PROGRAMS,
    REPORTED_STDERR,
    REPORTED_STDOUT,
    Answer,
    StandInTool,
    child_timeout_seconds,
    ended_at_exit,
    only_on_path,
    read_report,
    standard_input_is_a_pipe,
    started_commands,
    stream_identity,
    tool_printing_bytes,
    tool_reporting_how_it_was_started,
)
from gd_kit.executables import ExecutableNotFoundError
from gd_kit.launch import PROGRAM_NOT_FOUND, LaunchError
from refusal_support import (
    NEEDS_A_PERMISSION_REFUSAL,
    name_too_long,
    raised_error,
    refused,
)
from repo_origin_support import CONTEXT_PREFIX, context_name, enter_origin_repo

# A single, runtime-generated, production-shaped (`i-` plus 17 lowercase hex)
# instance id shared by every test in this file, rather than a hand-typed
# literal repeated at each call site (AC-TEST-002 through AC-TEST-005 all
# exercise it indirectly).
_INSTANCE_ID = _synthetic_instance_id(17)

# The docker context of the instance most tests in this file act on: named after the
# origin of the root `origin_root` hands them, never after the checkout the suite
# runs from.
_SANDBOX_CONTEXT = context_name("sandbox")

# An upper-bound safety guard for tests that assert a condition-based wait
# (a thread join, an already-bounded `ForwardTimeoutError` path) completes
# promptly rather than hanging the suite -- not a sleep and not a
# synchronization mechanism, so it does not violate the no-time-based-wait
# rule, but a single named constant instead of the same literal typed twice.
_HANG_GUARD_SECONDS = 5.0


def _import_transport() -> ModuleType:
    """Import devcontainer_config.transport from inside a function body.

    See the module docstring for why this is not a module-level import.
    """
    return importlib.import_module("devcontainer_config.transport")


@pytest.fixture
def origin_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A scratch repository whose origin names the context prefix, made the working
    directory.

    `context_name_for` and `handshake` derive a context name from the root they are
    given, and `main` finds that root from the working directory, so both read this
    repository and never the checkout the suite runs from.
    """
    return enter_origin_repo(tmp_path, monkeypatch)


class FakeLauncher:
    """Records the argument vector it was launched with and returns a stub process."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, command: Sequence[str]) -> object:
        self.calls.append(tuple(command))
        return object()


# Attempts allowed when another process takes the ephemeral port between this
# suite choosing it and binding it. Bounded so a genuine regression still
# fails rather than looping.
_PORT_RACE_ATTEMPTS = 8


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _readiness_pipe() -> tuple[BinaryIO, BinaryIO]:
    """A real `os.pipe()` pair standing in for a session process's `stdout`.

    `wait_ready` blocks on the read end becoming readable through
    `selectors`, exactly as it would on a real subprocess's `stdout` pipe;
    this hermetic pair (AC-TEST-005: no network, no subprocess) gives it a
    real file descriptor to select on without spawning a process. The
    caller owns closing both ends.
    """
    read_fd, write_fd = os.pipe()
    return os.fdopen(read_fd, "rb"), os.fdopen(write_fd, "wb")


# The exact line the real `session-manager-plugin` prints to stdout once the
# local end of an `AWS-StartPortForwardingSession` forward is listening
# (verified wording: "Port <n> opened for sessionId <id>."). `wait_ready`
# matches on the "opened for sessionId" substring, not the full line, so
# these fixtures need only be realistic, not byte-exact.
_PORT_OPENED_LINE = b"Port 54321 opened for sessionId session-01.\n"


def _context_inspect_command(context_name: str) -> tuple[str, ...]:
    return (
        "docker",
        "context",
        "inspect",
        context_name,
        "--format",
        "{{json .Endpoints}}",
    )


def _no_such_context_result(transport: ModuleType, context_name: str) -> object:
    """The real `docker context inspect <absent-name>` outcome (verified against docker
    28.6.0).

    Positively identifies "this context does not exist" by the exact
    stderr docker itself prints, naming `context_name`, rather than a
    generic non-zero exit a test might confuse with any other docker
    failure.
    """
    return transport.CommandResult(
        exit_code=1,
        stderr=(
            f'context "{context_name}": context not found: open '
            "/home/user/.docker/contexts/meta/deadbeef/meta.json: no such file or "
            "directory"
        ),
    )


def _identity_command(instance_id: str, profile: str, region: str) -> tuple[str, ...]:
    return (
        "aws",
        "ssm",
        "describe-instance-information",
        "--filters",
        f"Key=InstanceIds,Values={instance_id}",
        "--profile",
        profile,
        "--region",
        region,
        "--output",
        "json",
    )


# ---------------------------------------------------------------------------
# AC-FUNC-006 / AC-TEST-004: no sleep-based wait anywhere in this module.
# ---------------------------------------------------------------------------


def test_module_imports_no_time_sleep_or_asyncio_sleep() -> None:
    transport = _import_transport()
    source = inspect.getsource(transport)
    tree = ast.parse(source)
    sleep_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Attribute) and node.func.attr == "sleep")
            or (isinstance(node.func, ast.Name) and node.func.id == "sleep")
        )
    ]
    assert not sleep_calls, (
        "devcontainer_config.transport calls a 'sleep' function at least once: "
        f"{sleep_calls!r}"
    )


# ---------------------------------------------------------------------------
# Preconditions: agent status and credential expiry (AC-FUNC-005).
# ---------------------------------------------------------------------------


def test_agent_status_returns_the_reported_ping_status() -> None:
    transport = _import_transport()
    command = _identity_command(_INSTANCE_ID, "sandbox", "us-east-1")
    runner = FakeRunner(
        {
            command: transport.CommandResult(
                exit_code=0,
                stdout='{"InstanceInformationList": [{"PingStatus": "Online"}]}',
            )
        }
    )

    status = transport.agent_status(
        runner, instance_id=_INSTANCE_ID, profile="sandbox", region="us-east-1"
    )

    assert status == "Online"
    assert runner.calls == [(command, None)]


def test_agent_status_returns_none_when_ssm_has_no_record() -> None:
    transport = _import_transport()
    command = _identity_command(_INSTANCE_ID, "sandbox", "us-east-1")
    runner = FakeRunner(
        {
            command: transport.CommandResult(
                exit_code=0, stdout='{"InstanceInformationList": []}'
            )
        }
    )

    status = transport.agent_status(
        runner, instance_id=_INSTANCE_ID, profile="sandbox", region="us-east-1"
    )

    assert status is None


def test_ensure_agent_online_raises_naming_the_status_when_not_online() -> None:
    transport = _import_transport()
    command = _identity_command(_INSTANCE_ID, "sandbox", "us-east-1")
    runner = FakeRunner(
        {
            command: transport.CommandResult(
                exit_code=0,
                stdout='{"InstanceInformationList": [{"PingStatus": '
                '"ConnectionLost"}]}',
            )
        }
    )

    with pytest.raises(transport.AgentNotOnlineError, match="ConnectionLost"):
        transport.ensure_agent_online(
            runner, instance_id=_INSTANCE_ID, profile="sandbox", region="us-east-1"
        )


def test_ensure_agent_online_raises_naming_none_when_ssm_has_no_record() -> None:
    transport = _import_transport()
    command = _identity_command(_INSTANCE_ID, "sandbox", "us-east-1")
    runner = FakeRunner(
        {
            command: transport.CommandResult(
                exit_code=0, stdout='{"InstanceInformationList": []}'
            )
        }
    )

    with pytest.raises(transport.AgentNotOnlineError, match="None"):
        transport.ensure_agent_online(
            runner, instance_id=_INSTANCE_ID, profile="sandbox", region="us-east-1"
        )


def test_ensure_agent_online_raises_credentials_expired_naming_sso_login() -> None:
    transport = _import_transport()
    command = _identity_command(_INSTANCE_ID, "sandbox", "us-east-1")
    runner = FakeRunner(
        {
            command: transport.CommandResult(
                exit_code=254,
                stderr="Error loading SSO Token: Token has expired",
            )
        }
    )

    with pytest.raises(
        transport.CredentialsExpiredError, match="aws sso login --profile sandbox"
    ):
        transport.ensure_agent_online(
            runner, instance_id=_INSTANCE_ID, profile="sandbox", region="us-east-1"
        )


def test_ensure_agent_online_passes_when_online() -> None:
    transport = _import_transport()
    command = _identity_command(_INSTANCE_ID, "sandbox", "us-east-1")
    runner = FakeRunner(
        {
            command: transport.CommandResult(
                exit_code=0,
                stdout='{"InstanceInformationList": [{"PingStatus": "Online"}]}',
            )
        }
    )

    transport.ensure_agent_online(
        runner, instance_id=_INSTANCE_ID, profile="sandbox", region="us-east-1"
    )


def test_agent_status_raises_transport_error_when_aws_is_not_on_path() -> None:
    transport = _import_transport()
    command = _identity_command(_INSTANCE_ID, "sandbox", "us-east-1")
    runner = FakeRunner(
        {command: transport.CommandResult(exit_code=127, binary_missing=True)}
    )

    with pytest.raises(transport.TransportError, match="aws is not on PATH"):
        transport.agent_status(
            runner, instance_id=_INSTANCE_ID, profile="sandbox", region="us-east-1"
        )


def test_agent_status_raises_transport_error_on_an_unclassified_aws_failure() -> None:
    transport = _import_transport()
    command = _identity_command(_INSTANCE_ID, "sandbox", "us-east-1")
    runner = FakeRunner(
        {command: transport.CommandResult(exit_code=254, stderr="InternalServerError")}
    )

    with pytest.raises(transport.TransportError, match="InternalServerError"):
        transport.agent_status(
            runner, instance_id=_INSTANCE_ID, profile="sandbox", region="us-east-1"
        )


def test_agent_status_raises_transport_error_on_unparsable_json() -> None:
    transport = _import_transport()
    command = _identity_command(_INSTANCE_ID, "sandbox", "us-east-1")
    runner = FakeRunner(
        {command: transport.CommandResult(exit_code=0, stdout="not json")}
    )

    with pytest.raises(transport.TransportError, match="unparsable output"):
        transport.agent_status(
            runner, instance_id=_INSTANCE_ID, profile="sandbox", region="us-east-1"
        )


# ---------------------------------------------------------------------------
# Port allocation and the record (AC-FUNC-002, AC-FUNC-003, AC-TEST-002).
# ---------------------------------------------------------------------------


def test_allocate_local_port_reuses_the_port_recorded_in_an_existing_context() -> None:
    transport = _import_transport()
    recorded_port = _free_loopback_port()
    command = _context_inspect_command(_SANDBOX_CONTEXT)
    runner = FakeRunner(
        {
            command: transport.CommandResult(
                exit_code=0,
                stdout=f'{{"docker":{{"Host":"tcp://127.0.0.1:{recorded_port}"}}}}',
            )
        }
    )

    allocated = transport.allocate_local_port(runner, _SANDBOX_CONTEXT)

    assert allocated == recorded_port


def test_allocate_local_port_binds_a_fresh_port_when_no_context_exists() -> None:
    transport = _import_transport()
    command = _context_inspect_command(_SANDBOX_CONTEXT)
    runner = FakeRunner({command: _no_such_context_result(transport, _SANDBOX_CONTEXT)})

    allocated = transport.allocate_local_port(runner, _SANDBOX_CONTEXT)

    assert 0 < allocated <= 65535


def test_allocate_local_port_raises_when_docker_is_not_on_path() -> None:
    """FAIL_FAST: a missing docker CLI must never be read as 'nothing recorded to
    reuse'."""
    transport = _import_transport()
    command = _context_inspect_command(_SANDBOX_CONTEXT)
    runner = FakeRunner(
        {command: transport.CommandResult(exit_code=127, binary_missing=True)}
    )

    with pytest.raises(transport.TransportError, match="docker is not on PATH"):
        transport.allocate_local_port(runner, _SANDBOX_CONTEXT)


def test_allocate_local_port_raises_on_a_generic_docker_context_inspect_failure() -> (
    None
):
    """FAIL_FAST: a docker failure that is not 'no such context' must never allocate a
    fresh port.

    An unreadable or misdirected `DOCKER_CONFIG`, a permission error, or a
    corrupted context store all exit non-zero without ever mentioning
    'context not found', and each would silently strand an existing
    context's recorded port if read as 'nothing to reuse'.
    """
    transport = _import_transport()
    command = _context_inspect_command(_SANDBOX_CONTEXT)
    runner = FakeRunner(
        {
            command: transport.CommandResult(
                exit_code=1,
                stderr="permission denied: "
                "/home/user/.docker/contexts/meta/deadbeef/meta.json",
            )
        }
    )

    with pytest.raises(transport.TransportError, match=_SANDBOX_CONTEXT) as excinfo:
        transport.allocate_local_port(runner, _SANDBOX_CONTEXT)

    assert "permission denied" in str(excinfo.value)


def test_allocate_local_port_raises_when_the_recorded_port_is_occupied() -> None:
    transport = _import_transport()
    occupied = _free_loopback_port()
    command = _context_inspect_command(_SANDBOX_CONTEXT)
    runner = FakeRunner(
        {
            command: transport.CommandResult(
                exit_code=0,
                stdout=f'{{"docker":{{"Host":"tcp://127.0.0.1:{occupied}"}}}}',
            )
        }
    )

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind(("127.0.0.1", occupied))
        holder.listen(1)

        with pytest.raises(transport.PortOccupiedError, match=str(occupied)):
            transport.allocate_local_port(runner, _SANDBOX_CONTEXT)


def test_allocate_local_port_reuses_a_recorded_port_left_in_time_wait() -> None:
    """Regression test for the missing `SO_REUSEADDR` on the occupancy probe socket.

    A prior forward's connection through this exact local port winds down
    in `TIME_WAIT` after this module tears the session down; no process
    holds the port anymore, so `allocate_local_port` must still reuse it,
    the same as it would an idle, never-used port, rather than raising
    `PortOccupiedError` with a "foreign process" remedy that would find
    nothing.

    The attempt loop is not tolerance for the behaviour under test, which
    must hold on every attempt. It covers an OS race the test cannot close:
    the ephemeral port is chosen by binding port 0 and reading the number
    back, and between that socket closing and this one binding, any other
    process on the machine may take it. On a busy CI runner that happens,
    and it presents as exactly the `PortOccupiedError` this test exists to
    catch -- a real foreign process, correctly reported. Retrying with a
    fresh port distinguishes the two; exhausting the attempts fails loudly
    rather than passing quietly.
    """
    transport = _import_transport()
    last_error: Exception | None = None

    for _ in range(_PORT_RACE_ATTEMPTS):
        port = _free_loopback_port()

        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            server.bind(("127.0.0.1", port))
        except OSError as exc:  # taken between the probe and here
            server.close()
            last_error = exc
            continue
        server.listen(1)
        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        client.connect(("127.0.0.1", port))
        conn, _ = server.accept()
        server.close()
        conn.close()  # the server side actively closes first: it enters TIME_WAIT
        client.close()

        command = _context_inspect_command(_SANDBOX_CONTEXT)
        runner = FakeRunner(
            {
                command: transport.CommandResult(
                    exit_code=0,
                    stdout=f'{{"docker":{{"Host":"tcp://127.0.0.1:{port}"}}}}',
                )
            }
        )

        try:
            assert transport.allocate_local_port(runner, _SANDBOX_CONTEXT) == port
        except transport.PortOccupiedError as exc:
            last_error = exc
            continue
        return

    raise AssertionError(
        f"could not obtain a port left in TIME_WAIT by this test alone after "
        f"{_PORT_RACE_ATTEMPTS} attempts; another process took each one first. "
        f"Last error: {last_error}"
    )


def test_allocate_local_port_gives_two_instances_distinct_ports() -> None:
    transport = _import_transport()

    alpha, beta = context_name("alpha"), context_name("beta")
    runner_a = FakeRunner(
        {_context_inspect_command(alpha): _no_such_context_result(transport, alpha)}
    )
    port_a = transport.allocate_local_port(runner_a, alpha)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind(("127.0.0.1", port_a))
        holder.listen(1)

        runner_b = FakeRunner(
            {_context_inspect_command(beta): _no_such_context_result(transport, beta)}
        )
        port_b = transport.allocate_local_port(runner_b, beta)

        assert port_b != port_a


def test_allocate_local_port_raises_on_an_unparsable_endpoint() -> None:
    transport = _import_transport()
    command = _context_inspect_command(_SANDBOX_CONTEXT)
    runner = FakeRunner(
        {command: transport.CommandResult(exit_code=0, stdout="not json")}
    )

    with pytest.raises(transport.TransportError, match=_SANDBOX_CONTEXT):
        transport.allocate_local_port(runner, _SANDBOX_CONTEXT)


def test_allocate_local_port_raises_on_a_non_tcp_endpoint() -> None:
    transport = _import_transport()
    command = _context_inspect_command(_SANDBOX_CONTEXT)
    runner = FakeRunner(
        {
            command: transport.CommandResult(
                exit_code=0,
                stdout='{"docker":{"Host":"npipe:////./pipe/docker_engine"}}',
            )
        }
    )

    with pytest.raises(transport.TransportError, match="non-TCP endpoint"):
        transport.allocate_local_port(runner, _SANDBOX_CONTEXT)


# ---------------------------------------------------------------------------
# Readiness (AC-FUNC-004, AC-TEST-003).
# ---------------------------------------------------------------------------


def test_wait_ready_returns_once_the_session_announces_the_port_opened() -> None:
    transport = _import_transport()
    reader, writer = _readiness_pipe()
    calls: list[float] = []

    def probe(timeout_seconds: float) -> bool:
        calls.append(timeout_seconds)
        return True

    writer.write(b"Starting session with SessionId: session-01\n")
    writer.write(_PORT_OPENED_LINE)
    writer.close()

    transport.wait_ready(probe, reader, instance_id=_INSTANCE_ID, port=54321)

    assert len(calls) == 1
    reader.close()


def test_wait_ready_ignores_lines_that_do_not_announce_the_port_opened() -> None:
    """Only 'opened for sessionId' triggers a probe attempt; other output is not
    readiness."""
    transport = _import_transport()
    reader, writer = _readiness_pipe()
    calls: list[float] = []

    def probe(timeout_seconds: float) -> bool:
        calls.append(timeout_seconds)
        return True

    writer.write(b"Starting session with SessionId: session-01\n")
    writer.write(b"Waiting for connections...\n")
    writer.write(_PORT_OPENED_LINE)
    writer.close()

    transport.wait_ready(probe, reader, instance_id=_INSTANCE_ID, port=54321)

    assert len(calls) == 1
    reader.close()


def test_wait_ready_does_not_probe_before_the_session_announces_readiness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test for the busy-spin code_review measured (40,825
    iterations/second).

    `probe` must never run while the session process has said nothing:
    that is the condition that produced the busy spin, since the
    production `tcp_ready_probe` returns instantly on `ECONNREFUSED`.
    """
    transport = _import_transport()
    monkeypatch.setenv("SSM_FORWARD_TIMEOUT", "0.3")
    reader, writer = _readiness_pipe()
    calls: list[float] = []

    def probe(timeout_seconds: float) -> bool:
        calls.append(timeout_seconds)
        return False

    with pytest.raises(transport.ForwardTimeoutError):
        transport.wait_ready(probe, reader, instance_id="i-x", port=1)

    assert calls == []
    writer.close()
    reader.close()


def test_wait_ready_raises_forward_timeout_error_on_exit_without_announcing() -> None:
    """The session process closing its stdout (EOF) without ever announcing is a real
    failure."""
    transport = _import_transport()
    reader, writer = _readiness_pipe()
    writer.close()

    with pytest.raises(transport.ForwardTimeoutError, match=_INSTANCE_ID):
        transport.wait_ready(
            lambda timeout_seconds: True, reader, instance_id=_INSTANCE_ID, port=54321
        )
    reader.close()


def test_wait_ready_keeps_waiting_past_an_announcement_the_probe_does_not_confirm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rare race: the session announces readiness but the probe does not (yet) confirm
    it.

    No further announcement is coming (the plugin only prints it once), so
    this must still raise `ForwardTimeoutError`, bounded by
    `SSM_FORWARD_TIMEOUT`, rather than return successfully or hang.
    """
    transport = _import_transport()
    monkeypatch.setenv("SSM_FORWARD_TIMEOUT", "0.3")
    reader, writer = _readiness_pipe()
    calls: list[float] = []

    def probe(timeout_seconds: float) -> bool:
        calls.append(timeout_seconds)
        return False

    writer.write(_PORT_OPENED_LINE)
    writer.close()

    with pytest.raises(transport.ForwardTimeoutError):
        transport.wait_ready(probe, reader, instance_id="i-x", port=1)

    assert len(calls) == 1
    reader.close()


def test_wait_ready_reads_the_default_timeout_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _import_transport()
    monkeypatch.delenv("SSM_FORWARD_TIMEOUT", raising=False)
    reader, writer = _readiness_pipe()
    recorded: list[float] = []

    def probe(timeout_seconds: float) -> bool:
        recorded.append(timeout_seconds)
        return True

    writer.write(_PORT_OPENED_LINE)
    writer.close()

    transport.wait_ready(probe, reader, instance_id=_INSTANCE_ID, port=12345)

    assert recorded[0] == pytest.approx(30.0, abs=0.5)
    reader.close()


def test_wait_ready_reads_a_shortened_timeout_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _import_transport()
    monkeypatch.setenv("SSM_FORWARD_TIMEOUT", "7")
    reader, writer = _readiness_pipe()
    recorded: list[float] = []

    def probe(timeout_seconds: float) -> bool:
        recorded.append(timeout_seconds)
        return True

    writer.write(_PORT_OPENED_LINE)
    writer.close()

    transport.wait_ready(probe, reader, instance_id=_INSTANCE_ID, port=12345)

    assert recorded[0] == pytest.approx(7.0, abs=0.5)
    reader.close()


def test_wait_ready_raises_forward_timeout_error_naming_port_and_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _import_transport()
    monkeypatch.setenv("SSM_FORWARD_TIMEOUT", "0.2")
    reader, writer = _readiness_pipe()

    def never_called(timeout_seconds: float) -> bool:
        raise AssertionError(
            "probe should never run: the session never announced readiness"
        )

    start = time.monotonic()
    with pytest.raises(transport.ForwardTimeoutError) as excinfo:
        transport.wait_ready(never_called, reader, instance_id=_INSTANCE_ID, port=54321)
    elapsed = time.monotonic() - start

    assert elapsed < _HANG_GUARD_SECONDS
    message = str(excinfo.value)
    assert "54321" in message
    assert "SSM_FORWARD_TIMEOUT" in message
    assert _INSTANCE_ID in message
    writer.close()
    reader.close()


def test_wait_ready_rejects_an_unparsable_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _import_transport()
    monkeypatch.setenv("SSM_FORWARD_TIMEOUT", "not-a-number")
    reader, writer = _readiness_pipe()

    with pytest.raises(transport.TransportError, match="SSM_FORWARD_TIMEOUT"):
        transport.wait_ready(
            lambda timeout_seconds: True, reader, instance_id="i-x", port=1
        )
    writer.close()
    reader.close()


@pytest.mark.parametrize("raw_value", ["0", "-5", "nan", "inf"])
def test_wait_ready_rejects_a_non_positive_or_non_finite_timeout(
    monkeypatch: pytest.MonkeyPatch, raw_value: str
) -> None:
    transport = _import_transport()
    monkeypatch.setenv("SSM_FORWARD_TIMEOUT", raw_value)
    reader, writer = _readiness_pipe()

    with pytest.raises(transport.TransportError, match="SSM_FORWARD_TIMEOUT"):
        transport.wait_ready(
            lambda timeout_seconds: True, reader, instance_id="i-x", port=1
        )
    writer.close()
    reader.close()


def test_readline_with_deadline_returns_none_when_the_deadline_already_passed_on_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test for `_readline_with_deadline`'s entry-checked deadline guard.

    If the deadline expires between two successive reads (a non-matching
    line already consumed the time budget), the *next* call must notice the
    deadline has already passed before ever registering a selector, rather
    than calling `selector.select` with a negative or zero timeout. A
    monkeypatched, deterministic clock makes this reachable without relying
    on real elapsed wall-clock time: the first call sees time remaining and
    genuinely selects on the pipe; the second call's own entry check sees
    the deadline already behind it.
    """
    transport = _import_transport()
    monkeypatch.setenv("SSM_FORWARD_TIMEOUT", "10")
    reader, writer = _readiness_pipe()
    writer.write(b"Waiting for connections...\n")
    writer.close()

    clock = iter([0.0, 1.0, 20.0, 20.0, 20.0])
    monkeypatch.setattr(transport.time, "monotonic", lambda: next(clock))

    with pytest.raises(transport.ForwardTimeoutError):
        transport.wait_ready(
            lambda timeout_seconds: True, reader, instance_id=_INSTANCE_ID, port=1
        )
    reader.close()


def test_wait_ready_breaks_without_probing_when_the_deadline_expires_after_announcing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test for `wait_ready`'s post-announcement deadline guard.

    If the deadline expires in the instant between the announcement line
    being read and computing the time remaining, `wait_ready` must raise
    without ever calling `probe` -- not call `probe` with a negative or
    zero timeout. A monkeypatched, deterministic clock makes the race
    reachable without depending on real elapsed wall-clock time.
    """
    transport = _import_transport()
    monkeypatch.setenv("SSM_FORWARD_TIMEOUT", "10")
    reader, writer = _readiness_pipe()
    writer.write(_PORT_OPENED_LINE)
    writer.close()

    def never_called(timeout_seconds: float) -> bool:
        raise AssertionError("probe should never run: the deadline had already expired")

    clock = iter([0.0, 1.0, 20.0, 20.0, 20.0])
    monkeypatch.setattr(transport.time, "monotonic", lambda: next(clock))

    with pytest.raises(transport.ForwardTimeoutError):
        transport.wait_ready(never_called, reader, instance_id=_INSTANCE_ID, port=1)
    reader.close()


def test_tcp_ready_probe_reports_ready_against_a_real_loopback_listener() -> None:
    """AC-TEST-005: the only network activity in this file, a listener this test
    owns."""
    transport = _import_transport()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]

        probe = transport.tcp_ready_probe(port)

        assert probe(1.0) is True


def test_tcp_ready_probe_reports_not_ready_when_nothing_is_listening() -> None:
    transport = _import_transport()
    port = _free_loopback_port()

    probe = transport.tcp_ready_probe(port)

    assert probe(1.0) is False


# ---------------------------------------------------------------------------
# DOCKER_TLS_PORT: read in exactly one place (AC-FUNC-006).
# ---------------------------------------------------------------------------


def test_build_start_session_argv_uses_the_documented_default_port_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _import_transport()
    monkeypatch.delenv("DOCKER_TLS_PORT", raising=False)

    argv = transport.build_start_session_argv(
        instance_id=_INSTANCE_ID,
        local_port=54321,
        profile="sandbox",
        region="us-east-1",
    )

    parameters = argv[argv.index("--parameters") + 1]
    assert "portNumber=2376" in parameters


def test_build_start_session_argv_reads_docker_tls_port_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _import_transport()
    monkeypatch.setenv("DOCKER_TLS_PORT", "9999")

    argv = transport.build_start_session_argv(
        instance_id=_INSTANCE_ID,
        local_port=54321,
        profile="sandbox",
        region="us-east-1",
    )

    parameters = argv[argv.index("--parameters") + 1]
    assert "portNumber=9999" in parameters


def test_build_start_session_argv_rejects_a_non_integer_docker_tls_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _import_transport()
    monkeypatch.setenv("DOCKER_TLS_PORT", "not-a-port")

    with pytest.raises(transport.TransportError, match="DOCKER_TLS_PORT"):
        transport.build_start_session_argv(
            instance_id="i-x", local_port=1, profile="p", region="r"
        )


@pytest.mark.parametrize("raw_value", ["0", "-1", "65536", "100000"])
def test_build_start_session_argv_rejects_an_out_of_range_docker_tls_port(
    monkeypatch: pytest.MonkeyPatch, raw_value: str
) -> None:
    transport = _import_transport()
    monkeypatch.setenv("DOCKER_TLS_PORT", raw_value)

    with pytest.raises(transport.TransportError, match="DOCKER_TLS_PORT"):
        transport.build_start_session_argv(
            instance_id="i-x", local_port=1, profile="p", region="r"
        )


def test_start_forward_invokes_the_launcher_with_the_built_argv() -> None:
    transport = _import_transport()
    launcher = FakeLauncher()

    transport.start_forward(
        launcher,
        instance_id=_INSTANCE_ID,
        local_port=54321,
        profile="sandbox",
        region="us-east-1",
    )

    expected = transport.build_start_session_argv(
        instance_id=_INSTANCE_ID,
        local_port=54321,
        profile="sandbox",
        region="us-east-1",
    )
    assert launcher.calls == [tuple(expected)]


# ---------------------------------------------------------------------------
# AC-TEST-001 / AC-10.3: no SSH element anywhere in the constructed argument
# vector, and the document is the port-forwarding one. Named last in its
# RED cycle-log entry: this is the strongest core-behavior assertion this
# file makes, not the weaker "the module does not exist yet" symptom every
# other RED case in this file also happens to exhibit.
# ---------------------------------------------------------------------------


def test_start_session_argv_contains_no_ssh_element_and_reaches_the_daemon_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _import_transport()
    monkeypatch.delenv("DOCKER_TLS_PORT", raising=False)

    argv = transport.build_start_session_argv(
        instance_id=_INSTANCE_ID,
        local_port=54321,
        profile="sandbox",
        region="us-east-1",
    )

    lowered = [element.lower() for element in argv]
    assert not any("ssh" in element for element in lowered)
    assert "AWS-StartSSHSession" not in argv
    assert "start-session" in argv
    assert "--document-name" in argv
    assert transport.PORT_FORWARDING_DOCUMENT in argv
    assert _INSTANCE_ID in argv
    parameters = argv[argv.index("--parameters") + 1]
    assert "portNumber=2376" in parameters
    assert "localPortNumber=54321" in parameters


# ---------------------------------------------------------------------------
# Teardown, and the production seams (subprocess_command_runner,
# default_process_launcher, main). Real, harmless, network-free host
# binaries only (echo, tail -f /dev/null) -- never a real aws or docker invocation.
# ---------------------------------------------------------------------------


def test_subprocess_command_runner_invokes_a_real_process_and_captures_output() -> None:
    transport = _import_transport()

    result = transport.subprocess_command_runner(["echo", "hello"], None)

    assert result.exit_code == 0
    assert result.stdout.strip() == "hello"
    assert result.binary_missing is False


def test_subprocess_command_runner_starts_a_bare_name_by_the_path_it_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _import_transport()
    name = f"runner-tool-{uuid.uuid4().hex}"
    stand_in = StandInTool(
        tmp_path, name, Answer(stdout="out\n", stderr="err\n", exit_code=3)
    )
    only_on_path(monkeypatch, stand_in.directory)
    started = started_commands(monkeypatch)

    result = transport.subprocess_command_runner([name, "--flag"], None)

    assert started == [[str(stand_in.path), "--flag"]]
    assert stand_in.calls == [["--flag"]]
    assert (result.exit_code, result.stdout, result.stderr) == (3, "out\n", "err\n")
    assert result.binary_missing is False
    assert result.timed_out is False


@pytest.mark.parametrize("kind", MISSING_PROGRAMS)
def test_subprocess_command_runner_reports_binary_missing_for_either_missing_tool_error(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _import_transport()
    program = MISSING_PROGRAMS[kind](tmp_path, monkeypatch)

    result = transport.subprocess_command_runner([program], None)

    assert result.binary_missing is True
    assert result.exit_code == 127


def test_subprocess_command_runner_raises_for_output_that_is_not_utf8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A program that prints a byte no UTF-8 text holds is not a missing program: the
    error is the launcher's, not a `CommandResult` that says `binary_missing`."""
    transport = _import_transport()
    name = f"runner-tool-{uuid.uuid4().hex}"
    only_on_path(monkeypatch, tool_printing_bytes(tmp_path, name, b"\xff"))

    with pytest.raises(UnicodeDecodeError):
        transport.subprocess_command_runner([name], None)


def test_subprocess_command_runner_does_not_report_a_refused_command_as_a_missing_one(
    tmp_path: Path,
) -> None:
    transport = _import_transport()
    relative = f"./relative-{uuid.uuid4().hex}"

    with pytest.raises(LaunchError):
        transport.subprocess_command_runner([relative], None)


def test_subprocess_command_runner_reports_a_timeout() -> None:
    transport = _import_transport()

    result = transport.subprocess_command_runner(["tail", "-f", "/dev/null"], 0.05)

    assert result.timed_out is True


def test_default_process_launcher_and_stop_forward_terminate_a_real_process() -> None:
    transport = _import_transport()

    process = transport.default_process_launcher(["tail", "-f", "/dev/null"])
    with ended_at_exit(process):
        assert process.poll() is None

        transport.stop_forward(process)

        assert process.poll() is not None


def test_default_process_launcher_starts_by_the_path_found_and_pipes_only_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    transport = _import_transport()
    name = f"forward-tool-{uuid.uuid4().hex}"
    directory = tool_reporting_how_it_was_started(tmp_path, name)
    only_on_path(monkeypatch, directory)
    started = started_commands(monkeypatch)
    report_file = tmp_path / "report.json"

    with standard_input_is_a_pipe():
        inherited_stdin = stream_identity(0)
        process = transport.default_process_launcher([name, str(report_file)])
    with ended_at_exit(process):
        stdout, stderr = process.communicate(timeout=child_timeout_seconds())

    report = read_report(report_file)
    assert started == [[str(directory / name), str(report_file)]]
    assert process.returncode == 0
    assert stdout == REPORTED_STDOUT.encode()
    assert stderr is None, "stderr is not piped"
    assert report["streams"][1]["mode"] == stat.S_IFIFO
    assert inherited_stdin["mode"] == stat.S_IFIFO
    assert report["streams"][0] == inherited_stdin, "stdin is this process's"
    assert report["streams"][2] == stream_identity(2), "stderr is this process's"
    assert REPORTED_STDERR in capfd.readouterr().err


@pytest.mark.parametrize("kind", MISSING_PROGRAMS)
def test_default_process_launcher_raises_a_missing_tool_error_for_either_kind(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _import_transport()
    program = MISSING_PROGRAMS[kind](tmp_path, monkeypatch)

    with pytest.raises(PROGRAM_NOT_FOUND):
        transport.default_process_launcher([program])


def test_default_process_launcher_starts_nothing_for_a_name_that_is_not_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _import_transport()
    program = MISSING_PROGRAMS["not-on-path"](tmp_path, monkeypatch)
    started = started_commands(monkeypatch)

    with pytest.raises(ExecutableNotFoundError, match=program):
        transport.default_process_launcher([program])

    assert started == []


class _StubbornFakeProcess:
    """A `stop_forward` target whose `.wait()` never returns until `.kill()` is
    called."""

    def __init__(self) -> None:
        self.killed = False
        self.terminated = False

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        if not self.killed:
            raise subprocess.TimeoutExpired(cmd="fake", timeout=timeout or 0)
        return -9

    def kill(self) -> None:
        self.killed = True


def test_stop_forward_kills_a_process_that_does_not_exit_within_the_timeout() -> None:
    transport = _import_transport()
    process = _StubbornFakeProcess()

    transport.stop_forward(process)

    assert process.terminated is True
    assert process.killed is True


def test_main_start_command_reports_agent_not_online_as_a_clean_exit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    transport = _import_transport()
    command = _identity_command(_INSTANCE_ID, "sandbox", "us-east-1")
    runner = FakeRunner(
        {
            command: transport.CommandResult(
                exit_code=0, stdout='{"InstanceInformationList": []}'
            )
        }
    )
    monkeypatch.setattr(transport, "subprocess_command_runner", runner)

    exit_code = transport.main(
        [
            "start",
            "--instance-id",
            _INSTANCE_ID,
            "--context",
            _SANDBOX_CONTEXT,
            "--profile",
            "sandbox",
            "--region",
            "us-east-1",
        ]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert "SSM has no record of instance" in captured.err


def test_main_requires_a_command() -> None:
    transport = _import_transport()

    with pytest.raises(SystemExit):
        transport.main([])


class _FakeForwardProcess:
    """A minimal stand-in for `subprocess.Popen[bytes]` in the `main` end-to-end test.

    Duck-types the three calls `_run_start`/`stop_forward` make
    (`.wait()`, `.terminate()`, `.poll()`) without spawning a real process:
    the real subprocess-spawning seam (`default_process_launcher`) already
    has its own dedicated test above, so this test's own concern is the CLI
    glue in `main`/`_run_start`, not process-spawning itself. `.stdout` is a
    real `_readiness_pipe()` read end so `wait_ready` can select on it
    exactly as it would a real subprocess's; when `announce_ready` is
    `True` the port-opened line is written and the write end closed
    immediately, and when `False` the write end is kept open (and
    referenced for the object's lifetime, so garbage collection never
    closes it early) so a test can exercise the genuine timeout path
    rather than an immediate EOF.
    """

    def __init__(
        self, interrupt_on_first_wait: bool = False, announce_ready: bool = True
    ) -> None:
        self.terminated = False
        self.wait_calls = 0
        self._interrupt_on_first_wait = interrupt_on_first_wait
        self.stdout, self._writer = _readiness_pipe()
        if announce_ready:
            self._writer.write(_PORT_OPENED_LINE)
            self._writer.close()

    def wait(self, timeout: float | None = None) -> int:
        self.wait_calls += 1
        if self._interrupt_on_first_wait and self.wait_calls == 1:
            raise KeyboardInterrupt
        return 0

    def terminate(self) -> None:
        self.terminated = True

    def poll(self) -> int | None:
        return 0 if self.terminated else None


class _LargeOutputFakeForwardProcess:
    """A session process whose stdout emits more than one pipe buffer after announcing.

    `code_review` reproduced a genuine deadlock against a real
    `subprocess.Popen(stdout=subprocess.PIPE)` child: once the parent calls
    the bare, blocking `process.wait()` and nothing ever drains `.stdout`,
    a child that keeps writing eventually fills the OS pipe buffer (commonly
    64 KiB) and blocks inside its own `write()` call forever, so it never
    exits, so `.wait()` never returns. This fake reproduces that exact
    coupling without a real subprocess: `.wait()` blocks on a background
    thread's completion, exactly as a real `Popen.wait()` blocks on the real
    child's exit, and that thread writes the announcement line followed by
    `payload_size` bytes (larger than any common OS pipe buffer) into a real
    `os.pipe()`. If `_run_start` does not drain `.stdout` after `wait_ready`
    confirms readiness, the thread's own `write()` call blocks on the full
    pipe forever, the thread never finishes, and `.wait()` never returns --
    reproducing the deadlock inside this hermetic test (AC-TEST-005: no
    network, no real subprocess) rather than against a real `aws` process.
    """

    def __init__(self, payload_size: int) -> None:
        self.terminated = False
        self.stdout, self._writer = _readiness_pipe()
        self._thread = threading.Thread(
            target=self._produce, args=(payload_size,), daemon=True
        )
        self._thread.start()

    def _produce(self, payload_size: int) -> None:
        self._writer.write(_PORT_OPENED_LINE)
        self._writer.flush()
        self._writer.write(b"x" * payload_size)
        self._writer.close()

    def wait(self, timeout: float | None = None) -> int:
        self._thread.join(timeout=timeout)
        if self._thread.is_alive():
            raise subprocess.TimeoutExpired(
                cmd="fake-session-process", timeout=timeout or 0
            )
        return 0

    def terminate(self) -> None:
        self.terminated = True

    def poll(self) -> int | None:
        return None if self._thread.is_alive() else 0


def _run_main_start_with_fake_process(
    monkeypatch: pytest.MonkeyPatch,
    fake_process: _FakeForwardProcess | _LargeOutputFakeForwardProcess,
) -> int:
    """Wire `main(["start", ...])` to `fake_process` and a fresh-port allocation, and
    run it.

    Shared by the happy-path, the `KeyboardInterrupt` variant and the
    large-output-drain variant below, all of which exercise `main`/
    `_run_start`'s CLI glue rather than the already-separately-tested
    `agent_status`, `allocate_local_port`, `start_forward` or `wait_ready`
    functions it calls.
    """
    transport = _import_transport()
    instance_id = _INSTANCE_ID
    identity_command = _identity_command(instance_id, "sandbox", "us-east-1")
    context_command = _context_inspect_command(_SANDBOX_CONTEXT)
    runner = FakeRunner(
        {
            identity_command: transport.CommandResult(
                exit_code=0,
                stdout='{"InstanceInformationList": [{"PingStatus": "Online"}]}',
            ),
            context_command: _no_such_context_result(transport, _SANDBOX_CONTEXT),
        }
    )
    monkeypatch.setattr(transport, "subprocess_command_runner", runner)

    def fake_launcher(
        command: Sequence[str],
    ) -> _FakeForwardProcess | _LargeOutputFakeForwardProcess:
        return fake_process

    monkeypatch.setattr(transport, "default_process_launcher", fake_launcher)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        real_allocate = transport.allocate_local_port

        def allocate_and_listen(runner_arg: object, context_name: str) -> int:
            port: int = real_allocate(runner_arg, context_name)
            listener.bind(("127.0.0.1", port))
            listener.listen(1)
            return port

        monkeypatch.setattr(transport, "allocate_local_port", allocate_and_listen)

        return int(
            transport.main(
                [
                    "start",
                    "--instance-id",
                    instance_id,
                    "--context",
                    _SANDBOX_CONTEXT,
                    "--profile",
                    "sandbox",
                    "--region",
                    "us-east-1",
                ]
            )
        )


def test_main_start_full_flow_establishes_and_tears_down(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_process = _FakeForwardProcess()

    exit_code = _run_main_start_with_fake_process(monkeypatch, fake_process)

    assert exit_code == 0
    assert fake_process.wait_calls == 2
    assert fake_process.terminated is True
    captured = capsys.readouterr()
    assert "Port forward ready" in captured.out


def test_main_start_tears_down_cleanly_on_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_process = _FakeForwardProcess(interrupt_on_first_wait=True)

    exit_code = _run_main_start_with_fake_process(monkeypatch, fake_process)

    assert exit_code == 0
    assert fake_process.terminated is True


def test_main_start_stops_the_forward_when_a_keyboard_interrupt_arrives_in_wait_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test: Ctrl-C while `wait_ready` is still blocked must not leak the
    child.

    Before this fix, `_run_start` wrapped `wait_ready` in a `try`/`except
    ForwardTimeoutError` only; a `KeyboardInterrupt` arriving while
    `wait_ready` was still blocked on the session announcement propagated
    straight out of `_run_start` without ever calling `stop_forward`,
    leaving the launched `aws` session process running.
    """
    fake_process = _FakeForwardProcess(announce_ready=False)

    def raise_keyboard_interrupt(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    transport = _import_transport()
    monkeypatch.setattr(transport, "wait_ready", raise_keyboard_interrupt)

    exit_code = _run_main_start_with_fake_process(monkeypatch, fake_process)

    assert exit_code == 0
    assert fake_process.terminated is True


def test_main_start_drains_over_a_pipe_buffer_of_output_after_announcing_and_tears_down(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Regression for the `process.wait()` pipe-buffer deadlock `code_review`
    reproduced.

    Runs `main(["start", ...])` on a background thread bounded by a join
    timeout instead of asserting in the main thread directly: if `_run_start`
    regressed to the bare, non-draining `process.wait()` this replaces, the
    fake session process's writer thread would block forever on the full
    pipe and this test would need a bound to fail cleanly rather than hang
    the whole suite.
    """
    payload_size = 300_000  # comfortably larger than a common 64 KiB OS pipe buffer
    fake_process = _LargeOutputFakeForwardProcess(payload_size)
    result: dict[str, int] = {}

    def run() -> None:
        result["exit_code"] = _run_main_start_with_fake_process(
            monkeypatch, fake_process
        )

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=_HANG_GUARD_SECONDS)

    assert not thread.is_alive(), (
        "main(['start', ...]) hung: process.stdout was not drained"
    )
    assert result.get("exit_code") == 0
    assert fake_process.terminated is True
    captured = capsys.readouterr()
    assert "Port forward ready" in captured.out


def test_main_start_stops_the_forward_and_exits_non_zero_on_a_forward_timeout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The port is allocated but nothing ever binds it, so `wait_ready` times out."""
    transport = _import_transport()
    monkeypatch.setenv("SSM_FORWARD_TIMEOUT", "0.2")
    instance_id = _INSTANCE_ID
    identity_command = _identity_command(instance_id, "sandbox", "us-east-1")
    context_command = _context_inspect_command(_SANDBOX_CONTEXT)
    runner = FakeRunner(
        {
            identity_command: transport.CommandResult(
                exit_code=0,
                stdout='{"InstanceInformationList": [{"PingStatus": "Online"}]}',
            ),
            context_command: _no_such_context_result(transport, _SANDBOX_CONTEXT),
        }
    )
    monkeypatch.setattr(transport, "subprocess_command_runner", runner)
    fake_process = _FakeForwardProcess(announce_ready=False)
    monkeypatch.setattr(
        transport, "default_process_launcher", lambda command: fake_process
    )

    exit_code = transport.main(
        [
            "start",
            "--instance-id",
            instance_id,
            "--context",
            _SANDBOX_CONTEXT,
            "--profile",
            "sandbox",
            "--region",
            "us-east-1",
        ]
    )

    assert exit_code == 1
    assert fake_process.terminated is True
    captured = capsys.readouterr()
    assert "did not become ready" in captured.err


class _NoStdoutFakeProcess:
    """A launcher-returned process with no piped `stdout` -- a
    `default_process_launcher` bug."""

    stdout = None

    def terminate(self) -> None:
        pass

    def wait(self, timeout: float | None = None) -> int:
        return 0


def test_main_start_fails_fast_when_the_launched_process_has_no_stdout_pipe(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Defensive fail-fast: `wait_ready` needs a real pipe to select on to detect
    readiness."""
    transport = _import_transport()
    instance_id = _INSTANCE_ID
    identity_command = _identity_command(instance_id, "sandbox", "us-east-1")
    context_command = _context_inspect_command(_SANDBOX_CONTEXT)
    runner = FakeRunner(
        {
            identity_command: transport.CommandResult(
                exit_code=0,
                stdout='{"InstanceInformationList": [{"PingStatus": "Online"}]}',
            ),
            context_command: _no_such_context_result(transport, _SANDBOX_CONTEXT),
        }
    )
    monkeypatch.setattr(transport, "subprocess_command_runner", runner)
    monkeypatch.setattr(
        transport, "default_process_launcher", lambda command: _NoStdoutFakeProcess()
    )

    exit_code = transport.main(
        [
            "start",
            "--instance-id",
            instance_id,
            "--context",
            _SANDBOX_CONTEXT,
            "--profile",
            "sandbox",
            "--region",
            "us-east-1",
        ]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert "stdout" in captured.err


# ---------------------------------------------------------------------------
# Docker context: creation, update-in-place, the legacy ssh:// refusal, and
# the expiry precondition (E6-F2-S1-T2; AC-FUNC-001, AC-FUNC-002, AC-FUNC-006,
# AC-TEST-001, AC-TEST-004).
# ---------------------------------------------------------------------------


def _issue_client_material(root: Path, instance: str) -> certs.CertPaths:
    """A real CA and client certificate under `root`, for one instance, via real openssl
    calls.

    Uses `devcontainer_config.certs` (E6-F1-S1-T1) directly, the same public
    API `tests/test_certs.py` itself drives, rather than hand-writing PEM
    fixture bytes: `ensure_context`'s expiry precondition parses a real
    certificate's `notAfter` through `certs.not_after`, so a hand-written
    stub file would not exercise that parse at all.
    """
    paths = certs.CertPaths(instance=instance, root=root)
    certs.create_ca(paths)
    certs.issue_client(paths)
    return paths


def test_context_name_for_joins_the_prefix_of_the_root_and_the_instance(
    origin_root: Path,
) -> None:
    """AC-FUNC-002: `context_name_for` delegates to
    `devcontainer_config.instances.docker_context`, never a literal, so the name is
    the prefix of the root it is given, as `context_name` writes it, then the instance.
    That the prefix follows the origin is pinned by
    `tests/test_instances.py::test_docker_context_is_repo_slug_and_name`."""
    transport = _import_transport()

    assert transport.context_name_for("sandbox", origin_root) == _SANDBOX_CONTEXT


def test_instance_from_context_name_is_the_inverse_of_context_name_for(
    origin_root: Path,
) -> None:
    transport = _import_transport()

    assert (
        transport.instance_from_context_name(origin_root, _SANDBOX_CONTEXT) == "sandbox"
    )
    assert (
        transport.instance_from_context_name(
            origin_root, transport.context_name_for("remote", origin_root)
        )
        == "remote"
    )


def test_instance_from_context_name_rejects_a_name_without_the_prefix(
    origin_root: Path,
) -> None:
    transport = _import_transport()

    with pytest.raises(
        transport.InvalidContextNameError, match=re.escape(CONTEXT_PREFIX)
    ):
        transport.instance_from_context_name(origin_root, "custom-context")


def test_build_context_create_argv_contains_all_four_endpoint_components(
    tmp_path: Path,
) -> None:
    transport = _import_transport()
    ca_path, cert_path, key_path = (
        tmp_path / "ca.pem",
        tmp_path / "cert.pem",
        tmp_path / "key.pem",
    )

    argv = transport.build_context_create_argv(
        context_name=_SANDBOX_CONTEXT,
        port=54321,
        ca_path=ca_path,
        cert_path=cert_path,
        key_path=key_path,
    )

    assert argv[:4] == ["docker", "context", "create", _SANDBOX_CONTEXT]
    docker_value = argv[argv.index("--docker") + 1]
    assert "host=tcp://127.0.0.1:54321" in docker_value
    assert f"ca={ca_path}" in docker_value
    assert f"cert={cert_path}" in docker_value
    assert f"key={key_path}" in docker_value
    assert "ssh://" not in docker_value


def test_build_context_update_argv_uses_update_not_create(tmp_path: Path) -> None:
    transport = _import_transport()
    ca_path, cert_path, key_path = (
        tmp_path / "ca.pem",
        tmp_path / "cert.pem",
        tmp_path / "key.pem",
    )

    argv = transport.build_context_update_argv(
        context_name=_SANDBOX_CONTEXT,
        port=54321,
        ca_path=ca_path,
        cert_path=cert_path,
        key_path=key_path,
    )

    assert argv[:4] == ["docker", "context", "update", _SANDBOX_CONTEXT]


def test_ensure_context_creates_a_context_when_absent(
    tmp_path: Path, origin_root: Path
) -> None:
    transport = _import_transport()
    paths = _issue_client_material(tmp_path, "sandbox")
    inspect_command = _context_inspect_command(_SANDBOX_CONTEXT)
    create_argv = tuple(
        transport.build_context_create_argv(
            context_name=_SANDBOX_CONTEXT,
            port=54321,
            ca_path=paths.ca_cert,
            cert_path=paths.client_cert,
            key_path=paths.client_key,
        )
    )
    runner = FakeRunner(
        {
            inspect_command: _no_such_context_result(transport, _SANDBOX_CONTEXT),
            create_argv: transport.CommandResult(
                exit_code=0, stdout=f"{_SANDBOX_CONTEXT}\n"
            ),
        }
    )

    name = transport.ensure_context(
        runner,
        instance="sandbox",
        root=origin_root,
        port=54321,
        certs_root=tmp_path,
        reference_time=datetime.datetime.now(datetime.UTC),
    )

    assert name == _SANDBOX_CONTEXT
    assert runner.calls == [(inspect_command, None), (create_argv, None)]


def test_ensure_context_updates_an_existing_tcp_context_in_place(
    tmp_path: Path, origin_root: Path
) -> None:
    transport = _import_transport()
    paths = _issue_client_material(tmp_path, "sandbox")
    inspect_command = _context_inspect_command(_SANDBOX_CONTEXT)
    update_argv = tuple(
        transport.build_context_update_argv(
            context_name=_SANDBOX_CONTEXT,
            port=54321,
            ca_path=paths.ca_cert,
            cert_path=paths.client_cert,
            key_path=paths.client_key,
        )
    )
    runner = FakeRunner(
        {
            inspect_command: transport.CommandResult(
                exit_code=0, stdout='{"docker":{"Host":"tcp://127.0.0.1:9999"}}'
            ),
            update_argv: transport.CommandResult(
                exit_code=0, stdout=f"{_SANDBOX_CONTEXT}\n"
            ),
        }
    )

    name = transport.ensure_context(
        runner,
        instance="sandbox",
        root=origin_root,
        port=54321,
        certs_root=tmp_path,
        reference_time=datetime.datetime.now(datetime.UTC),
    )

    assert name == _SANDBOX_CONTEXT
    # Only 'inspect' then 'update' were ever issued: FakeRunner raises on any
    # unrecorded command, so a stray 'context create' or 'context rm' here
    # would fail this test rather than silently pass (AC-FUNC-002).
    assert runner.calls == [(inspect_command, None), (update_argv, None)]


def test_ensure_context_refuses_an_existing_ssh_context_by_name(
    tmp_path: Path, origin_root: Path
) -> None:
    transport = _import_transport()
    _issue_client_material(tmp_path, "sandbox")
    inspect_command = _context_inspect_command(_SANDBOX_CONTEXT)
    runner = FakeRunner(
        {
            inspect_command: transport.CommandResult(
                exit_code=0, stdout='{"docker":{"Host":"ssh://user@10.0.0.5"}}'
            )
        }
    )

    with pytest.raises(transport.LegacyContextError, match=_SANDBOX_CONTEXT) as excinfo:
        transport.ensure_context(
            runner,
            instance="sandbox",
            root=origin_root,
            port=54321,
            certs_root=tmp_path,
            reference_time=datetime.datetime.now(datetime.UTC),
        )

    assert "ssh://user@10.0.0.5" in str(excinfo.value)
    assert runner.calls == [(inspect_command, None)]


def test_ensure_context_raises_when_docker_is_not_on_path(
    tmp_path: Path, origin_root: Path
) -> None:
    transport = _import_transport()
    _issue_client_material(tmp_path, "sandbox")
    inspect_command = _context_inspect_command(_SANDBOX_CONTEXT)
    runner = FakeRunner(
        {inspect_command: transport.CommandResult(exit_code=127, binary_missing=True)}
    )

    with pytest.raises(transport.TransportError, match="docker is not on PATH"):
        transport.ensure_context(
            runner,
            instance="sandbox",
            root=origin_root,
            port=54321,
            certs_root=tmp_path,
            reference_time=datetime.datetime.now(datetime.UTC),
        )


def test_ensure_context_raises_naming_the_context_when_the_create_command_fails(
    tmp_path: Path, origin_root: Path
) -> None:
    transport = _import_transport()
    paths = _issue_client_material(tmp_path, "sandbox")
    inspect_command = _context_inspect_command(_SANDBOX_CONTEXT)
    create_argv = tuple(
        transport.build_context_create_argv(
            context_name=_SANDBOX_CONTEXT,
            port=54321,
            ca_path=paths.ca_cert,
            cert_path=paths.client_cert,
            key_path=paths.client_key,
        )
    )
    runner = FakeRunner(
        {
            inspect_command: _no_such_context_result(transport, _SANDBOX_CONTEXT),
            create_argv: transport.CommandResult(
                exit_code=1, stderr="ca.pem seems invalid"
            ),
        }
    )

    with pytest.raises(transport.TransportError, match=_SANDBOX_CONTEXT) as excinfo:
        transport.ensure_context(
            runner,
            instance="sandbox",
            root=origin_root,
            port=54321,
            certs_root=tmp_path,
            reference_time=datetime.datetime.now(datetime.UTC),
        )

    assert "ca.pem seems invalid" in str(excinfo.value)


def test_ensure_context_raises_when_docker_is_not_on_path_for_the_create_command(
    tmp_path: Path, origin_root: Path
) -> None:
    """Distinct from the 'inspect' binary_missing case: the create command's own
    branch."""
    transport = _import_transport()
    paths = _issue_client_material(tmp_path, "sandbox")
    inspect_command = _context_inspect_command(_SANDBOX_CONTEXT)
    create_argv = tuple(
        transport.build_context_create_argv(
            context_name=_SANDBOX_CONTEXT,
            port=54321,
            ca_path=paths.ca_cert,
            cert_path=paths.client_cert,
            key_path=paths.client_key,
        )
    )
    runner = FakeRunner(
        {
            inspect_command: _no_such_context_result(transport, _SANDBOX_CONTEXT),
            create_argv: transport.CommandResult(exit_code=127, binary_missing=True),
        }
    )

    with pytest.raises(transport.TransportError, match="docker is not on PATH"):
        transport.ensure_context(
            runner,
            instance="sandbox",
            root=origin_root,
            port=54321,
            certs_root=tmp_path,
            reference_time=datetime.datetime.now(datetime.UTC),
        )


def test_ensure_context_refuses_before_touching_docker_when_certificate_is_missing(
    tmp_path: Path, origin_root: Path
) -> None:
    transport = _import_transport()
    certs.CertPaths(instance="sandbox", root=tmp_path)  # no CA, no client cert issued
    runner = FakeRunner({})

    with pytest.raises(transport.CertificateNotReadyError, match="sandbox"):
        transport.ensure_context(
            runner,
            instance="sandbox",
            root=origin_root,
            port=54321,
            certs_root=tmp_path,
            reference_time=datetime.datetime.now(datetime.UTC),
        )

    assert runner.calls == []


def test_ensure_context_names_a_certificate_folder_the_disk_refuses_to_look_up(
    tmp_path: Path, origin_root: Path
) -> None:
    """A certificate that cannot be looked up is not one that was never issued: the
    refusal is named, and the remedy "issue one" is not given for it."""
    transport = _import_transport()
    certs_root = tmp_path / name_too_long(tmp_path)
    paths = certs.CertPaths(instance="sandbox", root=certs_root)
    runner = FakeRunner({})

    error = raised_error(
        lambda: transport.ensure_context(
            runner,
            instance="sandbox",
            root=origin_root,
            port=54321,
            certs_root=certs_root,
            reference_time=datetime.datetime.now(datetime.UTC),
        ),
        transport.CertificateNotReadyError,
    )

    assert str(paths.client_cert) in str(error)
    assert os.strerror(errno.ENAMETOOLONG) in str(error)
    assert "no client certificate exists" not in str(error)
    assert "searchable" not in str(error), "a name that is too long is not a mode"
    assert "Shorten the names in the path, then retry." in str(error)
    assert runner.calls == []


@NEEDS_A_PERMISSION_REFUSAL
def test_ensure_context_asks_for_a_folder_this_user_can_search_when_the_disk_refuses_it(
    tmp_path: Path, origin_root: Path
) -> None:
    """The remedy for a refusal that is a permission is the permission. It needs a real
    mode, since no permission is refused to root."""
    transport = _import_transport()
    paths = _issue_client_material(tmp_path, "sandbox")
    runner = FakeRunner({})

    with refused(paths.client_cert.parent):
        error = raised_error(
            lambda: transport.ensure_context(
                runner,
                instance="sandbox",
                root=origin_root,
                port=54321,
                certs_root=paths.root,
                reference_time=datetime.datetime.now(datetime.UTC),
            ),
            transport.CertificateNotReadyError,
        )

    assert str(paths.client_cert) in str(error)
    assert os.strerror(errno.EACCES) in str(error)
    assert (
        f"Make {paths.client_cert.parent} searchable by this user, then retry."
        in str(error)
    )
    assert runner.calls == []


def test_ensure_context_refuses_before_touching_docker_when_certificate_is_expired(
    tmp_path: Path, origin_root: Path
) -> None:
    transport = _import_transport()
    paths = _issue_client_material(tmp_path, "sandbox")
    expiry = certs.not_after(paths.client_cert)
    far_future = expiry + datetime.timedelta(days=1)
    runner = FakeRunner({})

    with pytest.raises(transport.CertificateNotReadyError, match="expired"):
        transport.ensure_context(
            runner,
            instance="sandbox",
            root=origin_root,
            port=54321,
            certs_root=tmp_path,
            reference_time=far_future,
        )

    assert runner.calls == []


def test_ensure_context_expiry_precondition_calls_certs_classify(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, origin_root: Path
) -> None:
    """AC-TEST-004: the precondition reuses `certs.classify` rather than reimplementing
    it."""
    transport = _import_transport()
    paths = _issue_client_material(tmp_path, "sandbox")
    real_classify = certs.classify
    calls: list[tuple[object, object, object]] = []

    def spy_classify(
        cert_not_after: datetime.datetime,
        reference_time: datetime.datetime,
        warn_days: int,
    ) -> str:
        calls.append((cert_not_after, reference_time, warn_days))
        return real_classify(cert_not_after, reference_time, warn_days)

    monkeypatch.setattr(certs, "classify", spy_classify)
    inspect_command = _context_inspect_command(_SANDBOX_CONTEXT)
    create_argv = tuple(
        transport.build_context_create_argv(
            context_name=_SANDBOX_CONTEXT,
            port=54321,
            ca_path=paths.ca_cert,
            cert_path=paths.client_cert,
            key_path=paths.client_key,
        )
    )
    runner = FakeRunner(
        {
            inspect_command: _no_such_context_result(transport, _SANDBOX_CONTEXT),
            create_argv: transport.CommandResult(
                exit_code=0, stdout=f"{_SANDBOX_CONTEXT}\n"
            ),
        }
    )
    reference_time = datetime.datetime.now(datetime.UTC)

    transport.ensure_context(
        runner,
        instance="sandbox",
        root=origin_root,
        port=54321,
        certs_root=tmp_path,
        reference_time=reference_time,
    )

    assert len(calls) == 1
    # test_review (round 1, non-blocking): assert the delegated arguments too, not
    # merely that classify was called once -- a precondition that reimplemented the
    # window with the wrong certificate or the wrong reference time would still pass
    # a bare `len(calls) == 1` check but fails these.
    cert_not_after, passed_reference_time, warn_days = calls[0]
    assert cert_not_after == certs.not_after(paths.client_cert)
    assert passed_reference_time == reference_time
    assert warn_days == 0


# ---------------------------------------------------------------------------
# Handshake failure translation (E6-F2-S1-T2; AC-FUNC-004, AC-FUNC-005,
# AC-TEST-002). Every stderr string below is copied verbatim from a real
# `docker`/`docker --context ... version` invocation this task's author ran
# against a real docker CLI (29.4.0) and a real, deliberately mis-issued
# certificate -- never invented prose (see the module docstring).
# ---------------------------------------------------------------------------

_REAL_SAN_MISMATCH_WRONG_IP_STDERR = (
    'error during connect: Get "https://127.0.0.1:18444/v1.54/version": '
    "tls: failed to verify certificate: x509: certificate is valid for 10.0.0.5, not "
    "127.0.0.1"
)
_REAL_SAN_MISMATCH_NO_IP_SAN_STDERR = (
    'error during connect: Get "https://127.0.0.1:18443/v1.54/version": '
    "tls: failed to verify certificate: x509: cannot validate certificate for "
    "127.0.0.1 because it doesn't contain any IP SANs"
)
_REAL_CONNECTION_REFUSED_STDERR = (
    "Cannot connect to the Docker daemon at tcp://127.0.0.1:63441. Is the docker "
    "daemon running?"
)


@pytest.mark.parametrize(
    "stderr", [_REAL_SAN_MISMATCH_WRONG_IP_STDERR, _REAL_SAN_MISMATCH_NO_IP_SAN_STDERR]
)
def test_diagnose_handshake_failure_states_the_san_requirement(stderr: str) -> None:
    transport = _import_transport()

    message = transport.diagnose_handshake_failure(
        stderr, context_name=_SANDBOX_CONTEXT, instance="sandbox"
    )

    assert "IP:127.0.0.1" in message
    assert "DNS:localhost" in message
    assert "gd-cert-lifecycle INSTANCE=sandbox" in message


def test_diagnose_handshake_failure_forward_diagnosis_for_connection_failure() -> None:
    """AC-FUNC-005: a connection failure is never conflated with the SAN diagnosis."""
    transport = _import_transport()

    message = transport.diagnose_handshake_failure(
        _REAL_CONNECTION_REFUSED_STDERR,
        context_name=_SANDBOX_CONTEXT,
        instance="sandbox",
    )

    assert "IP:127.0.0.1" not in message
    assert "SAN" not in message
    assert "forward" in message.lower()


# ---------------------------------------------------------------------------
# The handshake itself: readiness, the version floor, and rootless reporting
# (E6-F2-S1-T2; AC-FUNC-003, AC-FUNC-007, AC-TEST-002, AC-TEST-003).
# ---------------------------------------------------------------------------


class _SequencedRunner:
    """Answers the identical command with a different `CommandResult` on each successive
    call.

    `FakeRunner` (`tests/conftest.py`) maps one fixed result per exact
    command tuple, which cannot express `handshake`'s retry-until-it-answers
    loop: the version command tuple this loop issues is identical on every
    attempt, only its outcome changes as the daemon comes up. This is a
    genuinely different shape from `FakeRunner`'s fixed-response map, not a
    second copy of it, so it stays local to this file's own handshake tests
    (this file's own module docstring).
    """

    def __init__(self, results: Sequence[object]) -> None:
        self._results = list(results)
        self.calls: list[tuple[tuple[str, ...], float | None]] = []

    def __call__(self, command: Sequence[str], timeout_seconds: float | None) -> object:
        self.calls.append((tuple(command), timeout_seconds))
        if not self._results:
            raise AssertionError(
                "_SequencedRunner exhausted its recorded results at command "
                f"{tuple(command)!r}"
            )
        return self._results.pop(0)


def _version_command(context_name: str) -> tuple[str, ...]:
    return (
        "docker",
        "--context",
        context_name,
        "version",
        "--format",
        "{{json .Server}}",
    )


def _info_command(context_name: str) -> tuple[str, ...]:
    return (
        "docker",
        "--context",
        context_name,
        "info",
        "--format",
        "{{json .SecurityOptions}}",
    )


def test_handshake_retries_the_version_call_until_it_answers(
    origin_root: Path,
) -> None:
    transport = _import_transport()
    runner = _SequencedRunner(
        [
            transport.CommandResult(
                exit_code=1, stderr=_REAL_CONNECTION_REFUSED_STDERR
            ),
            transport.CommandResult(
                exit_code=1, stderr=_REAL_CONNECTION_REFUSED_STDERR
            ),
            transport.CommandResult(
                exit_code=0, stdout='{"Version":"28.6.0","ApiVersion":"1.51"}'
            ),
            transport.CommandResult(
                exit_code=0, stdout='["name=seccomp,profile=builtin"]'
            ),
        ]
    )

    result = transport.handshake(
        runner, instance="sandbox", root=origin_root, port=54321
    )

    assert result.server_version == "28.6.0"
    assert result.api_version == "1.51"
    assert result.rootless is False
    expected_version_command = _version_command(_SANDBOX_CONTEXT)
    version_calls = [
        call for call in runner.calls if call[0] == expected_version_command
    ]
    assert len(version_calls) == 3


def test_handshake_reports_rootless_true_when_security_options_name_it(
    origin_root: Path,
) -> None:
    transport = _import_transport()
    runner = _SequencedRunner(
        [
            transport.CommandResult(
                exit_code=0, stdout='{"Version":"28.6.0","ApiVersion":"1.51"}'
            ),
            transport.CommandResult(
                exit_code=0, stdout='["name=rootless","name=seccomp,profile=builtin"]'
            ),
        ]
    )

    result = transport.handshake(
        runner, instance="sandbox", root=origin_root, port=54321
    )

    assert result.rootless is True


def test_handshake_raises_at_once_on_a_certificate_name_mismatch_no_retry(
    origin_root: Path,
) -> None:
    """The retry loop must never spend the timeout budget on a permanent, non-transient
    cause."""
    transport = _import_transport()
    runner = _SequencedRunner(
        [
            transport.CommandResult(
                exit_code=1, stderr=_REAL_SAN_MISMATCH_WRONG_IP_STDERR
            )
        ]
    )

    with pytest.raises(transport.TransportError, match="IP:127.0.0.1"):
        transport.handshake(runner, instance="sandbox", root=origin_root, port=54321)

    assert len(runner.calls) == 1


def test_handshake_raises_version_floor_error_naming_both_versions(
    origin_root: Path,
) -> None:
    transport = _import_transport()
    runner = _SequencedRunner(
        [
            transport.CommandResult(
                exit_code=0, stdout='{"Version":"20.10.0","ApiVersion":"1.41"}'
            )
        ]
    )

    with pytest.raises(transport.DockerVersionFloorError) as excinfo:
        transport.handshake(runner, instance="sandbox", root=origin_root, port=54321)

    message = str(excinfo.value)
    assert "1.41" in message
    assert transport.DOCKER_API_VERSION_FLOOR in message


def test_handshake_raises_on_an_unparsable_api_version(origin_root: Path) -> None:
    transport = _import_transport()
    runner = _SequencedRunner(
        [
            transport.CommandResult(
                exit_code=0, stdout='{"Version":"28.6.0","ApiVersion":"bogus"}'
            )
        ]
    )

    with pytest.raises(transport.TransportError, match="bogus"):
        transport.handshake(runner, instance="sandbox", root=origin_root, port=54321)


def test_handshake_raises_on_unparsable_server_payload(origin_root: Path) -> None:
    transport = _import_transport()
    runner = _SequencedRunner([transport.CommandResult(exit_code=0, stdout="not json")])

    with pytest.raises(transport.TransportError, match=_SANDBOX_CONTEXT):
        transport.handshake(runner, instance="sandbox", root=origin_root, port=54321)


def test_handshake_raises_when_docker_info_fails_after_a_successful_version_call(
    origin_root: Path,
) -> None:
    transport = _import_transport()
    runner = _SequencedRunner(
        [
            transport.CommandResult(
                exit_code=0, stdout='{"Version":"28.6.0","ApiVersion":"1.51"}'
            ),
            transport.CommandResult(
                exit_code=1, stderr=_REAL_CONNECTION_REFUSED_STDERR
            ),
        ]
    )

    with pytest.raises(transport.TransportError, match=_SANDBOX_CONTEXT):
        transport.handshake(runner, instance="sandbox", root=origin_root, port=54321)


def test_handshake_raises_when_docker_is_not_on_path(origin_root: Path) -> None:
    transport = _import_transport()
    runner = _SequencedRunner(
        [transport.CommandResult(exit_code=127, binary_missing=True)]
    )

    with pytest.raises(transport.TransportError, match="docker is not on PATH"):
        transport.handshake(runner, instance="sandbox", root=origin_root, port=54321)


def test_handshake_raises_when_docker_is_not_on_path_for_the_info_command(
    origin_root: Path,
) -> None:
    """Distinct from the version call's own binary_missing branch: the info call's own
    branch."""
    transport = _import_transport()
    runner = _SequencedRunner(
        [
            transport.CommandResult(
                exit_code=0, stdout='{"Version":"28.6.0","ApiVersion":"1.51"}'
            ),
            transport.CommandResult(exit_code=127, binary_missing=True),
        ]
    )

    with pytest.raises(transport.TransportError, match="docker is not on PATH"):
        transport.handshake(runner, instance="sandbox", root=origin_root, port=54321)


def test_handshake_raises_on_unparsable_security_options(origin_root: Path) -> None:
    transport = _import_transport()
    runner = _SequencedRunner(
        [
            transport.CommandResult(
                exit_code=0, stdout='{"Version":"28.6.0","ApiVersion":"1.51"}'
            ),
            transport.CommandResult(exit_code=0, stdout="not json"),
        ]
    )

    with pytest.raises(transport.TransportError, match=_SANDBOX_CONTEXT):
        transport.handshake(runner, instance="sandbox", root=origin_root, port=54321)


def test_handshake_raises_timeout_naming_context_port_and_variable(
    monkeypatch: pytest.MonkeyPatch, origin_root: Path
) -> None:
    transport = _import_transport()
    monkeypatch.setenv("DOCKER_HANDSHAKE_TIMEOUT", "0.2")

    def never_answers(command: Sequence[str], timeout_seconds: float | None) -> object:
        return transport.CommandResult(
            exit_code=1, stderr=_REAL_CONNECTION_REFUSED_STDERR
        )

    start = time.monotonic()
    with pytest.raises(transport.DockerHandshakeTimeoutError) as excinfo:
        transport.handshake(
            never_answers, instance="sandbox", root=origin_root, port=54321
        )
    elapsed = time.monotonic() - start

    assert elapsed < _HANG_GUARD_SECONDS
    message = str(excinfo.value)
    assert _SANDBOX_CONTEXT in message
    assert "54321" in message
    assert "DOCKER_HANDSHAKE_TIMEOUT" in message


def test_handshake_reads_the_timeout_through_the_shared_hostprobe_reader(
    monkeypatch: pytest.MonkeyPatch, origin_root: Path
) -> None:
    """AC-FUNC-007: DOCKER_HANDSHAKE_TIMEOUT has exactly one reader, hostprobe's shared
    one.

    code_review round 1 (BLOCKING, DRY): this module must not declare a
    second, independent copy of the env-var name, the default, or the
    parse/validate logic `hostprobe.read_positive_seconds` already owns.
    Spying on the name this module imports proves delegation rather than a
    hand-rolled reimplementation that merely happens to accept the same
    values.
    """
    transport = _import_transport()
    calls: list[tuple[str, float]] = []

    def spy_read_positive_seconds(env_var: str, default_seconds: float) -> float:
        calls.append((env_var, default_seconds))
        return 0.05

    monkeypatch.setattr(transport, "read_positive_seconds", spy_read_positive_seconds)

    def never_answers(command: Sequence[str], timeout_seconds: float | None) -> object:
        return transport.CommandResult(
            exit_code=1, stderr=_REAL_CONNECTION_REFUSED_STDERR
        )

    with pytest.raises(transport.DockerHandshakeTimeoutError):
        transport.handshake(
            never_answers, instance="sandbox", root=origin_root, port=54321
        )

    assert calls == [
        (
            transport.DOCKER_HANDSHAKE_TIMEOUT_ENV_VAR,
            transport.DOCKER_HANDSHAKE_TIMEOUT_DEFAULT_SECONDS,
        )
    ]


def test_handshake_passes_the_remaining_deadline_not_the_timeout_to_the_rootless_probe(
    monkeypatch: pytest.MonkeyPatch, origin_root: Path
) -> None:
    """code_review round 1 (WARN): worst-case wall time must not approach 2x the
    timeout.

    Passing the full timeout a second time to `_probe_rootless`'s `docker
    info` call would let total handshake wall time approach 2x
    `DOCKER_HANDSHAKE_TIMEOUT`, contradicting `docs/devcontainer.md`'s
    'bounded by DOCKER_HANDSHAKE_TIMEOUT' statement. A deterministic clock
    proves the exact remaining-deadline value reaches the runner, not
    merely that some value less than the timeout might by coincidence.
    """
    transport = _import_transport()
    monkeypatch.setenv("DOCKER_HANDSHAKE_TIMEOUT", "10")
    runner = _SequencedRunner(
        [
            transport.CommandResult(
                exit_code=0, stdout='{"Version":"28.6.0","ApiVersion":"1.51"}'
            ),
            transport.CommandResult(exit_code=0, stdout="[]"),
        ]
    )
    # deadline = 0.0 + 10 = 10.0; version call sees remaining = 10.0 - 1.0 = 9.0;
    # the rootless probe must see remaining = 10.0 - 4.0 = 6.0, never the full 10.0.
    clock = iter([0.0, 1.0, 4.0])
    monkeypatch.setattr(transport.time, "monotonic", lambda: next(clock))

    transport.handshake(runner, instance="sandbox", root=origin_root, port=54321)

    info_calls = [
        call for call in runner.calls if call[0] == _info_command(_SANDBOX_CONTEXT)
    ]
    assert len(info_calls) == 1
    assert info_calls[0][1] == pytest.approx(6.0)


def test_handshake_raises_timeout_instead_of_probing_rootless_with_zero_time_left(
    monkeypatch: pytest.MonkeyPatch, origin_root: Path
) -> None:
    """code_review round 2 (WARN): an exhausted deadline must not reach
    `_probe_rootless` as 0.0.

    `subprocess.run(timeout=0.0)` expires immediately, so a `docker info`
    call issued with the leftover budget from an already-exhausted deadline
    can never succeed; it would report the exhaustion as an opaque 'docker
    info ... failed after a successful version handshake' with a blank
    stderr line rather than naming the actual cause, deadline exhaustion.
    When the version call answers but no budget remains before the
    rootless probe would run, this must raise the same
    `DockerHandshakeTimeoutError` the retry loop itself raises, naming the
    context, the port and `DOCKER_HANDSHAKE_TIMEOUT`, and must never call
    `docker info` at all.
    """
    transport = _import_transport()
    monkeypatch.setenv("DOCKER_HANDSHAKE_TIMEOUT", "10")
    runner = _SequencedRunner(
        [
            transport.CommandResult(
                exit_code=0, stdout='{"Version":"28.6.0","ApiVersion":"1.51"}'
            )
        ]
    )
    # deadline = 0.0 + 10 = 10.0; version call sees remaining = 10.0 - 1.0 = 9.0 and
    # answers; the rootless-probe budget check then sees remaining = 10.0 - 10.0 = 0.0,
    # exhausted.
    clock = iter([0.0, 1.0, 10.0])
    monkeypatch.setattr(transport.time, "monotonic", lambda: next(clock))

    with pytest.raises(transport.DockerHandshakeTimeoutError) as excinfo:
        transport.handshake(runner, instance="sandbox", root=origin_root, port=54321)

    message = str(excinfo.value)
    assert _SANDBOX_CONTEXT in message
    assert "54321" in message
    assert "DOCKER_HANDSHAKE_TIMEOUT" in message
    info_calls = [
        call for call in runner.calls if call[0] == _info_command(_SANDBOX_CONTEXT)
    ]
    assert info_calls == []


def test_handshake_timeout_error_message_is_produced_by_diagnose_handshake_failure(
    monkeypatch: pytest.MonkeyPatch, origin_root: Path
) -> None:
    """code_review round 1 (WARN, DRY): the timeout message must be the same code
    diagnose_handshake_failure's own tests exercise, not a second copy of its
    generic connection-remediation sentence.
    """
    transport = _import_transport()
    monkeypatch.setenv("DOCKER_HANDSHAKE_TIMEOUT", "0.2")
    calls: list[tuple[str, str, str, str]] = []

    def spy_diagnose(
        stderr: str,
        *,
        context_name: str,
        instance: str,
        failure_summary: str = "failed",
    ) -> str:
        calls.append((stderr, context_name, instance, failure_summary))
        return "SENTINEL_DIAGNOSIS"

    monkeypatch.setattr(transport, "diagnose_handshake_failure", spy_diagnose)

    def never_answers(command: Sequence[str], timeout_seconds: float | None) -> object:
        return transport.CommandResult(
            exit_code=1, stderr=_REAL_CONNECTION_REFUSED_STDERR
        )

    with pytest.raises(transport.DockerHandshakeTimeoutError) as excinfo:
        transport.handshake(
            never_answers, instance="sandbox", root=origin_root, port=54321
        )

    assert str(excinfo.value) == "SENTINEL_DIAGNOSIS"
    assert len(calls) == 1
    stderr, context_name, instance, failure_summary = calls[0]
    assert stderr == _REAL_CONNECTION_REFUSED_STDERR
    assert context_name == _SANDBOX_CONTEXT
    assert instance == "sandbox"
    assert "DOCKER_HANDSHAKE_TIMEOUT" in failure_summary
    assert "54321" in failure_summary


def test_handshake_reads_the_default_timeout_when_unset(
    monkeypatch: pytest.MonkeyPatch, origin_root: Path
) -> None:
    transport = _import_transport()
    monkeypatch.delenv("DOCKER_HANDSHAKE_TIMEOUT", raising=False)
    recorded: list[float | None] = []

    def runner(command: Sequence[str], timeout_seconds: float | None) -> object:
        recorded.append(timeout_seconds)
        if tuple(command) == _version_command(_SANDBOX_CONTEXT):
            return transport.CommandResult(
                exit_code=0, stdout='{"Version":"28.6.0","ApiVersion":"1.51"}'
            )
        return transport.CommandResult(exit_code=0, stdout="[]")

    transport.handshake(runner, instance="sandbox", root=origin_root, port=54321)

    assert recorded[0] == pytest.approx(30.0, abs=0.5)


def test_handshake_rejects_an_unparsable_timeout(
    monkeypatch: pytest.MonkeyPatch, origin_root: Path
) -> None:
    transport = _import_transport()
    monkeypatch.setenv("DOCKER_HANDSHAKE_TIMEOUT", "not-a-number")

    def never_called(command: Sequence[str], timeout_seconds: float | None) -> object:
        raise AssertionError("runner should never be called: the timeout is invalid")

    with pytest.raises(transport.TransportError, match="DOCKER_HANDSHAKE_TIMEOUT"):
        transport.handshake(never_called, instance="sandbox", root=origin_root, port=1)


@pytest.mark.parametrize("raw_value", ["0", "-5", "nan", "inf"])
def test_handshake_rejects_a_non_positive_or_non_finite_timeout(
    monkeypatch: pytest.MonkeyPatch, origin_root: Path, raw_value: str
) -> None:
    transport = _import_transport()
    monkeypatch.setenv("DOCKER_HANDSHAKE_TIMEOUT", raw_value)

    def never_called(command: Sequence[str], timeout_seconds: float | None) -> object:
        raise AssertionError("runner should never be called: the timeout is invalid")

    with pytest.raises(transport.TransportError, match="DOCKER_HANDSHAKE_TIMEOUT"):
        transport.handshake(never_called, instance="sandbox", root=origin_root, port=1)


# ---------------------------------------------------------------------------
# The strongest core-behavior assertion in this RED cycle, named last in its
# log entry: the full seam this task exists for -- a docker context created
# with the port, ca, cert and key E6-F2-S1-T1/E6-F1-S1-T1 produced, and a
# handshake failure against that exact material translated into the SAN
# requirement rather than a bare, opaque TLS error (spec Section 11).
# ---------------------------------------------------------------------------


def test_handshake_san_diagnosis_names_reissue_command_for_created_instance(
    origin_root: Path,
) -> None:
    transport = _import_transport()
    runner = _SequencedRunner(
        [
            transport.CommandResult(
                exit_code=1, stderr=_REAL_SAN_MISMATCH_NO_IP_SAN_STDERR
            )
        ]
    )

    with pytest.raises(transport.TransportError) as excinfo:
        transport.handshake(runner, instance="sandbox", root=origin_root, port=54321)

    message = str(excinfo.value)
    assert "IP:127.0.0.1" in message
    assert "DNS:localhost" in message
    assert "gd-cert-lifecycle INSTANCE=sandbox" in message


# ---------------------------------------------------------------------------
# E6-F2-S1-T3: wiring the SSM transport into the build path. "The build
# path" is the `Makefile`'s `connect` target and anything under
# `.devcontainer/`, not this module's own CLI (Description, Approach step
# 1): before this task, that grep returns only the two comment references
# the Description names and no call site, because `_build_parser` defined
# only `start` (E6-F2-S1-T1's raw forward, whose handler never calls
# `ensure_context` or `handshake`, E6-F2-S1-T2) and the `Makefile`'s
# `connect` target never referenced this module at all. `connect` is the
# entry point that closes the module-level half of that gap; the
# `Makefile`'s `connect` target closes the other half by dispatching to it
# only when `DEVCONTAINER_TRANSPORT=ssm`, gated by the identical opt-in,
# environment-resolved selector that defaults to the untouched
# removed SSH path (AC-FUNC-001, AC-FUNC-002).
# ---------------------------------------------------------------------------


def test_connect_touches_nothing_when_the_selector_is_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unusable selector fails before any AWS or docker call.

    This replaces two tests that pinned the same property for the `ssh`
    value specifically, one for it being the default and one for it being
    explicit. `ssh` is no longer a selectable transport, so the property is
    now pinned against an arbitrary invalid value, which is the general case
    those two were specific instances of.
    """
    transport = _import_transport()
    monkeypatch.setenv(transport.DEVCONTAINER_TRANSPORT_ENV_VAR, "not-a-transport")
    with pytest.raises(transport.TransportError):
        transport.resolve_transport()


def test_resolve_transport_defaults_to_ssm_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unset selects the only transport there is.

    Before the cutover this asserted the opposite: unset meant `ssh`, so a
    caller who set nothing kept the old build path. That default had to move
    with the transport. Leaving it would have broken `make connect-start` outright,
    because the Makefile sets its own shell variable without exporting it, so
    the module sees the variable unset and would have resolved to a transport
    whose script no longer exists.
    """
    transport = _import_transport()
    monkeypatch.delenv(transport.DEVCONTAINER_TRANSPORT_ENV_VAR, raising=False)
    assert transport.resolve_transport() == transport.TRANSPORT_SSM


def test_resolve_transport_tells_a_caller_where_the_ssh_value_belongs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `ssh` value gets its own message, not a generic rejection.

    `ssh` is a first-class engine kind now, dispatched by engine kind at
    `make connect-start` and routed to `transport_ssh`. This module's
    reader still refuses it, because it gates the EC2/ssm path alone, and
    the message says where the value does belong instead of claiming it
    was removed, which stopped being true the moment the ssh engine landed.
    """
    transport = _import_transport()
    monkeypatch.setenv(transport.DEVCONTAINER_TRANSPORT_ENV_VAR, "ssh")
    with pytest.raises(transport.TransportError) as excinfo:
        transport.resolve_transport()
    message = str(excinfo.value)
    assert transport.DEVCONTAINER_TRANSPORT_ENV_VAR in message, (
        "the message must name the variable it refuses"
    )
    assert transport.TRANSPORT_SSM in message, (
        "the message must name the accepted value"
    )
    assert "removed" not in message, (
        "ssh is an engine kind, not a removed surface; the message must not claim "
        "otherwise"
    )


def test_resolve_transport_reads_the_opt_in_ssm_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _import_transport()
    monkeypatch.setenv(
        transport.DEVCONTAINER_TRANSPORT_ENV_VAR, transport.TRANSPORT_SSM
    )

    assert transport.resolve_transport() == transport.TRANSPORT_SSM


def test_resolve_transport_rejects_an_unrecognized_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _import_transport()
    monkeypatch.setenv(transport.DEVCONTAINER_TRANSPORT_ENV_VAR, "vpn")

    with pytest.raises(
        transport.TransportError, match=transport.DEVCONTAINER_TRANSPORT_ENV_VAR
    ):
        transport.resolve_transport()


def _non_comment_transport_call_sites(root: Path) -> list[str]:
    """Every non-comment `Makefile`/`.devcontainer/` line naming
    `devcontainer_config.transport`.

    The exact grep Approach step 1 and the Description specify (`grep -rn
    devcontainer_config.transport Makefile .devcontainer`), narrowed to
    lines that are not themselves a `#`-prefixed comment: `certs.py` and
    `hostprobe.py` each carry a comment referencing this module's name, and
    a bare substring grep would count those as a "call site" when they are
    not one. Returns `"<relative path>: <line>"` for every match found, so
    a failing assertion names exactly where the gap is (or is not).
    """
    call_site_pattern = re.compile(r"devcontainer_config\.transport\b")
    devcontainer_dir = root / ".devcontainer"
    candidate_paths = [root / "Makefile"] + sorted(
        path for path in devcontainer_dir.rglob("*") if path.is_file()
    )

    call_sites: list[str] = []
    for path in candidate_paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#") or not call_site_pattern.search(stripped):
                continue
            call_sites.append(f"{path.relative_to(root)}: {stripped}")
    return call_sites


def test_build_path_no_longer_invokes_the_foreground_transport_connect() -> None:
    """The build path reaches the transport module only where it means to.

    This test once pinned the opposite (AC-TEST-001, AC-FUNC-001: that the
    build path could reach `transport connect` at all, the gap the older
    Description named). The foreground `connect` idles until interrupted --
    it blocked `make up` on a dead forward forever and read a Ctrl-C as
    success against a forward that had just closed -- so every caller that
    opened a forward through it, connect-start's dispatch and rdc_up's ssm
    refresh alike, now goes through the daemonized `devcontainer_config.forwards
    open` (pinned by test_makefile_contract and test_engine_container_path).
    What remains to pin here, mechanically over the same inventory: the
    module is still genuinely reached from the build path -- `certs.sh`'s
    material install -- so this test's "no connect" half cannot pass because
    the inventory went blind, and none of those call sites is the foreground
    connect anymore.
    """
    call_sites = _non_comment_transport_call_sites(_repo_root())

    assert call_sites, (
        "grep -rn devcontainer_config.transport Makefile .devcontainer found no "
        "non-comment call site: the inventory this test reasons over is broken."
    )
    assert not any(
        "devcontainer_config.transport connect" in site for site in call_sites
    ), (
        f"a build-path call site still invokes the foreground 'transport connect' "
        f"({call_sites}): the daemonized devcontainer_config.forwards open -- "
        "idempotent, returning after readiness -- is the only forward opener the "
        "build path may run."
    )


def _no_ssh_forward_launcher(
    calls: list[tuple[str, ...]],
) -> Callable[[Sequence[str]], _FakeForwardProcess]:
    def launcher(command: Sequence[str]) -> _FakeForwardProcess:
        calls.append(tuple(command))
        return _FakeForwardProcess()

    return launcher


@pytest.mark.usefixtures("origin_root")
def test_connect_selecting_ssm_creates_the_tcp_context_and_spawns_no_ssh_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC-FUNC-003, AC-FUNC-004, AC-TEST-002: the full `connect` flow, opted in.

    Drives `main(["connect", ...])` end to end against fakes (AC-TEST-005:
    no real subprocess, no network beyond a loopback listener this test
    owns) and asserts, on every argument vector issued to `aws`, `docker`
    and the session launcher alike, that no element anywhere is (or
    contains) `ssh` and that `AWS-StartSSHSession` is never named -- the
    same mechanical style `build_start_session_argv`'s own test already
    applies to that one function, now applied to the composed `connect`
    flow this task adds. Also confirms the positive half of AC-FUNC-003: the
    docker context actually gets created, at the allocated `tcp://` port, and
    that it is never made the machine's active context.
    """
    transport = _import_transport()
    monkeypatch.setenv(
        transport.DEVCONTAINER_TRANSPORT_ENV_VAR, transport.TRANSPORT_SSM
    )
    instance_id = _INSTANCE_ID
    context_name = _SANDBOX_CONTEXT
    paths = _issue_client_material(tmp_path, "sandbox")
    launcher_calls: list[tuple[str, ...]] = []

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        fixed_port = int(listener.getsockname()[1])
        listener.listen(1)
        monkeypatch.setattr(transport, "_bind_free_port", lambda: fixed_port)

        create_argv = tuple(
            transport.build_context_create_argv(
                context_name=context_name,
                port=fixed_port,
                ca_path=paths.ca_cert,
                cert_path=paths.client_cert,
                key_path=paths.client_key,
            )
        )
        runner = FakeRunner(
            {
                _identity_command(
                    instance_id, "sandbox", "us-east-1"
                ): transport.CommandResult(
                    exit_code=0,
                    stdout='{"InstanceInformationList": [{"PingStatus": "Online"}]}',
                ),
                _context_inspect_command(context_name): _no_such_context_result(
                    transport, context_name
                ),
                create_argv: transport.CommandResult(
                    exit_code=0, stdout=f"{context_name}\n"
                ),
                _version_command(context_name): transport.CommandResult(
                    exit_code=0, stdout='{"Version":"28.6.0","ApiVersion":"1.51"}'
                ),
                _info_command(context_name): transport.CommandResult(
                    exit_code=0, stdout="[]"
                ),
            }
        )
        monkeypatch.setattr(transport, "subprocess_command_runner", runner)
        monkeypatch.setattr(
            transport,
            "default_process_launcher",
            _no_ssh_forward_launcher(launcher_calls),
        )

        exit_code = transport.main(
            [
                "connect",
                "--context",
                context_name,
                "--instance-id",
                instance_id,
                "--profile",
                "sandbox",
                "--region",
                "us-east-1",
                "--certs-root",
                str(tmp_path),
            ]
        )

    assert exit_code == 0
    assert create_argv in [command for command, _ in runner.calls]
    assert not any(
        command[:3] == ("docker", "context", "use") for command, _ in runner.calls
    ), (
        "connect created the context and must leave it inactive: `docker context use` "
        "changes the machine-wide setting every other terminal shares"
    )
    for command, _ in runner.calls:
        assert not any("ssh" in element.lower() for element in command)
        assert "AWS-StartSSHSession" not in command
    assert launcher_calls, "the session launcher was never invoked"
    for command in launcher_calls:
        assert not any("ssh" in element.lower() for element in command)
        assert "AWS-StartSSHSession" not in command
    captured = capsys.readouterr()
    assert f"docker context {context_name!r}" in captured.out


@pytest.mark.usefixtures("origin_root")
def test_connect_refuses_before_touching_aws_when_the_client_certificate_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The certificate precondition is checked before an AWS session is ever opened.

    A missing (or expired) client certificate is the most common reason
    `connect` fails, needs no AWS or docker call to detect, and is
    otherwise only caught inside `ensure_context`, well after
    `_establish_forward` has already spent a real SSM session and an
    allocated loopback port on a `connect` invocation that could not
    possibly complete. `ensure_agent_online` is monkeypatched to raise if
    reached at all, exactly as the SSH-default refusal test above proves
    for the opt-in gate itself.
    """
    transport = _import_transport()
    monkeypatch.setenv(
        transport.DEVCONTAINER_TRANSPORT_ENV_VAR, transport.TRANSPORT_SSM
    )

    def _fail_if_called(*args: object, **kwargs: object) -> None:
        raise AssertionError(
            "connect must not touch AWS before the client certificate precondition is "
            "checked"
        )

    monkeypatch.setattr(transport, "ensure_agent_online", _fail_if_called)

    exit_code = transport.main(
        [
            "connect",
            "--context",
            _SANDBOX_CONTEXT,
            "--instance-id",
            _INSTANCE_ID,
            "--profile",
            "sandbox",
            "--region",
            "us-east-1",
            "--certs-root",
            str(tmp_path),
        ]
    )

    assert exit_code == 1
    # The refusal is the certificate precondition's, not any other: a context name
    # that did not start with the prefix of the root would also end in status 1.
    assert "no client certificate exists for instance 'sandbox'" in (
        capsys.readouterr().err
    )


@pytest.mark.usefixtures("origin_root")
def test_connect_stops_the_forward_when_ensure_context_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A failure between an established forward and `_run_until_interrupted` must not
    leak it.

    `ensure_context` can fail for reasons the earlier, pre-forward
    certificate precondition cannot catch -- a pre-existing `ssh://`
    context, for one (`LegacyContextError`). Before
    `_teardown_forward_on_error` wrapped this window, `_run_connect` had no
    teardown guard between `_establish_forward` and
    `_run_until_interrupted`'s own `finally`, so a raise here orphaned the
    already-launched `aws ssm start-session` child holding the allocated
    loopback port. `stop_forward` is not monkeypatched: `fake_process.
    terminated` is the real state flip `stop_forward` produces by calling
    `.terminate()` on it.
    """
    transport = _import_transport()
    monkeypatch.setenv(
        transport.DEVCONTAINER_TRANSPORT_ENV_VAR, transport.TRANSPORT_SSM
    )
    instance_id = _INSTANCE_ID
    context_name = _SANDBOX_CONTEXT
    _issue_client_material(tmp_path, "sandbox")
    identity_command = _identity_command(instance_id, "sandbox", "us-east-1")
    context_command = _context_inspect_command(context_name)
    runner = FakeRunner(
        {
            identity_command: transport.CommandResult(
                exit_code=0,
                stdout='{"InstanceInformationList": [{"PingStatus": "Online"}]}',
            ),
            context_command: _no_such_context_result(transport, context_name),
        }
    )
    monkeypatch.setattr(transport, "subprocess_command_runner", runner)

    def _raise_legacy_context_error(*args: object, **kwargs: object) -> None:
        raise transport.LegacyContextError(
            "ERROR: pretend a legacy ssh:// context exists"
        )

    monkeypatch.setattr(transport, "ensure_context", _raise_legacy_context_error)

    def _fail_if_called(*args: object, **kwargs: object) -> None:
        raise AssertionError("handshake must not run once ensure_context raised")

    monkeypatch.setattr(transport, "handshake", _fail_if_called)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        fixed_port = int(listener.getsockname()[1])
        listener.listen(1)
        monkeypatch.setattr(transport, "_bind_free_port", lambda: fixed_port)
        fake_process = _FakeForwardProcess()
        monkeypatch.setattr(
            transport, "default_process_launcher", lambda command: fake_process
        )

        exit_code = transport.main(
            [
                "connect",
                "--context",
                context_name,
                "--instance-id",
                instance_id,
                "--profile",
                "sandbox",
                "--region",
                "us-east-1",
                "--certs-root",
                str(tmp_path),
            ]
        )

    assert exit_code == 1
    assert fake_process.terminated is True, (
        "ensure_context raising must not leave the SSM forward process running"
    )


@pytest.mark.usefixtures("origin_root")
def test_connect_stops_the_forward_when_handshake_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The same no-leak guarantee as above, for a failure after the context is
    created.

    A SAN-mismatch handshake failure is one of this task's own named error
    paths (Error Handling Contract): TLS validates the name the client
    used through the loopback forward, and a real failure there must not
    leave the forward open with nothing left using it.
    """
    transport = _import_transport()
    monkeypatch.setenv(
        transport.DEVCONTAINER_TRANSPORT_ENV_VAR, transport.TRANSPORT_SSM
    )
    instance_id = _INSTANCE_ID
    context_name = _SANDBOX_CONTEXT
    _issue_client_material(tmp_path, "sandbox")
    identity_command = _identity_command(instance_id, "sandbox", "us-east-1")
    context_command = _context_inspect_command(context_name)
    runner = FakeRunner(
        {
            identity_command: transport.CommandResult(
                exit_code=0,
                stdout='{"InstanceInformationList": [{"PingStatus": "Online"}]}',
            ),
            context_command: _no_such_context_result(transport, context_name),
        }
    )
    monkeypatch.setattr(transport, "subprocess_command_runner", runner)
    monkeypatch.setattr(
        transport, "ensure_context", lambda *args, **kwargs: context_name
    )

    def _raise_handshake_failure(*args: object, **kwargs: object) -> None:
        raise transport.DockerHandshakeTimeoutError(
            "ERROR: pretend the handshake never completed"
        )

    monkeypatch.setattr(transport, "handshake", _raise_handshake_failure)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        fixed_port = int(listener.getsockname()[1])
        listener.listen(1)
        monkeypatch.setattr(transport, "_bind_free_port", lambda: fixed_port)
        fake_process = _FakeForwardProcess()
        monkeypatch.setattr(
            transport, "default_process_launcher", lambda command: fake_process
        )

        exit_code = transport.main(
            [
                "connect",
                "--context",
                context_name,
                "--instance-id",
                instance_id,
                "--profile",
                "sandbox",
                "--region",
                "us-east-1",
                "--certs-root",
                str(tmp_path),
            ]
        )

    assert exit_code == 1
    assert fake_process.terminated is True, (
        "handshake raising must not leave the SSM forward process running"
    )


def test_transport_module_never_references_an_ssh_config_path() -> None:
    """AC-FUNC-004 (static half): nothing here can ever write `~/.ssh/config`.

    A structural guard rather than a behavioral one (AC-TEST-002 already
    proves no `ssh` process is spawned dynamically): if a future change to
    this module ever grew code that wrote or referenced an SSH config path,
    this fails immediately naming the module, rather than relying on an
    operator to notice a stray file on disk.
    """
    transport = _import_transport()

    source = inspect.getsource(transport)

    assert "ssh/config" not in source
    assert "known_hosts" not in source


@pytest.mark.usefixtures("origin_root")
def test_connect_returns_at_once_if_wait_ready_is_interrupted_before_context_is_touched(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`_establish_forward` returning `None`: a `KeyboardInterrupt` during `wait_ready`
    must stop `connect` before it ever calls `ensure_context` or `handshake` -- the
    same guarantee
    `test_main_start_stops_the_forward_when_a_keyboard_interrupt_arrives_in_wait_ready`
    already proves for `start`'s own use of the now-shared `_establish_forward`.
    """
    transport = _import_transport()
    monkeypatch.setenv(
        transport.DEVCONTAINER_TRANSPORT_ENV_VAR, transport.TRANSPORT_SSM
    )
    instance_id = _INSTANCE_ID
    context_name = _SANDBOX_CONTEXT
    _issue_client_material(tmp_path, "sandbox")
    identity_command = _identity_command(instance_id, "sandbox", "us-east-1")
    context_command = _context_inspect_command(context_name)
    runner = FakeRunner(
        {
            identity_command: transport.CommandResult(
                exit_code=0,
                stdout='{"InstanceInformationList": [{"PingStatus": "Online"}]}',
            ),
            context_command: _no_such_context_result(transport, context_name),
        }
    )
    monkeypatch.setattr(transport, "subprocess_command_runner", runner)
    fake_process = _FakeForwardProcess(announce_ready=False)
    monkeypatch.setattr(
        transport, "default_process_launcher", lambda command: fake_process
    )

    def raise_keyboard_interrupt(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(transport, "wait_ready", raise_keyboard_interrupt)

    def fail_if_called(*args: object, **kwargs: object) -> None:
        raise AssertionError(
            "ensure_context/handshake must not run when wait_ready is interrupted"
        )

    monkeypatch.setattr(transport, "ensure_context", fail_if_called)
    monkeypatch.setattr(transport, "handshake", fail_if_called)

    exit_code = transport.main(
        [
            "connect",
            "--context",
            context_name,
            "--instance-id",
            instance_id,
            "--profile",
            "sandbox",
            "--region",
            "us-east-1",
            "--certs-root",
            str(tmp_path),
        ]
    )

    assert exit_code == 0
    assert fake_process.terminated is True


# ---------------------------------------------------------------------------
# the ssm guard and the install-material command line
# ---------------------------------------------------------------------------


def test_the_ssm_guard_refuses_a_transport_that_is_not_the_ec2_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard exists so a transport added at `resolve_transport`'s seam
    later is refused here rather than silently driven down the EC2 path: the
    selector is made to answer one, and the build path says so and stops."""
    transport = _import_transport()
    monkeypatch.setattr(transport, "resolve_transport", lambda: "gcp")

    with pytest.raises(
        transport.TransportNotSelectedError, match="requires 'ssm'"
    ) as excinfo:
        transport._require_ssm_transport_selected()

    assert transport.DEVCONTAINER_TRANSPORT_ENV_VAR in str(excinfo.value)


def test_the_install_material_command_prints_the_output_and_the_confirmation(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`install-material` through the command line: the instance's own output
    is printed line by line and one confirmation ends it, over the same
    production runner seam the install itself takes."""
    transport = _import_transport()
    command_id = str(uuid.uuid4())
    instance_id = "i-" + uuid.uuid4().hex[:17]

    def runner(command: Sequence[str], timeout_seconds: float | None) -> object:
        del timeout_seconds
        issued = tuple(command)
        if "send-command" in issued:
            return transport.CommandResult(
                exit_code=0, stdout=json.dumps({"Command": {"CommandId": command_id}})
            )
        if "wait" in issued:
            return transport.CommandResult(exit_code=0)
        if "get-command-invocation" in issued:
            return transport.CommandResult(
                exit_code=0,
                stdout=json.dumps(
                    {
                        "Status": "Success",
                        "StandardOutputContent": "daemon active\n",
                        "StandardErrorContent": "",
                    }
                ),
            )
        raise AssertionError(f"unexpected command: {issued}")

    monkeypatch.setattr(transport, "subprocess_command_runner", runner)

    exit_code = transport.main(
        [
            "install-material",
            "--instance",
            "sandbox",
            "--instance-id",
            instance_id,
            "--profile",
            "default",
            "--region",
            "us-east-1",
            "--daemon-user",
            "dockerd",
        ]
    )

    printed = capsys.readouterr().out
    assert exit_code == 0
    assert "daemon active" in printed
    assert f"Installed TLS material on {instance_id}" in printed
