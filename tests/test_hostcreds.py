"""Tests for devcontainer_config.hostcreds: the host-side credential mechanism's
core (the two resolvers, the startup block and the per-credential fragments).

The `devcontainer_config` import is deferred into function bodies (via
`_import_hostcreds`) instead of done once at module scope, for the same
reason `tests/test_repo.py` documents: the
TDD RED gate stashes this unit's own production-source files and re-runs
a single named test node, and a module-level import would fail COLLECTION
for the whole file (pytest exit 2, no test outcome recorded) instead of
failing the one test for the real reason.

`_FakeRunner` stands in for the injected subprocess runner the way the
deleted catalog suite's double did: it never spawns a process, records
every argv/stdin pair it is handed, and answers from a queue the test
fills beforehand. `_RaisingRunner` stands in for the one case a real
runner can never return from normally: the source binary (security, git,
aws) is not on PATH, which the runner reports by raising
`ExecutableNotFoundError` (or `FileNotFoundError` for a path that is gone), not by
returning a non-zero exit code. No test here
touches the real keychain, the real git config, the real aws CLI, or any
network: a case that starts a program starts a stand-in on a PATH of its own.

No seeded value in this file is a real credential; every one is generated
from `uuid.uuid4()` at test time, so nothing here is itself a secret this
repository's own scanner would need to flag. The same values double as
leak probes: a failing source command's stdout can carry the secret, so
the failure tests queue a generated value on stdout and then assert that
value never appears in the exception's text.

The end-to-end section is the only place this file executes real shell
processes, following the discipline this suite's deleted shell-startup
tests established:
the rendered startup block runs for real under `bash -c` and `zsh -c`,
with HOME pointed at a directory under tmp_path, so the block's
store-directory probe reads only files this test wrote. Both
interpreters are required, not skipped when absent: `make test` checks
uv and zsh as prerequisites before pytest runs (TEST_PREREQUISITE_TOOLS
in the Makefile), so a missing binary is a loud precondition failure of
the test environment (via `_require_interpreter`), never a silently narrowed matrix. The
empty-store-directory silence case is asserted for both shells because
the block's glob probe exists precisely for zsh: a bare `for f in
<dir>/*.env` loop aborts zsh outright when the glob matches nothing
(verified during this module's design), so the block acquires its file
list through a stderr-silenced command substitution instead, and this
suite pins that both shells stay silent, exit zero and keep sourcing.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

import pytest
from command_wait_support import (
    COMMAND_TIMEOUT_VARIABLE,
    deadline_seconds,
    stand_in_lifetime_seconds,
)
from devcontainer_config.hostprobe import read_positive_seconds
from executable_support import (
    MISSING_TOOL_ERRORS,
    Answer,
    StandInTool,
    empty_path,
    only_on_path,
    started_commands,
    started_timeouts,
)
from gd_kit.executables import ExecutableNotFoundError
from keychain_support import ITEM_NOT_FOUND_STATUS

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "HOSTCREDS_SCRIPT_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

if TYPE_CHECKING:
    # Type-only: erased at runtime, so the TDD RED gate's stash of this
    # unit's own production source cannot break this file's COLLECTION
    # (the runtime import stays deferred, per the module docstring); it
    # exists only so the helpers below take the real types instead of
    # object and every call site needs no cast.
    from devcontainer_config.hostcreds import CredentialSpec, ResolvedCredential

# The shells the end-to-end cases run the rendered block under: bash (the
# devcontainer's interactive default) and zsh (the container's login shell).
# Both are required, matching `make test`'s prerequisite tools
# (TEST_PREREQUISITE_TOOLS in the Makefile: uv, zsh); a missing binary is a
# loud precondition failure via `_require_interpreter`, never a silently
# narrowed matrix.
E2E_SHELLS: tuple[str, ...] = ("bash", "zsh")

# The profile every fragment here is rendered for: the one the expiry notice's
# `make push-creds` command names.
_PROFILE = "example-profile"


def _import_hostcreds() -> ModuleType:
    """Import devcontainer_config.hostcreds from inside a function body.

    See the module docstring for why this is not a module-level import.
    """
    return importlib.import_module("devcontainer_config.hostcreds")


def _seeded_value(prefix: str = "value") -> str:
    """A generated placeholder value, unique per call, never a real credential."""
    return f"{prefix}-{uuid.uuid4().hex}"


def _ok(stdout: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


def _err(
    stderr: str, *, returncode: int = 1, stdout: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


class _FakeRunner:
    """A Runner double: records every call, answers from a queue, spawns nothing.

    `calls` holds the (argv, stdin) pairs exactly as before; the optional
    keyword-only `env` the production runner now accepts is recorded in
    the parallel `envs` list, one entry per call, so a test can pin what
    environment a resolver handed the child without disturbing the
    established call-shape assertions.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], str | None]] = []
        self.envs: list[Mapping[str, str] | None] = []
        self._queue: list[subprocess.CompletedProcess[str]] = []

    def queue(self, result: subprocess.CompletedProcess[str]) -> None:
        self._queue.append(result)

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((tuple(argv), stdin))
        self.envs.append(env)
        assert self._queue, "_FakeRunner was invoked with no queued response"
        return self._queue.pop(0)


class _RaisingRunner:
    """A Runner double standing in for a host without the source binary on PATH.

    `missing` makes the error a runner raises for the program it was asked to start.
    """

    def __init__(self, missing: Callable[[str], Exception]) -> None:
        self.calls: list[tuple[tuple[str, ...], str | None]] = []
        self._missing = missing

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((tuple(argv), stdin))
        raise self._missing(argv[0])


def _resolved(
    hc: ModuleType,
    name: str,
    source: str,
    labels: dict[str, str],
    value: str,
    *,
    expires_at: str | None = None,
) -> ResolvedCredential:
    """A ResolvedCredential built from parts, for the renderer tests.

    The renderer only reads the credential's fields, so tests build them
    directly instead of routing through a resolver and a fake runner.
    """
    spec: CredentialSpec = hc.CredentialSpec(name=name, source=source, labels=labels)
    credential: ResolvedCredential = hc.ResolvedCredential(
        spec=spec, value=value, expires_at=expires_at
    )
    return credential


# ---------------------------------------------------------------------------
# subprocess_runner: the production seam, exercised against a real child
# ---------------------------------------------------------------------------


def test_subprocess_runner_feeds_stdin_to_a_real_child_and_captures_stdout() -> None:
    """The production runner, round-tripped for real -- the fakes above
    never exercise it, and the resolvers' argv/stdin contract is only
    proven if the seam itself works. Mirrors the deleted catalog suite's
    test of that module's twin runner. `sh -c cat` reads its stdin and
    writes it back verbatim, so one round trip proves both halves of the
    seam: the stdin document reaches the child, and the child's stdout
    comes back captured as text.
    """
    hc = _import_hostcreds()
    payload = _seeded_value("stdin-payload")

    result = hc.subprocess_runner(["sh", "-c", "cat"], payload)

    assert result.returncode == 0
    assert result.stdout == payload


def test_subprocess_runner_forwards_env_to_a_real_child() -> None:
    """The env half of the seam, proven against a real child the way the
    stdin half above is: a resolver that must constrain a child's
    environment only works if the
    production runner actually delivers the mapping to the subprocess.
    """
    hc = _import_hostcreds()
    value = _seeded_value("env-payload")

    result = hc.subprocess_runner(
        ["sh", "-c", 'printf %s "$HOSTCREDS_RUNNER_TEST_VAR"'],
        None,
        env={**os.environ, "HOSTCREDS_RUNNER_TEST_VAR": value},
    )

    assert result.returncode == 0
    assert result.stdout == value


# ---------------------------------------------------------------------------
# subprocess_runner: a command that never answers, and an answer that is not text
# ---------------------------------------------------------------------------

# The shortest wait a person is given to read a keychain access prompt and answer it,
# which the default deadline of a command must not undercut.
A_PERSON_ANSWERS_WITHIN_SECONDS = 60.0

# A child that prints what it was given on standard input and then waits for as many
# seconds as its first argument says, so the timeout it runs into holds the text a leak
# would show. It ends itself, as every stand-in of a command that never answers does.
_NEVER_ANSWERS = (
    "import sys\n"
    "import threading\n"
    "sys.stdout.write(sys.stdin.read())\n"
    "sys.stdout.flush()\n"
    "threading.Event().wait(float(sys.argv[1]))\n"
)

# A child that prints what it was given on standard input and then two bytes that are
# not UTF-8, on the stream its first argument names.
_ANSWERS_IN_BYTES = (
    "import sys\n"
    "stream = sys.stdout if sys.argv[1] == 'stdout' else sys.stderr\n"
    "stream.buffer.write(sys.stdin.read().encode() + bytes([0xFF, 0xFE]))\n"
    "stream.flush()\n"
)

# A child that records that it ran, in the file its first argument names.
_RECORDS_THAT_IT_RAN = (
    "import sys\nfrom pathlib import Path\nPath(sys.argv[1]).write_text('ran')\n"
)


def _script(tmp_path: Path, name: str, source: str) -> Path:
    script = tmp_path / name
    script.write_text(source, encoding="utf-8")
    return script


def test_the_deadline_of_a_command_is_read_from_the_variable_the_docs_name() -> None:
    hc = _import_hostcreds()

    assert hc.COMMAND_TIMEOUT_ENV_VAR == COMMAND_TIMEOUT_VARIABLE


def test_the_default_deadline_is_long_enough_for_a_person_to_answer() -> None:
    hc = _import_hostcreds()

    assert hc.COMMAND_TIMEOUT_DEFAULT_SECONDS >= A_PERSON_ANSWERS_WITHIN_SECONDS


def test_subprocess_runner_gives_a_command_the_default_deadline_when_none_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hc = _import_hostcreds()
    stand_in = StandInTool(tmp_path, hc.SECURITY_EXECUTABLE, Answer())
    only_on_path(monkeypatch, stand_in.directory)
    monkeypatch.delenv(COMMAND_TIMEOUT_VARIABLE, raising=False)
    deadlines = started_timeouts(monkeypatch)

    hc.subprocess_runner([hc.SECURITY_EXECUTABLE], None)

    assert deadlines == [hc.COMMAND_TIMEOUT_DEFAULT_SECONDS]


def test_subprocess_runner_gives_a_command_the_deadline_the_variable_sets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hc = _import_hostcreds()
    stand_in = StandInTool(tmp_path, hc.SECURITY_EXECUTABLE, Answer())
    only_on_path(monkeypatch, stand_in.directory)
    monkeypatch.setenv(COMMAND_TIMEOUT_VARIABLE, str(deadline_seconds()))
    deadlines = started_timeouts(monkeypatch)

    hc.subprocess_runner([hc.SECURITY_EXECUTABLE], None)

    assert deadlines == [deadline_seconds()]


def test_subprocess_runner_starts_the_program_it_found_on_path_by_its_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hc = _import_hostcreds()
    stand_in = StandInTool(
        tmp_path, hc.AWS_EXECUTABLE, Answer(stdout="answer\n", exit_code=3)
    )
    only_on_path(monkeypatch, stand_in.directory)
    started = started_commands(monkeypatch)

    done = hc.subprocess_runner([hc.AWS_EXECUTABLE, "configure", "list"], None)

    assert started == [[str(stand_in.path), "configure", "list"]]
    assert stand_in.calls == [["configure", "list"]]
    assert (done.returncode, done.stdout) == (3, "answer\n")


def test_subprocess_runner_with_no_program_on_path_raises_the_error_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hc = _import_hostcreds()
    empty_path(monkeypatch, tmp_path)
    started = started_commands(monkeypatch)

    with pytest.raises(ExecutableNotFoundError, match=hc.SECURITY_EXECUTABLE):
        hc.subprocess_runner([hc.SECURITY_EXECUTABLE], None)

    assert started == []


@pytest.mark.parametrize("raw", ["0", "-1", "soon", "nan", "inf"])
def test_subprocess_runner_refuses_a_bad_deadline_before_it_runs_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    hc = _import_hostcreds()
    ran = tmp_path / "ran"
    script = _script(tmp_path, "records_that_it_ran.py", _RECORDS_THAT_IT_RAN)
    monkeypatch.setenv(COMMAND_TIMEOUT_VARIABLE, raw)

    with pytest.raises(hc.HostCredsError) as raised:
        hc.subprocess_runner([sys.executable, str(script), str(ran)], None)

    assert COMMAND_TIMEOUT_VARIABLE in str(raised.value)
    assert raw in str(raised.value)
    assert not ran.exists(), "a command that has no deadline to run under is not run"


def test_subprocess_runner_ends_a_command_that_never_answers_and_says_which(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hc = _import_hostcreds()
    script = _script(tmp_path, "never_answers.py", _NEVER_ANSWERS)
    argv = [sys.executable, str(script), str(stand_in_lifetime_seconds())]
    value = _seeded_value("stdin-payload")
    monkeypatch.setenv(COMMAND_TIMEOUT_VARIABLE, str(deadline_seconds()))

    with pytest.raises(hc.ResolutionError) as raised:
        hc.subprocess_runner(argv, value)

    error = raised.value
    assert isinstance(error, hc.CommandTimedOutError)
    message = str(error)
    assert shlex.join(argv) in message, "the command that did not answer"
    assert f"{deadline_seconds():g} seconds" in message
    assert COMMAND_TIMEOUT_VARIABLE in message, "how to wait longer"
    assert value not in message, "what the command had printed is not repeated"
    assert error.seconds == deadline_seconds()
    assert error.argv == tuple(argv)
    assert error.__cause__ is None and error.__suppress_context__, (
        "the timeout of the subprocess module holds what the command had printed"
    )


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_subprocess_runner_names_output_that_is_not_utf8_and_quotes_none_of_it(
    tmp_path: Path, stream: str
) -> None:
    hc = _import_hostcreds()
    script = _script(tmp_path, "answers_in_bytes.py", _ANSWERS_IN_BYTES)
    argv = [sys.executable, str(script), stream]
    value = _seeded_value("stdin-payload")

    with pytest.raises(hc.ResolutionError) as raised:
        hc.subprocess_runner(argv, value)

    error = raised.value
    assert isinstance(error, hc.UndecodableOutputError)
    message = str(error)
    assert shlex.join(argv) in message, "the command whose answer could not be read"
    assert "UTF-8" in message
    for quoted in (value, "0xff", "position", "invalid start byte"):
        assert quoted not in message.lower(), "the byte, its offset and the text around"
    assert error.__cause__ is None and error.__suppress_context__, (
        "the decoding error holds the whole of the answer"
    )


# ---------------------------------------------------------------------------
# The resolvers: successes, with exact argv shape
# ---------------------------------------------------------------------------


def test_resolve_keychain_argv_carries_labels_only() -> None:
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(
        name="GITHUB_TOKEN",
        source=hc.SOURCE_KEYCHAIN,
        labels={"service": "devcontainer/demo/GITHUB_TOKEN"},
    )
    runner = _FakeRunner()
    password = _seeded_value("kc-password")
    runner.queue(_ok(f"{password}\n"))

    credential = hc.resolve(spec, runner)

    assert credential.value == password
    assert credential.expires_at is None
    (argv, stdin) = runner.calls[0]
    # The exact production argv: labels only, value never present, and
    # exactly one trailing newline (the CLI's, not the password's)
    # stripped from stdout.
    assert argv == (
        "security",
        "find-generic-password",
        "-w",
        "-s",
        "devcontainer/demo/GITHUB_TOKEN",
    )
    assert stdin is None


def test_resolve_keychain_appends_account_only_when_set() -> None:
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(
        name="GH_PAT",
        source=hc.SOURCE_KEYCHAIN,
        labels={"service": "gh.example/service", "account": "alice"},
    )
    runner = _FakeRunner()
    runner.queue(_ok(f"{_seeded_value()}\n"))

    hc.resolve_keychain(spec, runner)

    (argv, _stdin) = runner.calls[0]
    assert argv == (
        "security",
        "find-generic-password",
        "-w",
        "-s",
        "gh.example/service",
        "-a",
        "alice",
    )


def test_resolve_keychain_without_a_service_label_fails_fast() -> None:
    """specs_from_profile applies the default, so a spec missing the label was
    built by hand; the named failure beats a KeyError.
    """
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(name="X", source=hc.SOURCE_KEYCHAIN, labels={})
    with pytest.raises(hc.HostCredsError) as excinfo:
        hc.resolve_keychain(spec, _FakeRunner())
    assert "X" in str(excinfo.value)
    assert "service" in str(excinfo.value)


def test_resolve_aws_export_argv_carries_only_the_profile() -> None:
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(
        name="AWS_SANDBOX", source=hc.SOURCE_AWS_EXPORT, labels={"profile": "sandbox"}
    )
    runner = _FakeRunner()
    document = {
        "AccessKeyId": _seeded_value("aki"),
        "SecretAccessKey": _seeded_value("sk"),
        "SessionToken": _seeded_value("st"),
        "Expiration": "2030-06-01T12:00:00+00:00",
    }
    runner.queue(_ok(json.dumps(document) + "\n"))

    credential = hc.resolve_aws_export(spec, runner)

    assert credential.value == json.dumps(document)
    assert credential.expires_at == "2030-06-01T12:00:00+00:00"
    (argv, stdin) = runner.calls[0]
    assert argv == ("aws", "configure", "export-credentials", "--profile", "sandbox")
    assert stdin is None


def test_resolve_aws_export_without_expiration_has_no_expiry() -> None:
    """A static access key exports no SessionToken and no Expiration; the
    resolver must treat that as a complete answer, not a malformed one.
    """
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(
        name="AWS_STATIC", source=hc.SOURCE_AWS_EXPORT, labels={"profile": "default"}
    )
    runner = _FakeRunner()
    runner.queue(
        _ok(json.dumps({"AccessKeyId": "AKI", "SecretAccessKey": "SK"}) + "\n")
    )

    credential = hc.resolve_aws_export(spec, runner)

    assert credential.expires_at is None


def test_resolve_keeps_exactly_one_trailing_newline_in_the_value() -> None:
    """The exactly-one-trailing-newline contract: the source command's line
    terminator is removed, and only it -- a value genuinely ending in a
    newline byte survives the strip. An rstrip() here would eat the
    value's own trailing newline and silently change the secret.
    """
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(
        name="NEWLINE_TOKEN", source=hc.SOURCE_KEYCHAIN, labels={"service": "s"}
    )
    runner = _FakeRunner()
    runner.queue(_ok("value\n\n"))

    credential = hc.resolve_keychain(spec, runner)

    assert credential.value == "value\n"


# ---------------------------------------------------------------------------
# The resolvers: failures. Every case queues a generated value on stdout
# and asserts it never reaches the exception's text: stdout is where the
# secret travels, so the diagnostics must quote stderr only.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("spec_labels", "source", "stderr"),
    [
        ({"service": "devcontainer/x/GITHUB_TOKEN"}, "keychain", "could not be found"),
        ({"profile": "default"}, "aws-export", "Unable to locate credentials"),
    ],
    ids=["keychain", "aws-export"],
)
def test_resolve_nonzero_exit_quotes_stderr_never_stdout(
    tmp_path: Path, spec_labels: dict[str, str], source: str, stderr: str
) -> None:
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(name="THE_NAME", source=source, labels=spec_labels)
    runner = _FakeRunner()
    leak = _seeded_value("secret")
    runner.queue(_err(stderr, returncode=44, stdout=leak))

    with pytest.raises(hc.ResolutionError) as excinfo:
        hc.resolve(spec, runner)
    message = str(excinfo.value)
    assert stderr in message
    assert "44" in message
    assert leak not in message


@pytest.mark.parametrize(
    ("spec_labels", "source"),
    [
        ({"service": "devcontainer/x/GITHUB_TOKEN"}, "keychain"),
        ({"profile": "default"}, "aws-export"),
    ],
    ids=["keychain", "aws-export"],
)
@pytest.mark.parametrize("status", [1, 36, 44])
def test_resolve_nonzero_exit_is_a_command_failure_that_carries_the_status(
    spec_labels: dict[str, str], source: str, status: int
) -> None:
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(name="THE_NAME", source=source, labels=spec_labels)
    runner = _FakeRunner()
    runner.queue(_err("stderr text", returncode=status))

    with pytest.raises(hc.CommandFailedError) as excinfo:
        hc.resolve(spec, runner)
    assert excinfo.value.returncode == status
    assert isinstance(excinfo.value, hc.ResolutionError)
    assert not isinstance(excinfo.value, hc.EmptyValueError)


def test_the_not_found_status_is_the_one_security_exits_with() -> None:
    """44 is what `security find-generic-password` exits with for a missing item, as the
    double the `creds-init` suites share states it, without importing this module."""
    hc = _import_hostcreds()

    assert hc.KEYCHAIN_ITEM_NOT_FOUND_STATUS == ITEM_NOT_FOUND_STATUS


@pytest.mark.parametrize(
    ("spec_labels", "source", "stdout"),
    [
        ({"service": "s"}, "keychain", "\n"),
        ({"profile": "default"}, "aws-export", "\n"),
    ],
    ids=["keychain", "aws-export"],
)
def test_resolve_an_empty_value_is_an_empty_value_failure_not_a_command_failure(
    spec_labels: dict[str, str], source: str, stdout: str
) -> None:
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(name="THE_NAME", source=source, labels=spec_labels)
    runner = _FakeRunner()
    runner.queue(_ok(stdout))

    with pytest.raises(hc.EmptyValueError) as excinfo:
        hc.resolve(spec, runner)
    assert isinstance(excinfo.value, hc.ResolutionError)
    assert not isinstance(excinfo.value, hc.CommandFailedError)


@pytest.mark.parametrize(
    ("source", "binary"),
    [("keychain", "security"), ("aws-export", "aws")],
)
@pytest.mark.parametrize(
    "missing", MISSING_TOOL_ERRORS.values(), ids=list(MISSING_TOOL_ERRORS)
)
def test_resolve_missing_binary_names_the_binary(
    source: str, binary: str, missing: Callable[[str], Exception]
) -> None:
    hc = _import_hostcreds()
    labels: dict[str, str] = {
        "keychain": {"service": "s"},
        "aws-export": {"profile": "default"},
    }[source]
    spec = hc.CredentialSpec(name="THE_NAME", source=source, labels=labels)

    with pytest.raises(hc.ResolutionError) as excinfo:
        hc.resolve(spec, _RaisingRunner(missing))
    message = str(excinfo.value)
    assert binary in message
    assert "PATH" in message


@pytest.mark.parametrize(
    ("source", "binary"),
    [("keychain", "security"), ("aws-export", "aws")],
)
def test_resolve_with_the_production_runner_names_a_binary_that_is_not_on_path(
    source: str, binary: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hc = _import_hostcreds()
    labels: dict[str, str] = {
        "keychain": {"service": "s"},
        "aws-export": {"profile": "default"},
    }[source]
    spec = hc.CredentialSpec(name="THE_NAME", source=source, labels=labels)
    empty_path(monkeypatch, tmp_path)

    with pytest.raises(hc.ResolutionError) as excinfo:
        hc.resolve(spec, hc.subprocess_runner)

    assert f"The {binary!r} binary is not on PATH" in str(excinfo.value)


def test_resolve_keychain_empty_value_raises() -> None:
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(
        name="EMPTY_TOKEN", source=hc.SOURCE_KEYCHAIN, labels={"service": "s"}
    )
    runner = _FakeRunner()
    runner.queue(_ok("\n"))

    with pytest.raises(hc.ResolutionError) as excinfo:
        hc.resolve_keychain(spec, runner)
    assert "EMPTY_TOKEN" in str(excinfo.value)
    assert "empty" in str(excinfo.value)


def test_resolve_aws_export_empty_output_raises() -> None:
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(
        name="AWS_EMPTY", source=hc.SOURCE_AWS_EXPORT, labels={"profile": "default"}
    )
    runner = _FakeRunner()
    runner.queue(_ok("\n"))

    with pytest.raises(hc.ResolutionError) as excinfo:
        hc.resolve_aws_export(spec, runner)
    assert "AWS_EMPTY" in str(excinfo.value)


def test_resolve_aws_export_non_json_output_raises_without_quoting_it() -> None:
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(
        name="AWS_BAD", source=hc.SOURCE_AWS_EXPORT, labels={"profile": "default"}
    )
    runner = _FakeRunner()
    leak = _seeded_value("garbage")
    runner.queue(_ok(f"{leak}\n"))

    with pytest.raises(hc.ResolutionError) as excinfo:
        hc.resolve_aws_export(spec, runner)
    message = str(excinfo.value)
    assert "AWS_BAD" in message
    assert "JSON" in message
    assert leak not in message


def test_resolve_aws_export_missing_field_names_the_field() -> None:
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(
        name="AWS_PARTIAL", source=hc.SOURCE_AWS_EXPORT, labels={"profile": "default"}
    )
    runner = _FakeRunner()
    leak = _seeded_value("aki")
    runner.queue(_ok(json.dumps({"AccessKeyId": leak}) + "\n"))

    with pytest.raises(hc.ResolutionError) as excinfo:
        hc.resolve_aws_export(spec, runner)
    message = str(excinfo.value)
    # The missing FIELD is named (metadata, not a secret); the value that
    # WAS present is not.
    assert "SecretAccessKey" in message
    assert leak not in message


def test_resolve_with_an_unknown_source_fails_fast() -> None:
    hc = _import_hostcreds()
    spec = hc.CredentialSpec(name="X", source="vault", labels={})
    with pytest.raises(hc.HostCredsError) as excinfo:
        hc.resolve(spec, _FakeRunner())
    message = str(excinfo.value)
    assert "vault" in message
    for source in (hc.SOURCE_KEYCHAIN, hc.SOURCE_AWS_EXPORT):
        assert source in message


# ---------------------------------------------------------------------------
# render_env_fragment
# ---------------------------------------------------------------------------


def _keychain_credential(hc: ModuleType, name: str, value: str) -> ResolvedCredential:
    return _resolved(
        hc, name, hc.SOURCE_KEYCHAIN, {"service": f"devcontainer/x/{name}"}, value
    )


def test_fragment_starts_with_the_fragment_marker() -> None:
    hc = _import_hostcreds()
    for credential in (
        _keychain_credential(hc, "GITHUB_TOKEN", "v"),
        _resolved(
            hc,
            "AWS_SESSION",
            hc.SOURCE_AWS_EXPORT,
            {"profile": "default"},
            json.dumps({"AccessKeyId": "AKI", "SecretAccessKey": "SK"}),
        ),
    ):
        fragment = hc.render_env_fragment(credential, _PROFILE)
        assert fragment.splitlines()[0] == hc.FRAGMENT_MARKER
        assert fragment.endswith("\n")


def test_fragment_escapes_hostile_values_into_the_export_line() -> None:
    hc = _import_hostcreds()
    hostile = 'it\'s "double" $dollar `tick` \\slash\nnewline\ttab'
    credential = _keychain_credential(hc, "HOSTILE_VALUE", hostile)

    fragment = hc.render_env_fragment(credential, _PROFILE)

    expected = "export HOSTILE_VALUE='" + hostile.replace("'", "'\\''") + "'"
    assert expected in fragment
    # Exactly one export statement: the value's own newline spans a second
    # physical line, so counting occurrences (not splitlines-startswith)
    # is the correct single-export invariant here.
    assert fragment.count("export ") == 1
    # No guard for a non-expiring source, and nothing that prints.
    assert "date +%s" not in fragment
    assert "echo " not in fragment


def test_fragment_for_aws_export_emits_the_three_aws_variables() -> None:
    hc = _import_hostcreds()
    document = {
        "AccessKeyId": "AKI" + uuid.uuid4().hex[:8].upper(),
        "SecretAccessKey": _seeded_value("sk"),
        "SessionToken": _seeded_value("st"),
        "Expiration": "2030-06-01T12:00:00+00:00",
    }
    credential = _resolved(
        hc,
        "AWS_SESSION",
        hc.SOURCE_AWS_EXPORT,
        {"profile": "sandbox"},
        json.dumps(document),
        expires_at=document["Expiration"],
    )

    fragment = hc.render_env_fragment(credential, _PROFILE)

    assert f"export AWS_ACCESS_KEY_ID='{document['AccessKeyId']}'" in fragment
    assert f"export AWS_SECRET_ACCESS_KEY='{document['SecretAccessKey']}'" in fragment
    assert f"export AWS_SESSION_TOKEN='{document['SessionToken']}'" in fragment
    # A non-AWS-var credential name also exports the raw JSON document
    # (the only place the Expiration field travels).
    assert f"export AWS_SESSION='{json.dumps(document)}'" in fragment


def test_fragment_for_aws_export_omits_an_absent_session_token() -> None:
    hc = _import_hostcreds()
    document = {"AccessKeyId": "AKI", "SecretAccessKey": "SK"}
    credential = _resolved(
        hc,
        "AWS_STATIC",
        hc.SOURCE_AWS_EXPORT,
        {"profile": "default"},
        json.dumps(document),
    )

    fragment = hc.render_env_fragment(credential, _PROFILE)

    assert "export AWS_ACCESS_KEY_ID='AKI'" in fragment
    assert "export AWS_SECRET_ACCESS_KEY='SK'" in fragment
    assert "AWS_SESSION_TOKEN" not in fragment


def test_fragment_for_aws_export_with_an_aws_var_name_skips_the_raw_export() -> None:
    """Naming an aws-export entry AWS_ACCESS_KEY_ID must not clobber the
    parsed export with the whole JSON document.
    """
    hc = _import_hostcreds()
    document = {"AccessKeyId": "AKI", "SecretAccessKey": "SK"}
    credential = _resolved(
        hc,
        "AWS_ACCESS_KEY_ID",
        hc.SOURCE_AWS_EXPORT,
        {"profile": "default"},
        json.dumps(document),
    )

    fragment = hc.render_env_fragment(credential, _PROFILE)

    assert fragment.count("export ") == 2
    assert "export AWS_ACCESS_KEY_ID='AKI'" in fragment


def test_fragment_expiry_guard_carries_the_exact_epoch() -> None:
    hc = _import_hostcreds()
    expires_at = "2030-06-01T12:00:00+00:00"
    # The expected epoch is computed here with datetime, independently of
    # the module, then also pinned to its literal so a timezone-dependent
    # machine cannot make the comparison vacuous.
    expected_epoch = int(datetime.fromisoformat(expires_at).timestamp())
    assert expected_epoch == 1906545600
    credential = _resolved(
        hc,
        "AWS_SESSION",
        hc.SOURCE_AWS_EXPORT,
        {"profile": "default"},
        json.dumps({"AccessKeyId": "AKI", "SecretAccessKey": "SK"}),
        expires_at=expires_at,
    )

    fragment = hc.render_env_fragment(credential, _PROFILE)

    assert f'if [ "$(date +%s)" -lt {expected_epoch} ]; then' in fragment
    # Substrings, not the full notice sentence: the wording may be tuned,
    # but it must keep naming the credential, saying it expired, and
    # naming the refresh command with the profile it needs.
    assert "notice: AWS_SESSION" in fragment
    assert "expired" in fragment
    assert f"make push-creds PROFILE={_PROFILE}" in fragment
    assert "echo " not in fragment


def test_fragment_guard_block_is_the_lines_the_module_names() -> None:
    """The block of an expiring fragment is its guard line, the exports indented,
    `else`, the notice and `fi`, each as the module names it, because a check of a
    fragment in a container reads the block back from those names."""
    hc = _import_hostcreds()
    document = json.dumps({"AccessKeyId": "AKI", "SecretAccessKey": "SK"})
    credential = _resolved(
        hc,
        "AWS_SESSION",
        hc.SOURCE_AWS_EXPORT,
        {"profile": "default"},
        document,
        expires_at="2030-06-01T12:00:00+00:00",
    )

    lines = hc.render_env_fragment(credential, _PROFILE).splitlines()

    guard = lines.index(f"{hc.EXPIRY_GUARD_BEFORE}1906545600{hc.EXPIRY_GUARD_AFTER}")
    indent = hc.EXPIRY_GUARD_INDENT
    assert lines[guard + 1 :] == [
        f"{indent}export AWS_ACCESS_KEY_ID='AKI'",
        f"{indent}export AWS_SECRET_ACCESS_KEY='SK'",
        f"{indent}export AWS_SESSION='{document}'",
        hc.EXPIRY_GUARD_ELSE,
        hc.expiry_notice_line("AWS_SESSION", _PROFILE),
        hc.EXPIRY_GUARD_END,
    ]


def test_expiry_notice_line_names_the_credential_and_the_refresh_command() -> None:
    hc = _import_hostcreds()

    line = hc.expiry_notice_line("AWS_EXPORT_EXAMPLE_DEV", _PROFILE)

    refresh = hc.make_command("push-creds", _PROFILE)
    assert line == (
        f"{hc.EXPIRY_GUARD_INDENT}printf '%s\\n' \"notice: AWS_EXPORT_EXAMPLE_DEV "
        f'expired; refresh with: {refresh}" >&2'
    )


@pytest.mark.parametrize(
    ("aws_profile", "name"),
    [
        ("example-dev", "AWS_EXPORT_EXAMPLE_DEV"),
        ("a.b c", "AWS_EXPORT_A_B_C"),
        ("Prod_1", "AWS_EXPORT_PROD_1"),
    ],
)
def test_an_exported_session_is_named_after_its_aws_profile(
    aws_profile: str, name: str
) -> None:
    hc = _import_hostcreds()

    assert hc.aws_export_name(aws_profile) == name


@pytest.mark.parametrize("aws_profile", ["example-dev", "a.b c", "Prod_1"])
@pytest.mark.parametrize("with_a_session", [True, False])
def test_a_fragment_exports_only_the_names_the_fragment_names_list(
    aws_profile: str, with_a_session: bool
) -> None:
    """The check of a fragment in a container understands an export of the names that
    `aws_fragment_names` lists and of no other, so a name the renderer writes and the
    list leaves out would make a real fragment one that check does not understand."""
    hc = _import_hostcreds()
    document = {"AccessKeyId": "AKI", "SecretAccessKey": "SK"}
    if with_a_session:
        document["SessionToken"] = "ST"
    credential = _resolved(
        hc,
        hc.aws_export_name(aws_profile),
        hc.SOURCE_AWS_EXPORT,
        {"profile": aws_profile},
        json.dumps(document),
        expires_at="2030-06-01T12:00:00+00:00" if with_a_session else None,
    )

    fragment = hc.render_env_fragment(credential, _PROFILE)

    exported = set(
        re.findall(r"^ *export ([A-Za-z_][A-Za-z0-9_]*)=", fragment, re.MULTILINE)
    )
    names = hc.aws_fragment_names(aws_profile)
    assert len(set(names)) == len(names)
    assert exported <= set(names)
    if with_a_session:
        assert exported == set(names)


@pytest.mark.parametrize(
    "profile",
    ["", "Upper", "two words", 'quote"', "semi;colon", "$(command)", "a/b", "-lead"],
)
def test_fragment_refuses_a_profile_name_that_could_not_sit_in_the_notice(
    profile: str,
) -> None:
    """The profile is written into the notice's shell text, so a name outside the
    grammar of a profile name is refused before anything is rendered, and the message
    names the credential.
    """
    hc = _import_hostcreds()
    credential = _resolved(
        hc,
        "AWS_SESSION",
        hc.SOURCE_AWS_EXPORT,
        {"profile": "default"},
        json.dumps({"AccessKeyId": "AKI", "SecretAccessKey": "SK"}),
        expires_at="2030-06-01T12:00:00+00:00",
    )

    with pytest.raises(hc.HostCredsError) as excinfo:
        hc.render_env_fragment(credential, profile)

    assert "AWS_SESSION" in str(excinfo.value)
    assert "AKI" not in str(excinfo.value)


def test_fragment_expiry_guard_reads_a_naive_timestamp_as_utc() -> None:
    """The aws CLI always prints an offset; a naive string only reaches the
    renderer through a hand-built credential, and the guard's verdict
    must not then depend on the machine's timezone.
    """
    hc = _import_hostcreds()
    credential = _resolved(
        hc,
        "AWS_SESSION",
        hc.SOURCE_AWS_EXPORT,
        {"profile": "default"},
        json.dumps({"AccessKeyId": "AKI", "SecretAccessKey": "SK"}),
        expires_at="2030-06-01T12:00:00",
    )

    fragment = hc.render_env_fragment(credential, _PROFILE)

    expected = int(datetime(2030, 6, 1, 12, 0, 0, tzinfo=UTC).timestamp())
    assert f"-lt {expected} ]; then" in fragment


def test_fragment_with_an_unparseable_expiry_raises() -> None:
    hc = _import_hostcreds()
    credential = _resolved(
        hc,
        "AWS_SESSION",
        hc.SOURCE_AWS_EXPORT,
        {"profile": "default"},
        json.dumps({"AccessKeyId": "AKI", "SecretAccessKey": "SK"}),
        expires_at="not a timestamp",
    )
    with pytest.raises(hc.HostCredsError) as excinfo:
        hc.render_env_fragment(credential, _PROFILE)
    assert "AWS_SESSION" in str(excinfo.value)


def test_fragment_with_damaged_aws_json_raises_without_quoting_it() -> None:
    hc = _import_hostcreds()
    leak = _seeded_value("damaged")
    credential = _resolved(
        hc, "AWS_SESSION", hc.SOURCE_AWS_EXPORT, {"profile": "p"}, leak
    )
    with pytest.raises(hc.HostCredsError) as excinfo:
        hc.render_env_fragment(credential, _PROFILE)
    message = str(excinfo.value)
    assert "AWS_SESSION" in message
    assert "make push-creds" in message
    assert leak not in message


def test_fragment_with_an_empty_aws_field_raises() -> None:
    """The render-side field check matches the resolver's: an empty string
    field is as unusable as a missing one -- an empty AccessKeyId must
    raise, never render `export AWS_ACCESS_KEY_ID=''`.
    """
    hc = _import_hostcreds()
    credential = _resolved(
        hc,
        "AWS_SESSION",
        hc.SOURCE_AWS_EXPORT,
        {"profile": "default"},
        json.dumps({"AccessKeyId": "", "SecretAccessKey": "SK"}),
    )
    with pytest.raises(hc.HostCredsError) as excinfo:
        hc.render_env_fragment(credential, _PROFILE)
    message = str(excinfo.value)
    assert "AWS_SESSION" in message
    assert "AccessKeyId" in message


def test_fragment_with_an_unknown_source_raises() -> None:
    hc = _import_hostcreds()
    credential = _resolved(hc, "X", "vault", {}, "v")
    with pytest.raises(hc.HostCredsError):
        hc.render_env_fragment(credential, _PROFILE)


# ---------------------------------------------------------------------------
# render_startup_block: the text-level contract
# ---------------------------------------------------------------------------


def test_render_startup_block_is_deterministic() -> None:
    hc = _import_hostcreds()
    assert hc.render_startup_block() == hc.render_startup_block()


def test_render_startup_block_first_line_is_the_marker() -> None:
    hc = _import_hostcreds()
    block = hc.render_startup_block()
    assert block.splitlines()[0] == hc.MARKER
    assert block.count(hc.MARKER) == 1


def test_render_startup_block_contains_the_sourcing_loop_and_guards() -> None:
    hc = _import_hostcreds()
    block = hc.render_startup_block()
    # The store-directory probe is guarded by -d, the per-file loop by the
    # existence check (nullglob-safe in bash), and sourcing by || : so a
    # failing fragment cannot abort the shell or trip an inherited errexit.
    assert '[ -d "$HOME/.hostcreds" ]' in block
    assert '"$HOME"/.hostcreds/*.env' in block
    assert '[ -e "$__hostcreds_fragment" ] || continue' in block
    assert '. "$__hostcreds_fragment" || :' in block


def test_render_startup_block_prints_and_aborts_nothing_by_construction() -> None:
    hc = _import_hostcreds()
    block = hc.render_startup_block()
    assert "echo " not in block
    assert ">&2" not in block, "the block never writes to stderr itself"
    assert "set -e" not in block
    assert re.search(r"(?<![-\w])exit\b", block) is None
    assert re.search(r"(?<![-\w])return\b", block) is None


def test_render_startup_block_names_no_git_credential_source() -> None:
    """The block ships into every container and explains the fragments it sources. A
    profile's credentials come from the keychain or from an AWS session, and a git
    credential is the file the push writes for git itself, so the block says nothing of
    either `~/.git-credentials` or a git source of a fragment."""
    hc = _import_hostcreds()
    block = hc.render_startup_block()
    assert ".git-credentials" not in block
    assert "git-source" not in block
    assert "git source" not in block


def test_render_startup_block_honors_a_custom_store_dir_name() -> None:
    hc = _import_hostcreds()
    block = hc.render_startup_block(".creds-store")
    assert '[ -d "$HOME/.creds-store" ]' in block
    assert '"$HOME"/.creds-store/*.env' in block
    assert ".hostcreds" not in block


@pytest.mark.parametrize(
    "bad_name",
    ["", ".", "..", "a/b", "../evil", "a b", "a;b", ".h'x", "a$(x)"],
    ids=[
        "empty",
        "dot",
        "dotdot",
        "slash",
        "traversal",
        "space",
        "semicolon",
        "quote",
        "substitution",
    ],
)
def test_render_startup_block_rejects_unsafe_store_dir_names(bad_name: str) -> None:
    hc = _import_hostcreds()
    with pytest.raises(hc.HostCredsError) as excinfo:
        hc.render_startup_block(bad_name)
    assert repr(bad_name) in str(excinfo.value)


# ---------------------------------------------------------------------------
# End-to-end: the rendered block executed for real, HOME under tmp_path.
# ---------------------------------------------------------------------------


def _require_interpreter(interpreter: str) -> None:
    """Fail fast, with a diagnostic, if `interpreter` is not on PATH.

    The suite's fail-fast interpreter precondition check:
    `subprocess.run([interpreter, ...])` would otherwise raise a raw
    `FileNotFoundError` on a machine missing the shell, instead of failing
    with an actionable message. Not a skip: `make test` checks uv and zsh
    as prerequisites before pytest runs, so a missing interpreter is a
    real precondition failure of the test environment, not an expected
    absence, and it must be loud rather than silently shrinking the
    end-to-end matrix.
    """
    assert shutil.which(interpreter) is not None, (
        f"{interpreter!r} is not on PATH; install it (e.g. via the OS package manager "
        f"or a devcontainer feature) to run the end-to-end cases for {interpreter!r}."
    )


def _run_block(
    shell: str, block: str, home: Path, after: str = ""
) -> subprocess.CompletedProcess[str]:
    """Run `block` under `shell -c` with HOME pointed at `home`.

    A minimal environment (HOME and PATH only) keeps the run hermetic:
    the block can only reach files under `home`, and PATH is inherited
    because the expiry guard's `date` and the shells' error reporting
    need the usual coreutils. `_require_interpreter` runs first so a
    missing shell is a named precondition failure, not a raw
    `FileNotFoundError` from the spawn.
    """
    _require_interpreter(shell)
    script = block + ("\n" + after if after else "")
    env = {"HOME": str(home), "PATH": os.environ.get("PATH", "")}
    return subprocess.run(
        [shell, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )


def _store(home: Path, hc: ModuleType) -> Path:
    directory: Path = home / hc.DEFAULT_STORE_DIR_NAME
    directory.mkdir(parents=True)
    return directory


@pytest.mark.parametrize("shell", E2E_SHELLS)
def test_block_is_silent_and_successful_without_a_store_dir(
    tmp_path: Path, shell: str
) -> None:
    hc = _import_hostcreds()
    home = tmp_path / "home"
    home.mkdir()

    result = _run_block(shell, hc.render_startup_block(), home)

    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""


@pytest.mark.parametrize("shell", E2E_SHELLS)
def test_block_is_silent_with_an_empty_store_dir(tmp_path: Path, shell: str) -> None:
    """The zsh-specific reason the glob probe exists: a bare for-glob loop
    aborts zsh outright when nothing matches, so the block must stay
    silent here in both shells, not only in bash.
    """
    hc = _import_hostcreds()
    home = tmp_path / "home"
    home.mkdir()
    _store(home, hc)

    result = _run_block(shell, hc.render_startup_block(), home)

    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""


@pytest.mark.parametrize("shell", E2E_SHELLS)
def test_block_sources_a_fragment_and_exports_its_variable(
    tmp_path: Path, shell: str
) -> None:
    hc = _import_hostcreds()
    home = tmp_path / "home"
    home.mkdir()
    store = _store(home, hc)
    (store / "HC_E2E_VAR.env").write_text(
        "export HC_E2E_VAR=hello-from-fragment\n", encoding="utf-8"
    )

    result = _run_block(
        shell,
        hc.render_startup_block(),
        home,
        after='printf "VAR=[%s]\\n" "${HC_E2E_VAR:-UNSET}"',
    )

    assert result.returncode == 0, result.stderr
    assert "VAR=[hello-from-fragment]" in result.stdout


@pytest.mark.parametrize("shell", E2E_SHELLS)
def test_block_forwards_a_fragment_notice(tmp_path: Path, shell: str) -> None:
    """Fragments print their own notices; the block must not swallow them
    (only its internal glob probe is silenced).
    """
    hc = _import_hostcreds()
    home = tmp_path / "home"
    home.mkdir()
    store = _store(home, hc)
    (store / "NOTICE.env").write_text(
        "printf '%s\\n' 'notice: from-fragment' >&2\n", encoding="utf-8"
    )

    result = _run_block(shell, hc.render_startup_block(), home)

    assert result.returncode == 0
    assert "notice: from-fragment" in result.stderr


@pytest.mark.parametrize("shell", E2E_SHELLS)
def test_block_survives_a_broken_fragment_and_continues(
    tmp_path: Path, shell: str
) -> None:
    hc = _import_hostcreds()
    home = tmp_path / "home"
    home.mkdir()
    store = _store(home, hc)
    # A_BROKEN sorts before Z_GOOD, so the good fragment is only reached
    # if the loop continued past the broken one.
    (store / "A_BROKEN.env").write_text(
        "definitely_not_a_command_xyz_123\n", encoding="utf-8"
    )
    (store / "Z_GOOD.env").write_text(
        "export HC_GOOD=still-applied\n", encoding="utf-8"
    )

    result = _run_block(
        shell,
        hc.render_startup_block(),
        home,
        after='printf "GOOD=[%s]\\n" "${HC_GOOD:-UNSET}"',
    )

    assert result.returncode == 0
    assert "GOOD=[still-applied]" in result.stdout


@pytest.mark.parametrize("shell", E2E_SHELLS)
def test_block_round_trips_a_hostile_value_byte_for_byte(
    tmp_path: Path, shell: str
) -> None:
    """A rendered fragment written to the store, sourced through the block,
    sets its variable to the exact original value -- quotes, dollars,
    backslashes, newlines and all.
    """
    hc = _import_hostcreds()
    hostile = 'it\'s "double" $dollar `tick` \\slash\nnewline\ttab'
    credential = _keychain_credential(hc, "HOSTILE_VALUE", hostile)
    home = tmp_path / "home"
    home.mkdir()
    store = _store(home, hc)
    (store / "HOSTILE_VALUE.env").write_text(
        hc.render_env_fragment(credential, _PROFILE),
        encoding="utf-8",
    )

    result = _run_block(
        shell, hc.render_startup_block(), home, after='printf %s "$HOSTILE_VALUE"'
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == hostile


@pytest.mark.parametrize("shell", E2E_SHELLS)
def test_block_expired_aws_fragment_notices_and_exports_nothing(
    tmp_path: Path, shell: str
) -> None:
    hc = _import_hostcreds()
    credential = _resolved(
        hc,
        "AWS_SESSION",
        hc.SOURCE_AWS_EXPORT,
        {"profile": "default"},
        json.dumps(
            {"AccessKeyId": "AKI", "SecretAccessKey": "SK", "SessionToken": "ST"}
        ),
        expires_at="2020-06-01T12:00:00+00:00",
    )
    home = tmp_path / "home"
    home.mkdir()
    store = _store(home, hc)
    (store / "AWS_SESSION.env").write_text(
        hc.render_env_fragment(credential, _PROFILE), encoding="utf-8"
    )

    result = _run_block(
        shell,
        hc.render_startup_block(),
        home,
        after='printf "AK=[%s]\\n" "${AWS_ACCESS_KEY_ID:-UNSET}"',
    )

    assert result.returncode == 0, result.stderr
    assert "AK=[UNSET]" in result.stdout
    assert "notice: AWS_SESSION" in result.stderr
    assert "expired" in result.stderr
    assert f"make push-creds PROFILE={_PROFILE}" in result.stderr
    assert "notice:" not in result.stdout


@pytest.mark.parametrize("shell", E2E_SHELLS)
def test_block_unexpired_aws_fragment_exports_the_credentials(
    tmp_path: Path, shell: str
) -> None:
    hc = _import_hostcreds()
    secret = _seeded_value("sk")
    credential = _resolved(
        hc,
        "AWS_SESSION",
        hc.SOURCE_AWS_EXPORT,
        {"profile": "default"},
        json.dumps(
            {"AccessKeyId": "AKI", "SecretAccessKey": secret, "SessionToken": "ST"}
        ),
        expires_at="2030-06-01T12:00:00+00:00",
    )
    home = tmp_path / "home"
    home.mkdir()
    store = _store(home, hc)
    (store / "AWS_SESSION.env").write_text(
        hc.render_env_fragment(credential, _PROFILE), encoding="utf-8"
    )

    result = _run_block(
        shell,
        hc.render_startup_block(),
        home,
        after='printf "SK=[%s]\\n" "${AWS_SECRET_ACCESS_KEY:-UNSET}"',
    )

    assert result.returncode == 0, result.stderr
    assert f"SK=[{secret}]" in result.stdout


# ---------------------------------------------------------------------------
# The json and the name boundaries of the aws export session.
# ---------------------------------------------------------------------------


def test_an_aws_export_answer_that_is_not_an_object_is_refused() -> None:
    hostcreds = _import_hostcreds()

    with pytest.raises(hostcreds.ResolutionError, match="not a JSON object"):
        hostcreds._aws_export_payload(
            "a-profile", ("aws", "configure", "export-credentials"), '["a list"]'
        )


def test_the_export_name_keeps_only_variable_safe_characters() -> None:
    hostcreds = _import_hostcreds()

    name = hostcreds.aws_export_name("the profile!")

    assert name.startswith(hostcreds.AWS_EXPORT_NAME_PREFIX)
    assert re.fullmatch(r"AWS_EXPORT_[A-Z0-9_]+", name), name


def test_an_expiration_that_is_not_a_string_is_refused_at_resolution() -> None:
    """The last json boundary of the resolver: an `Expiration` field that
    parsed as JSON but holds a number is not a timestamp, so the resolution
    fails naming the field instead of carrying a value `render_env_fragment`
    would refuse later, half way through a push.
    """
    hostcreds = _import_hostcreds()
    spec = hostcreds.CredentialSpec(
        name="AWS_TYPED_EXPIRY",
        source=hostcreds.SOURCE_AWS_EXPORT,
        labels={"profile": "sandbox"},
    )
    runner = _FakeRunner()
    document = {"AccessKeyId": "AKI", "SecretAccessKey": "SK", "Expiration": 42}
    runner.queue(_ok(json.dumps(document) + "\n"))

    with pytest.raises(
        hostcreds.ResolutionError, match=r"'Expiration' field is not a string"
    ):
        hostcreds.resolve_aws_export(spec, runner)


def test_a_stored_document_that_is_not_an_object_is_refused_at_render() -> None:
    """The render-side twin of the resolver's object boundary: a store value
    that is valid JSON but a list, not an object, ends the render naming the
    refresh command, never rendering `export AWS_ACCESS_KEY_ID=` of nothing.
    """
    hostcreds = _import_hostcreds()
    spec = hostcreds.CredentialSpec(
        name="AWS_LIST_STORE",
        source=hostcreds.SOURCE_AWS_EXPORT,
        labels={"profile": "sandbox"},
    )
    credential = hostcreds.ResolvedCredential(
        spec=spec, value='["a list"]', expires_at=None
    )

    with pytest.raises(hostcreds.HostCredsError, match="not the JSON object"):
        hostcreds.render_env_fragment(credential, "a-profile")


def test_a_profile_that_is_not_an_aws_profile_name_names_no_fragment() -> None:
    """The fragment file's name is built from the profile name verbatim, so a
    name that is not an AWS profile name is refused where the name is made,
    before any path is composed from it."""
    hostcreds = _import_hostcreds()

    with pytest.raises(hostcreds.HostCredsError, match="cannot name the fragment"):
        hostcreds.aws_export_fragment_filename("not a profile!")
