"""Tests for devcontainer_config.transport_azure: the azure relay transport.

The `devcontainer_config.transport_azure` import is deferred into function
bodies (via `_import_transport_azure`), the same convention
`tests/test_transport.py` documents for its own module: a module-level
import would fail COLLECTION for the whole file instead of failing the one
test for the real reason.

The suite is hermetic in the same ways `tests/test_transport.py` is: every
`az` and `docker` command is answered by a fake runner and recorded, never
run; the relay service is a minimal RFC 6455 server this file runs on a
loopback port, so the framing, handshake and pipe behavior are exercised
against real bytes without any network; and the SIGTERM stop is a real
signal to this process, bounded by a deadline guard. The RFC vectors are
the spec's own worked examples (Section 4.2.2's accept key, Section 5.7's
masked "Hello"), so a framing regression cannot pass by accident.

Every test runs in a scratch repository with a known origin that is also the working
directory, because each `main` finds its root there and names the context after that
root's origin; the expected names come from `tests/repo_origin_support.py`, as in
`tests/test_transport.py`.

The wire-contract pins are deliberate and load-bearing: the sender URL and
the upgrade request never carry `sb-hc-id` or a query token (the
live-verified azure defect a custom sender id causes), the 401 retry
invalidates the token cache exactly once, and the
`Connected:` marker keeps the prefix `devcontainer_config.forwards` polls
for.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import importlib
import inspect
import json
import os
import selectors
import signal
import socket
import stat
import struct
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from devcontainer_config import certs, instances, repo
from devcontainer_config.hostprobe import CommandResult
from repo_origin_support import context_name, enter_origin_repo

_NAME = "azrelay"
_CONTEXT = context_name(_NAME)
_OTHER_CONTEXT = context_name("other")
_NAMESPACE = "gd-azrelay.servicebus.windows.net"
_HYBRID_CONNECTION = "gd-azrelay"
_CREDENTIAL = "test-token-value"
_OTHER_CREDENTIAL = "fresh-token-value"

# An upper-bound safety guard for the tests that wait on real threads and
# one real signal -- a bound on how long the test may take, never a
# synchronization mechanism.
_HANG_GUARD_SECONDS = 5.0


def _import_transport_azure() -> ModuleType:
    """Import devcontainer_config.transport_azure from inside a function body."""
    return importlib.import_module("devcontainer_config.transport_azure")


@pytest.fixture(autouse=True)
def _docker_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point DOCKER_CONFIG at a per-test directory.

    The address record and the certificate material live under
    `instances.certs_dir`, which honors DOCKER_CONFIG; setting it here keeps
    every test's state on `tmp_path` and away from the operator's real
    `~/.docker/certs` (the same guard `tests/test_forwards.py` installs).
    """
    docker_config = tmp_path / "docker-config"
    docker_config.mkdir()
    monkeypatch.setenv("DOCKER_CONFIG", str(docker_config))
    return docker_config


@pytest.fixture(autouse=True)
def _origin_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A scratch repository whose origin names the context prefix, made the working
    directory.

    Every `main` of the module finds its root from the working directory
    (`repo.find_root(Path.cwd())`) and derives the context name of an instance from
    that root's origin, so without this it reads the checkout the suite runs from.
    """
    return enter_origin_repo(tmp_path, monkeypatch)


def _root() -> Path:
    """The root the code under test finds from the working directory."""
    return repo.find_root(Path.cwd())


def _issue_client_material(instance: str) -> None:
    """A real CA and client certificate for `instance`, via real openssl calls.

    The same approach `tests/test_transport.py` takes: `ensure_context`'s
    expiry precondition parses a real certificate's `notAfter`, so a
    hand-written stub file would not exercise that parse at all.
    """
    paths = certs.CertPaths(instance=instance, root=instances.certs_root())
    certs.create_ca(paths)
    certs.issue_client(paths)


def _write_engine_address(instance: str) -> None:
    """The relay address record the deploy writes, with the other slices' keys present.

    The extra keys (`vm_resource_id`, `vault_name`, `resource_group`,
    `vm_name`) are part of the record contract this slice must tolerate --
    and the listener start reads `resource_group` and `vm_name` out of the
    same record.
    """
    instances.write_engine_address(
        _root(),
        instance,
        {
            "relay_namespace": _NAMESPACE,
            "hybrid_connection": _HYBRID_CONNECTION,
            "vm_resource_id": (
                "/subscriptions/s/resourceGroups/g/providers/Microsoft.Compute/virtualMachines/v"
            ),
            "vault_name": "gd-vault",
            "resource_group": "gd-rg",
            "vm_name": "gd-vm",
        },
    )


class RecordingRunner:
    """A runner double that records every command and answers from a function.

    The same shape `tests/test_transport_ssh.py` uses: the answer function
    receives the exact command tuple; anything it does not answer raises, so
    a stray or missing docker or az call fails the test instead of passing
    silently.
    """

    def __init__(self, answer: Callable[[tuple[str, ...]], CommandResult]) -> None:
        self._answer = answer
        self.commands: list[tuple[str, ...]] = []

    def __call__(
        self, command: Sequence[str], timeout_seconds: float | None
    ) -> CommandResult:
        self.commands.append(tuple(command))
        return self._answer(tuple(command))


def _ok() -> CommandResult:
    return CommandResult(exit_code=0)


def _context_inspect_command(context: str) -> tuple[str, ...]:
    return ("docker", "context", "inspect", context, "--format", "{{json .Endpoints}}")


def _no_such_context_result(context: str) -> CommandResult:
    """The real `docker context inspect <absent-name>` outcome (verified wording)."""
    return CommandResult(
        exit_code=1,
        stderr=f'context "{context}": context not found: open ~/.docker/contexts/meta: '
        "no such file or directory",
    )


def _recorded_endpoint_result(port: int) -> CommandResult:
    """The inspect answer for a context already recording `tcp://127.0.0.1:<port>`."""
    return CommandResult(
        exit_code=0, stdout=f'{{"docker": {{"Host": "tcp://127.0.0.1:{port}"}}}}'
    )


def _connect_argv(context: str) -> list[str]:
    return ["connect", "--name", _NAME, "--context", context]


# ---------------------------------------------------------------------------
# Module hygiene: no sleep-based wait anywhere, and the wire contract's
# forbidden parameters appear nowhere a sender could send them.
# ---------------------------------------------------------------------------


def test_module_imports_no_time_sleep_or_asyncio_sleep() -> None:
    transport_azure = _import_transport_azure()
    source = inspect.getsource(transport_azure)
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
        f"devcontainer_config.transport_azure calls a 'sleep' function at least once: "
        f"{sleep_calls!r}"
    )


def test_relay_endpoint_never_carries_sb_hc_id_or_a_query_token() -> None:
    """The live-verified defect: a custom sender id makes the couple uncouplable.

    The URL is composed in exactly one function, and that function carries
    only `sb-hc-action`; the token rides the request header instead.
    """
    transport_azure = _import_transport_azure()
    for action in ("connect", "listen"):
        url = transport_azure.relay_endpoint(_NAMESPACE, _HYBRID_CONNECTION, action)
        assert (
            url == f"wss://{_NAMESPACE}/$hc/{_HYBRID_CONNECTION}?sb-hc-action={action}"
        )
        assert "sb-hc-id" not in url
        assert "sb-hc-token" not in url
        assert _CREDENTIAL not in url


def test_handshake_request_carries_the_token_header_and_never_an_sb_hc_id() -> None:
    transport_azure = _import_transport_azure()
    with_token = transport_azure.build_handshake_request(
        _NAMESPACE,
        443,
        "/$hc/gd-azrelay?sb-hc-action=connect",
        "client-key",
        _CREDENTIAL,
    )
    assert with_token == (
        f"GET /$hc/gd-azrelay?sb-hc-action=connect HTTP/1.1\r\n"
        f"Host: {_NAMESPACE}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Key: client-key\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        f"ServiceBusAuthorization: {_CREDENTIAL}\r\n"
        "\r\n"
    )
    assert "sb-hc-id" not in with_token
    assert "sb-hc-token" not in with_token
    without_token = transport_azure.build_handshake_request(
        _NAMESPACE, 443, "/$hc/x", "client-key", None
    )
    assert "ServiceBusAuthorization" not in without_token
    # A non-default port lands in the Host header, where the service routes.
    with_port = transport_azure.build_handshake_request(
        "h.example", 8443, "/p", "k", None
    )
    assert "Host: h.example:8443" in with_port


# ---------------------------------------------------------------------------
# RFC 6455 vectors: the spec's own worked examples.
# ---------------------------------------------------------------------------


def test_accept_key_matches_the_rfc_6455_section_4222_example() -> None:
    transport_azure = _import_transport_azure()
    assert transport_azure.websocket_accept_key("dGhlIHNhbXBsZSBub25jZQ==") == (
        "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
    )


def test_masked_hello_frame_matches_the_rfc_6455_section_57_example() -> None:
    """The spec's masked text "Hello": header, mask, and masked payload bytes."""
    transport_azure = _import_transport_azure()
    frame = transport_azure.encode_client_frame(
        0x1, b"Hello", mask=bytes([0x37, 0xFA, 0x21, 0x3D])
    )
    assert frame == bytes.fromhex("818537fa213d7f9f4d5158")


def test_mask_payload_round_trips_and_decodes_the_rfc_example() -> None:
    transport_azure = _import_transport_azure()
    mask = bytes([0x37, 0xFA, 0x21, 0x3D])
    masked = bytes.fromhex("7f9f4d5158")
    assert transport_azure.mask_payload(masked, mask) == b"Hello"
    assert transport_azure.mask_payload(b"Hello", mask) == masked


def test_client_frames_are_always_masked_and_fragmentation_sets_the_fin_bit() -> None:
    transport_azure = _import_transport_azure()
    mask = b"\x00\x00\x00\x00"  # a zero mask leaves the payload readable in the frame
    frame = transport_azure.encode_client_frame(0x2, b"AB", mask=mask)
    assert frame[1] & 0x80, (
        "client frames must carry the mask bit (RFC 6455 Section 5.1)"
    )
    continuation = transport_azure.encode_client_frame(0x0, b"AB", fin=False, mask=mask)
    assert continuation[0] == 0x00, "a non-final frame must clear FIN"
    # A 126-byte payload switches the length to the 16-bit form.
    long_frame = transport_azure.encode_client_frame(0x2, b"x" * 126, mask=mask)
    assert struct.unpack("!H", long_frame[2:4])[0] == 126


def test_split_wss_url_rejects_non_wss_and_defaults_the_port() -> None:
    transport_azure = _import_transport_azure()
    host, port, path = transport_azure.split_wss_url(
        f"wss://{_NAMESPACE}/$hc/x?sb-hc-action=connect"
    )
    assert (host, port, path) == (_NAMESPACE, 443, "/$hc/x?sb-hc-action=connect")
    with pytest.raises(transport_azure.RelayProtocolError):
        transport_azure.split_wss_url("http://example.invalid/x")


def test_handshake_status_reads_the_three_digit_code() -> None:
    transport_azure = _import_transport_azure()
    assert transport_azure._handshake_status("HTTP/1.1 401 Unauthorized") == 401
    assert (
        transport_azure._handshake_status("HTTP/1.1 500 Internal Server Error") == 500
    )
    assert transport_azure._handshake_status("garbage") is None


# ---------------------------------------------------------------------------
# The handshake refusal diagnoses: one wording per cause.
# ---------------------------------------------------------------------------


def test_handshake_error_401_names_az_login_and_the_refresh_remedy() -> None:
    transport_azure = _import_transport_azure()
    error = transport_azure.RelayHandshakeError(
        status=401, body="Authorization failed", instance=_NAME
    )
    assert error.status == 401
    assert "az login" in str(error)
    assert f"make connect-refresh INSTANCE={_NAME}" in str(error)
    assert _CREDENTIAL not in str(error)


def test_handshake_error_404_no_listener_names_the_connect_refresh_remedy() -> None:
    """The listener is started by the daemon's recorded command, so the remedy
    is the refresh -- `connect-start` on a live daemon answers that nothing
    is to do, a dead end the message must not name."""
    transport_azure = _import_transport_azure()
    error = transport_azure.RelayHandshakeError(
        status=404,
        body="There are no listeners connected for the endpoint",
        instance=_NAME,
    )
    message = str(error)
    assert "The relay listener is not running" in message
    assert f"make connect-refresh INSTANCE={_NAME}" in message
    assert "make connect-start" not in message


def test_handshake_error_404_sender_wait_timeout_names_the_same_remedy() -> None:
    transport_azure = _import_transport_azure()
    error = transport_azure.RelayHandshakeError(
        status=404,
        body="None of the connected listeners accepted the connection within the "
        "allowed timeout",
        instance=_NAME,
    )
    assert "The relay listener is not running" in str(error)


def test_handshake_error_other_statuses_stay_generic_and_redacted() -> None:
    transport_azure = _import_transport_azure()
    # The redaction happens where the raw answer is read (the WebSocket
    # passes the body through `_redact` before raising); the test drives
    # that exact call site so the chain is the production one.
    body = transport_azure._redact(f"malformed token {_CREDENTIAL}", [_CREDENTIAL])
    error = transport_azure.RelayHandshakeError(status=500, body=body, instance=_NAME)
    message = str(error)
    assert "500" in message
    assert "az login" not in message
    assert "The relay listener is not running" not in message
    assert _CREDENTIAL not in message, "a handshake failure must never echo the token"


# ---------------------------------------------------------------------------
# The Entra token: argv, parsing, fetch, and the cache.
# ---------------------------------------------------------------------------


def test_az_token_argv_is_the_exact_vector() -> None:
    transport_azure = _import_transport_azure()
    assert transport_azure.build_az_token_argv() == [
        "az",
        "account",
        "get-access-token",
        "--resource",
        "https://relay.azure.net",
        "--output",
        "json",
    ]


def test_parse_token_expiry_accepts_epoch_and_local_string_shapes() -> None:
    transport_azure = _import_transport_azure()
    assert transport_azure.parse_token_expiry(1893456000) == 1893456000.0
    parsed = transport_azure.parse_token_expiry("2026-10-13 12:00:00.000000")
    assert isinstance(parsed, float)
    assert parsed > 0
    unusable: tuple[object, ...] = (True, None, [], "not-a-date")
    for bad in unusable:
        with pytest.raises(transport_azure.RelayConfigError):
            transport_azure.parse_token_expiry(bad)


def test_parse_token_payload_returns_the_pair_and_refuses_gaps() -> None:
    transport_azure = _import_transport_azure()
    presented, expiry = transport_azure.parse_token_payload(
        '{"accessToken": "abc", "expiresOn": 1893456000, "subscription": "s"}'
    )
    assert presented == "abc"
    assert expiry == 1893456000.0
    for bad_stdout in ('{"expiresOn": 1}', '{"accessToken": ""}', "not json", "[]"):
        with pytest.raises(transport_azure.RelayConfigError):
            transport_azure.parse_token_payload(bad_stdout)


def test_parse_token_payload_prefers_the_epoch_expires_on_field() -> None:
    """The epoch field is absolute; the deprecated string is wall-clock in the
    local zone, so when the CLI prints both, the epoch wins."""
    transport_azure = _import_transport_azure()
    token, expiry = transport_azure.parse_token_payload(
        '{"accessToken": "abc", "expires_on": 1893456000, '
        '"expiresOn": "2020-01-01 00:00:00.000000"}'
    )
    assert (token, expiry) == ("abc", 1893456000.0), (
        "the epoch expires_on must win over the deprecated local-string expiresOn"
    )
    token, expiry = transport_azure.parse_token_payload(
        '{"accessToken": "abc", "expires_on": 1893456000}'
    )
    assert (token, expiry) == ("abc", 1893456000.0)
    parsed = transport_azure.parse_token_payload(
        '{"accessToken": "abc", "expiresOn": "2026-10-13 12:00:00.000000"}'
    )
    assert parsed[0] == "abc" and parsed[1] > 0, "the string shape remains the fallback"


def test_token_fetch_is_bounded_by_azure_token_fetch_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The az token fetch carries a deadline, never an unbounded wait."""
    transport_azure = _import_transport_azure()
    monkeypatch.delenv(transport_azure.AZURE_FETCH_TIMEOUT_ENV_VAR, raising=False)
    timeouts: list[float | None] = []

    def answer(command: Sequence[str], timeout_seconds: float | None) -> CommandResult:
        del command
        timeouts.append(timeout_seconds)
        return CommandResult(
            exit_code=0, stdout='{"accessToken": "t", "expiresOn": 100}'
        )

    transport_azure.fetch_relay_token(answer)
    assert timeouts == [transport_azure._AZURE_TOKEN_FETCH_TIMEOUT_DEFAULT_SECONDS]
    monkeypatch.setenv(transport_azure.AZURE_FETCH_TIMEOUT_ENV_VAR, "7.5")
    timeouts.clear()
    transport_azure.fetch_relay_token(answer)
    assert timeouts == [7.5]


def test_a_hung_token_fetch_raises_naming_the_variable_and_the_az_login_remedy() -> (
    None
):
    """A hung az (a browser prompt nobody watches) fails this one attempt."""
    transport_azure = _import_transport_azure()

    class _Hanging:
        def __call__(
            self, command: Sequence[str], timeout_seconds: float | None
        ) -> CommandResult:
            del command
            assert timeout_seconds is not None, (
                "the fetch must never be issued unbounded"
            )
            return CommandResult(exit_code=-1, timed_out=True)

    with pytest.raises(transport_azure.RelayTransportError) as exc_info:
        transport_azure.fetch_relay_token(_Hanging())

    message = str(exc_info.value)
    assert transport_azure.AZURE_FETCH_TIMEOUT_ENV_VAR in message
    assert "az login" in message


def test_an_unusable_token_fetch_timeout_names_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    monkeypatch.setenv(transport_azure.AZURE_FETCH_TIMEOUT_ENV_VAR, "nope")

    with pytest.raises(
        transport_azure.RelayTransportError, match="AZURE_TOKEN_FETCH_TIMEOUT"
    ):
        transport_azure.fetch_relay_token(RecordingRunner(lambda _command: _ok()))


def test_a_failed_token_fetch_leaves_the_cache_retryable() -> None:
    """A timed-out fetch must neither poison the cache nor leave a stale token
    cached: the cache ends empty, so the next get() mints fresh."""
    transport_azure = _import_transport_azure()
    outcomes: list[CommandResult] = [
        CommandResult(
            exit_code=0, stdout='{"accessToken": "stale", "expiresOn": 1893456000}'
        ),
        CommandResult(exit_code=-1, timed_out=True),
        CommandResult(
            exit_code=0, stdout='{"accessToken": "fresh", "expiresOn": 1893456000}'
        ),
    ]
    fetches: list[float | None] = []

    def scripted(
        command: Sequence[str], timeout_seconds: float | None
    ) -> CommandResult:
        del command
        fetches.append(timeout_seconds)
        return outcomes.pop(0)

    now = [1000.0]
    cache = transport_azure.TokenCache(scripted, clock=lambda: now[0])
    assert cache.get() == "stale"
    now[0] = 1893456000.0  # past the refresh margin: the next get must fetch
    with pytest.raises(transport_azure.RelayTransportError) as exc_info:
        cache.get()
    assert transport_azure.AZURE_FETCH_TIMEOUT_ENV_VAR in str(exc_info.value)
    assert cache.get() == "fresh", (
        "the retry mints fresh, never re-serves the stale token"
    )
    assert len(fetches) == 3


def test_fetch_relay_token_classifies_missing_binary_and_failure() -> None:
    transport_azure = _import_transport_azure()

    def answer(command: tuple[str, ...]) -> CommandResult:
        assert command == tuple(transport_azure.build_az_token_argv())
        return CommandResult(
            exit_code=0, stdout='{"accessToken": "t", "expiresOn": 100}'
        )

    token, expiry = transport_azure.fetch_relay_token(RecordingRunner(answer))
    assert (token, expiry) == ("t", 100.0)

    class _Missing:
        def __call__(
            self, command: Sequence[str], timeout_seconds: float | None
        ) -> CommandResult:
            del command, timeout_seconds
            # The runner seam reports a missing binary as an outcome, the
            # way transport.subprocess_command_runner's FileNotFoundError
            # branch does.
            return CommandResult(exit_code=127, binary_missing=True)

    with pytest.raises(transport_azure.RelayConfigError, match="not on PATH"):
        transport_azure.fetch_relay_token(_Missing())

    def failed(command: tuple[str, ...]) -> CommandResult:
        return CommandResult(exit_code=1, stderr="ERROR: Please run az login")

    with pytest.raises(transport_azure.RelayConfigError, match="az login"):
        transport_azure.fetch_relay_token(RecordingRunner(failed))


class _TokenRunner:
    """Records fetch attempts and answers a fresh token each time."""

    def __init__(self) -> None:
        self.fetches = 0

    def __call__(
        self, command: Sequence[str], timeout_seconds: float | None
    ) -> CommandResult:
        self.fetches += 1
        return CommandResult(
            exit_code=0,
            stdout=(
                f'{{"accessToken": "token-{self.fetches}", "expiresOn": 1893456000}}'
            ),
        )


def test_token_cache_honors_the_refresh_margin_and_invalidate() -> None:
    transport_azure = _import_transport_azure()
    runner = _TokenRunner()
    now = [1000.0]
    cache = transport_azure.TokenCache(
        runner, refresh_margin_seconds=300.0, clock=lambda: now[0]
    )
    # A far-from-expiry token is reused; the margin boundary refetches.
    assert cache.get() == "token-1"
    now[0] = 1893456000.0 - 301.0  # one second more than the margin: still cached
    assert cache.get() == "token-1"
    assert runner.fetches == 1
    now[0] = 1893456000.0 - 300.0  # exactly the margin is not MORE than it: refetch
    assert cache.get() == "token-2"
    assert runner.fetches == 2
    cache.invalidate()
    assert cache.get() == "token-3"
    assert runner.fetches == 3


def test_token_cache_refetches_when_the_record_carries_no_usable_expiry() -> None:
    transport_azure = _import_transport_azure()

    class _BadExpiry:
        def __call__(
            self, command: Sequence[str], timeout_seconds: float | None
        ) -> CommandResult:
            return CommandResult(exit_code=0, stdout='{"accessToken": "t"}')

    cache = transport_azure.TokenCache(_BadExpiry(), clock=lambda: 0.0)
    with pytest.raises(transport_azure.RelayConfigError):
        cache.get()


# ---------------------------------------------------------------------------
# The relay address record: the two keys, the tolerated extras, the remedy.
# ---------------------------------------------------------------------------


def test_relay_values_reads_the_pair_and_tolerates_other_slices_keys() -> None:
    transport_azure = _import_transport_azure()
    namespace, hybrid_connection = transport_azure.relay_values(
        {
            "relay_namespace": _NAMESPACE,
            "hybrid_connection": _HYBRID_CONNECTION,
            "vm_resource_id": "/subscriptions/s/.../v",
            "vault_name": "v",
            "resource_group": "rg",
        },
        instance=_NAME,
    )
    assert (namespace, hybrid_connection) == (_NAMESPACE, _HYBRID_CONNECTION)


def test_relay_values_refuses_missing_keys_naming_the_deploy_remedy() -> None:
    transport_azure = _import_transport_azure()
    with pytest.raises(transport_azure.RelayConfigError) as exc_info:
        transport_azure.relay_values({"vault_name": "v"}, instance=_NAME)
    message = str(exc_info.value)
    assert "relay_namespace" in message
    assert f"make instance-deploy INSTANCE={_NAME}" in message


@pytest.mark.parametrize(
    ("namespace",),
    [
        ("https://evil.example",),
        ("a/b",),
        ("gd-x.servicebus.windows.net?sb-hc-token=x",),
        ("gd-x.servicebus.windows.net#frag",),
        ("GD-X.servicebus.windows.net",),
        ("gd x",),
        ("gd-x.evil.example",),
    ],
)
def test_relay_values_refuses_a_namespace_outside_the_strict_shape(
    namespace: str,
) -> None:
    """A scheme, path, query, fragment, uppercase or foreign host in the
    namespace could aim the token-bearing dial somewhere else."""
    transport_azure = _import_transport_azure()
    with pytest.raises(transport_azure.RelayConfigError) as exc_info:
        transport_azure.relay_values(
            {"relay_namespace": namespace, "hybrid_connection": _HYBRID_CONNECTION},
            instance=_NAME,
        )
    message = str(exc_info.value)
    assert "relay_namespace" in message
    assert namespace in message
    assert "engine-address.json" in message
    assert f"make instance-deploy INSTANCE={_NAME}" in message


@pytest.mark.parametrize(
    ("hybrid_connection",),
    [
        ("gd;x",),
        ("gd$x",),
        ("gd`x",),
        ("gd x",),
        ("gd/x",),
        ("gd?x",),
        ("a" * 65,),
    ],
)
def test_relay_values_refuses_a_hybrid_connection_outside_the_strict_shape(
    hybrid_connection: str,
) -> None:
    """The name is composed into the dial URL unchecked-free: shell
    metacharacters, separators and over-length names are refused."""
    transport_azure = _import_transport_azure()
    with pytest.raises(transport_azure.RelayConfigError) as exc_info:
        transport_azure.relay_values(
            {"relay_namespace": _NAMESPACE, "hybrid_connection": hybrid_connection},
            instance=_NAME,
        )
    message = str(exc_info.value)
    assert "hybrid_connection" in message
    assert "engine-address.json" in message
    assert f"make instance-deploy INSTANCE={_NAME}" in message


@pytest.mark.parametrize("namespace", [_NAMESPACE, "gd-azrelay"])
@pytest.mark.parametrize("hybrid_connection", [_HYBRID_CONNECTION, "gd0"])
def test_relay_values_accepts_the_strict_good_forms(
    namespace: str, hybrid_connection: str
) -> None:
    """The deploy's FQDN form and the bare label both pass, as does the
    `gd-<instance>` hybrid-connection shape."""
    transport_azure = _import_transport_azure()
    assert transport_azure.relay_values(
        {"relay_namespace": namespace, "hybrid_connection": hybrid_connection},
        instance=_NAME,
    ) == (namespace, hybrid_connection)


def test_a_vault_uri_outside_the_strict_shape_is_refused() -> None:
    """The vault URI is composed into shell the VM's root runs, so anything
    but the standard Key Vault REST host is refused, naming the field and
    the record file."""
    transport_azure = _import_transport_azure()
    for bad in (
        "http://gd-vault.vault.azure.net",
        "https://gd-vault.vault.azure.net/secrets/x",
        "https://gd-vault.vault.azure.net?x=1",
        "https://evil.example",
        "https://gd_vault.vault.azure.net",
    ):
        with pytest.raises(transport_azure.RelayConfigError) as exc_info:
            transport_azure.vault_url({"vault_uri": bad}, instance=_NAME)
        message = str(exc_info.value)
        assert "vault_uri" in message
        assert bad in message
        assert "engine-address.json" in message
        assert f"make instance-deploy INSTANCE={_NAME}" in message
    for good in (
        "https://gd-vault.vault.azure.net",
        "https://gd-vault.vault.azure.net/",
    ):
        assert transport_azure.vault_url({"vault_uri": good}, instance=_NAME) == (
            "https://gd-vault.vault.azure.net"
        )


def test_load_relay_address_missing_file_carries_the_built_in_remedy() -> None:
    transport_azure = _import_transport_azure()
    with pytest.raises(transport_azure.RelayConfigError) as exc_info:
        transport_azure.load_relay_address(_NAME)
    message = str(exc_info.value)
    assert f"make instance-deploy INSTANCE={_NAME}" in message
    assert "engine-address.json" in message


# ---------------------------------------------------------------------------
# open_relay_sender: the one-retry 401 discipline.
# ---------------------------------------------------------------------------


class _RefusingWebSocket:
    """A RelayWebSocket double that refuses with a status, then optionally succeeds.

    The statuses are consumed one per construction, so the tests script the
    exact refusal-then-succeed sequence the 401 retry discipline produces;
    tokens are recorded at the moment the module passes them in.
    """

    def __init__(
        self,
        transport_azure: ModuleType,
        statuses: list[int | None],
        tokens_seen: list[str],
    ) -> None:
        self._transport_azure = transport_azure
        self._statuses = list(statuses)
        self._tokens_seen = tokens_seen

    def __call__(
        self,
        url: str,
        token: str | None,
        *,
        timeout_seconds: float,
        dial: object = None,
    ) -> object:
        del url, timeout_seconds, dial
        self._tokens_seen.append(token or "")
        status = self._statuses.pop(0)
        if status is not None:
            # The body is the service's real no-listener 404 text, the one
            # the classification keys on.
            raise self._transport_azure._HandshakeRefusal(
                status=status, body="There are no listeners connected for the endpoint"
            )
        return object()


def _swap_websocket(
    monkeypatch: pytest.MonkeyPatch, transport_azure: ModuleType, double: object
) -> None:
    """Replace the module's RelayWebSocket with `double`, restoring it afterwards."""
    monkeypatch.setattr(transport_azure, "RelayWebSocket", double)


def test_open_relay_sender_retries_once_with_a_fresh_token_on_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    runner = _TokenRunner()
    tokens_seen: list[str] = []
    _swap_websocket(
        monkeypatch,
        transport_azure,
        _RefusingWebSocket(transport_azure, [401, None], tokens_seen),
    )
    websocket = transport_azure.open_relay_sender(
        transport_azure.TokenCache(runner, clock=lambda: 0.0),
        namespace=_NAMESPACE,
        hybrid_connection=_HYBRID_CONNECTION,
        instance=_NAME,
        timeout_seconds=1.0,
    )
    assert websocket is not None
    assert tokens_seen == ["token-1", "token-2"], (
        "the 401 must invalidate the cache so the retry presents a fresh token"
    )
    assert runner.fetches == 2


def test_open_relay_sender_never_retries_a_non_401_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    runner = _TokenRunner()
    tokens_seen: list[str] = []
    _swap_websocket(
        monkeypatch,
        transport_azure,
        _RefusingWebSocket(transport_azure, [404], tokens_seen),
    )
    with pytest.raises(transport_azure.RelayHandshakeError) as exc_info:
        transport_azure.open_relay_sender(
            transport_azure.TokenCache(runner, clock=lambda: 0.0),
            namespace=_NAMESPACE,
            hybrid_connection=_HYBRID_CONNECTION,
            instance=_NAME,
            timeout_seconds=1.0,
        )
    assert exc_info.value.status == 404
    assert tokens_seen == ["token-1"], "only a 401 earns a retry"
    assert runner.fetches == 1


def test_open_relay_sender_diagnoses_the_refusal_naming_the_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    _swap_websocket(
        monkeypatch, transport_azure, _RefusingWebSocket(transport_azure, [404], [])
    )
    with pytest.raises(transport_azure.RelayHandshakeError) as exc_info:
        transport_azure.open_relay_sender(
            transport_azure.TokenCache(_TokenRunner(), clock=lambda: 0.0),
            namespace=_NAMESPACE,
            hybrid_connection=_HYBRID_CONNECTION,
            instance=_NAME,
            timeout_seconds=1.0,
        )
    assert f"make connect-refresh INSTANCE={_NAME}" in str(exc_info.value)


def test_the_sender_factory_opens_a_fresh_sender_per_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The accept loop's factory dials once per call: one token cache, fresh budget.

    The factory is the one piece of the dial path no bridge test reaches:
    the loopback drives hand `serve_until_stopped` a test double, and the
    connect and verify handlers only construct the factory, never invoke
    what it returns. This drive invokes the production factory's returned
    callable with the dial mocked, so the closure runs by construction
    instead of by the verify tests' port probe racing the acceptor's close
    -- the race whose loss cost the shard-combined coverage the line.
    """
    transport_azure = _import_transport_azure()
    dials: list[dict[str, object]] = []
    sentinels: list[object] = []

    def fake_open_relay_sender(
        token_cache: object,
        *,
        namespace: str,
        hybrid_connection: str,
        instance: str,
        timeout_seconds: float,
    ) -> object:
        dials.append(
            {
                "cache": token_cache,
                "namespace": namespace,
                "hybrid_connection": hybrid_connection,
                "instance": instance,
                "timeout_seconds": timeout_seconds,
            }
        )
        sentinel: object = object()
        sentinels.append(sentinel)
        return sentinel

    monkeypatch.setattr(transport_azure, "open_relay_sender", fake_open_relay_sender)

    def unexpected(command: tuple[str, ...]) -> CommandResult:
        raise AssertionError(f"unexpected command: {command}")

    runner = RecordingRunner(unexpected)
    opener = transport_azure._sender_opener(
        runner,
        namespace=_NAMESPACE,
        hybrid_connection=_HYBRID_CONNECTION,
        instance=_NAME,
    )
    monkeypatch.setenv("RELAY_DIAL_TIMEOUT", "7")
    first = opener()
    monkeypatch.setenv("RELAY_DIAL_TIMEOUT", "9")
    second = opener()

    assert first is sentinels[0] and second is sentinels[1], (
        "each call passes its own dialed sender through"
    )
    assert len(dials) == 2, "one dial per call, exactly"
    assert dials[0]["cache"] is dials[1]["cache"], (
        "the calls share the factory's one token cache"
    )
    for dial in dials:
        assert dial["namespace"] == _NAMESPACE
        assert dial["hybrid_connection"] == _HYBRID_CONNECTION
        assert dial["instance"] == _NAME
    assert [d["timeout_seconds"] for d in dials] == [7.0, 9.0], (
        "the dial budget is read fresh per dial, never once at factory time"
    )
    assert runner.commands == [], (
        "the factory itself runs no command: a token is minted inside the dial, "
        "which the mock replaced"
    )


# ---------------------------------------------------------------------------
# A minimal RFC 6455 server for loopback tests: the relay service stand-in.
# ---------------------------------------------------------------------------


class _TestRelayServer:
    """Serves relay WebSocket connections on loopback, echoing binary frames.

    Deliberately minimal: it performs the server side of the upgrade
    (reading masked client frames, sending unmasked server frames, per
    RFC 6455), records the handshake heads it received, and can inject a
    ping and a fragmented message into the stream. Every client frame is
    checked for the mask bit, because an unmasked client frame is a
    protocol violation the service would refuse.
    """

    def __init__(self) -> None:
        self.handshake_heads: list[str] = []
        self.lock = threading.Lock()
        self.sockets: list[socket.socket] = []
        self.acceptor = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.acceptor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.acceptor.bind(("127.0.0.1", 0))
        self.acceptor.listen(4)
        self.port = int(self.acceptor.getsockname()[1])
        self.thread = threading.Thread(target=self._accept_forever, daemon=True)

    def start(self) -> int:
        self.thread.start()
        return self.port

    def _accept_forever(self) -> None:
        while True:
            try:
                conn, _ = self.acceptor.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _read_exact(self, conn: socket.socket, count: int, buffer: bytearray) -> bytes:
        while len(buffer) < count:
            chunk = conn.recv(65536)
            if not chunk:
                raise ConnectionError("test server: client closed")
            buffer.extend(chunk)
        out = bytes(buffer[:count])
        del buffer[:count]
        return out

    def _serve(self, conn: socket.socket) -> None:
        buffer = bytearray()
        try:
            while b"\r\n\r\n" not in buffer:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buffer.extend(chunk)
            head, _, rest = bytes(buffer).partition(b"\r\n\r\n")
            text_head = head.decode("ascii", errors="replace")
            with self.lock:
                self.handshake_heads.append(text_head)
            assert "sb-hc-id" not in text_head, (
                "the client sent a custom sender id: the couple would be uncouplable"
            )
            key_line = next(
                line
                for line in text_head.split("\r\n")
                if line.startswith("Sec-WebSocket-Key: ")
            )
            client_key = key_line.split(": ", 1)[1]
            accept = base64.b64encode(
                hashlib.sha1(
                    (client_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode(
                        "ascii"
                    ),
                    usedforsecurity=False,
                ).digest()
            ).decode("ascii")
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n"
                    "\r\n"
                ).encode("ascii")
            )
            with self.lock:
                self.sockets.append(conn)
            buffer = bytearray(rest)
            while True:
                first, second = self._read_exact(conn, 2, buffer)
                assert second & 0x80, (
                    "client frames must be masked (RFC 6455 Section 5.1)"
                )
                opcode = first & 0x0F
                length = second & 0x7F
                if length == 126:
                    (length,) = struct.unpack("!H", self._read_exact(conn, 2, buffer))
                elif length == 127:
                    (length,) = struct.unpack("!Q", self._read_exact(conn, 8, buffer))
                mask = self._read_exact(conn, 4, buffer)
                payload = self._read_exact(conn, length, buffer) if length else b""
                payload = bytes(
                    byte ^ mask[index % 4] for index, byte in enumerate(payload)
                )
                if opcode == 0x8:  # close: answer and end this connection
                    conn.sendall(
                        struct.pack("!BB", 0x88, 0x02) + struct.pack("!H", 1000)
                    )
                    return
                if opcode in (0x2, 0x1):  # echo the message back, unmasked
                    self._send_frame(conn, opcode, payload)
        except (OSError, AssertionError, ConnectionError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _send_frame(
        self, conn: socket.socket, opcode: int, payload: bytes, *, fin: bool = True
    ) -> None:
        first = (0x80 if fin else 0x00) | opcode
        length = len(payload)
        if length <= 125:
            header = struct.pack("!BB", first, length)
        elif length <= 0xFFFF:
            header = struct.pack("!BBH", first, 126, length)
        else:
            header = struct.pack("!BBQ", first, 127, length)
        conn.sendall(header + payload)

    def send_ping(self, payload: bytes = b"keepalive") -> None:
        with self.lock:
            sockets = list(self.sockets)
        for conn in sockets:
            try:
                self._send_frame(conn, 0x9, payload)
            except OSError:
                pass

    def send_fragmented(self, payload: bytes, chunk_size: int = 3) -> None:
        """One message split across a non-final frame and a continuation.

        The server side of the fragmentation the client's `recv_message`
        must aggregate into one complete message.
        """
        with self.lock:
            sockets = list(self.sockets)
        for conn in sockets:
            try:
                self._send_frame(conn, 0x2, payload[:chunk_size], fin=False)
                self._send_frame(conn, 0x0, payload[chunk_size:], fin=True)
            except OSError:
                pass

    def close(self) -> None:
        try:
            self.acceptor.close()
        except OSError:
            pass


def _plain_dial(host: str, port: int, timeout_seconds: float) -> socket.socket:
    """The test dial: a plain loopback socket, no TLS, to the test relay server."""
    return socket.create_connection((host, port), timeout=timeout_seconds)


def _loopback_sender_opener(
    transport_azure: ModuleType, relay_port: int, token: str = _CREDENTIAL
) -> Callable[[], object]:
    """A sender opener against the loopback test server, for the bridge tests."""

    def open_one() -> object:
        return transport_azure.RelayWebSocket(
            f"wss://127.0.0.1:{relay_port}/$hc/{_HYBRID_CONNECTION}?sb-hc-action=connect",
            token,
            timeout_seconds=_HANG_GUARD_SECONDS,
            dial=_plain_dial,
        )

    return open_one


# ---------------------------------------------------------------------------
# The WebSocket client against the loopback server: echo, ping, close.
# ---------------------------------------------------------------------------


def test_relay_websocket_echoes_binary_and_answers_pings_over_loopback() -> None:
    transport_azure = _import_transport_azure()
    server = _TestRelayServer()
    port = server.start()
    try:
        websocket = transport_azure.RelayWebSocket(
            f"wss://127.0.0.1:{port}/$hc/x?sb-hc-action=connect",
            _CREDENTIAL,
            timeout_seconds=_HANG_GUARD_SECONDS,
            dial=_plain_dial,
        )
        websocket.send_frame(0x2, b"round-trip")
        opcode, payload = websocket.recv_message()
        assert (opcode, payload) == (0x2, b"round-trip")
        server.send_ping(b"ping-body")
        # The next message the client sees is the echo of a fresh send: the
        # ping was answered with a pong inside recv_message, never surfaced.
        websocket.send_frame(0x2, b"after-ping")
        _, payload = websocket.recv_message()
        assert payload == b"after-ping"
        heads = server.handshake_heads
        assert len(heads) == 1
        assert f"ServiceBusAuthorization: {_CREDENTIAL}" in heads[0]
        websocket.send_close()
        assert websocket.recv_message() is None, (
            "a peer close reads as None, not an error"
        )
    finally:
        server.close()


def test_relay_websocket_aggregates_fragmented_messages() -> None:
    transport_azure = _import_transport_azure()
    server = _TestRelayServer()
    port = server.start()
    try:
        websocket = transport_azure.RelayWebSocket(
            f"wss://127.0.0.1:{port}/$hc/x",
            None,
            timeout_seconds=_HANG_GUARD_SECONDS,
            dial=_plain_dial,
        )
        # One round trip first, so the server has registered the connection
        # before its fragmented send races this thread.
        websocket.send_frame(0x2, b"sync")
        _, payload = websocket.recv_message()
        assert payload == b"sync"
        server.send_fragmented(b"frag-ment")
        opcode, payload = websocket.recv_message()
        assert (opcode, payload) == (0x2, b"frag-ment"), (
            "a fragmented message must arrive as one complete aggregation"
        )
    finally:
        server.close()


def test_a_frame_declaring_more_than_the_ceiling_is_refused_before_its_payload() -> (
    None
):
    """A crafted oversized 64-bit length header fails this one read, naming
    the declared size and the ceiling, without any payload being buffered."""
    transport_azure = _import_transport_azure()
    assert transport_azure._MAX_FRAME_BYTES == 16 * 1024 * 1024
    local, remote = socket.socketpair()
    # Bypass the handshake: recv_frame reads only through _socket and _buffer.
    websocket = object.__new__(transport_azure.RelayWebSocket)
    websocket._socket = local
    websocket._buffer = bytearray()
    declared = 17 * 1024 * 1024
    try:
        remote.sendall(struct.pack("!BB", 0x82, 127) + struct.pack("!Q", declared))
        with pytest.raises(transport_azure.RelayProtocolError) as exc_info:
            websocket.recv_frame()
        message = str(exc_info.value)
        assert str(declared) in message
        assert str(transport_azure._MAX_FRAME_BYTES) in message
    finally:
        local.close()
        remote.close()


# ---------------------------------------------------------------------------
# The bridge and the accept loop: per-connection isolation over loopback.
# ---------------------------------------------------------------------------


def _kill_after(event: threading.Event) -> None:
    """SIGTERM this process once `event` fires; the clean-stop signal for the loop."""
    if not event.wait(_HANG_GUARD_SECONDS):
        return
    os.kill(os.getpid(), signal.SIGTERM)


def _wait_until(
    condition: Callable[[], bool], deadline_seconds: float, what: str
) -> None:
    """Poll `condition` until it holds or the deadline passes, then fail naming `what`.

    Paced by a bounded selector wait -- a real I/O-readiness wait with
    nothing registered, the same primitive `transport_ssh._pace` uses --
    never a sleep.
    """
    deadline = time.monotonic() + deadline_seconds
    while True:
        if condition():
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"timed out waiting for {what}")
        selector = selectors.DefaultSelector()
        try:
            selector.select(timeout=min(remaining, 0.05))
        finally:
            selector.close()


def test_accept_loop_bridges_a_real_loopback_connection_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One coupled pipe, proven with bytes: CLI socket -> relay -> back."""
    transport_azure = _import_transport_azure()
    monkeypatch.setenv("RELAY_DIAL_TIMEOUT", str(_HANG_GUARD_SECONDS))
    server = _TestRelayServer()
    relay_port = server.start()
    acceptor = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    acceptor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    acceptor.bind(("127.0.0.1", 0))
    acceptor.listen(4)
    bridge_port = int(acceptor.getsockname()[1])
    registry = transport_azure._BridgeRegistry()
    echo_done = threading.Event()
    client_result: list[bytes] = []

    def client_work() -> None:
        try:
            client = socket.create_connection(
                ("127.0.0.1", bridge_port), timeout=_HANG_GUARD_SECONDS
            )
            try:
                client.sendall(b"hello-relay")
                client_result.append(client.recv(65536))
            finally:
                client.close()
        except OSError:
            pass
        finally:
            echo_done.set()

    threading.Thread(target=client_work, daemon=True).start()
    threading.Thread(target=_kill_after, args=(echo_done,), daemon=True).start()
    try:
        transport_azure.serve_until_stopped(
            acceptor,
            sender_opener=_loopback_sender_opener(transport_azure, relay_port),
            registry=registry,
            namespace=_NAMESPACE,
        )
    finally:
        acceptor.close()
        server.close()
    assert echo_done.is_set(), "the client never completed its round trip"
    assert client_result == [b"hello-relay"]
    registry.close_all()


def test_accept_loop_survives_a_failing_sender_and_keeps_serving(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One connection's refusal is logged and closed; the daemon keeps serving."""
    transport_azure = _import_transport_azure()
    monkeypatch.setenv("RELAY_DIAL_TIMEOUT", str(_HANG_GUARD_SECONDS))

    def failing_opener() -> object:
        raise transport_azure.RelayHandshakeError(
            status=404,
            body="There are no listeners connected for the endpoint",
            instance=_NAME,
        )

    acceptor = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    acceptor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    acceptor.bind(("127.0.0.1", 0))
    acceptor.listen(4)
    bridge_port = int(acceptor.getsockname()[1])
    registry = transport_azure._BridgeRegistry()
    second_connection_closed = threading.Event()

    def client_work() -> None:
        for _ in range(2):
            try:
                with socket.create_connection(
                    ("127.0.0.1", bridge_port), timeout=_HANG_GUARD_SECONDS
                ) as client:
                    # The bridge closed the socket after the refusal: the
                    # read answers EOF rather than hanging forever.
                    client.settimeout(_HANG_GUARD_SECONDS)
                    client.recv(1)
            except OSError:
                break
        second_connection_closed.set()

    threading.Thread(target=client_work, daemon=True).start()
    threading.Thread(
        target=_kill_after, args=(second_connection_closed,), daemon=True
    ).start()
    try:
        transport_azure.serve_until_stopped(
            acceptor,
            sender_opener=failing_opener,
            registry=registry,
            namespace=_NAMESPACE,
        )
    finally:
        acceptor.close()
    assert second_connection_closed.is_set(), "the loop stopped serving after a refusal"
    captured = capsys.readouterr()
    assert "relay: a connection through" in captured.err
    registry.close_all()


# ---------------------------------------------------------------------------
# The half-close contract: stdin's EOF must not kill stdout (`docker exec
# -i`). The EOF crosses the relay as ONE empty-payload binary frame -- never
# a close frame -- the receiver half-closes its TCP write side, and the pipe
# is torn down only when both directions have ended, a close frame arrives,
# or a socket error kills it.
# ---------------------------------------------------------------------------


class _FakeBridgeWebSocket:
    """A RelayWebSocket double: scripted incoming messages, recorded frames."""

    def __init__(self, messages: list[tuple[int, bytes] | None]) -> None:
        self._messages = list(messages)
        self.frames: list[tuple[int, bytes]] = []
        self.close_calls = 0

    def recv_message(self) -> tuple[int, bytes] | None:
        if not self._messages:
            raise AssertionError("the bridge read past the scripted messages")
        return self._messages.pop(0)

    def send_frame(self, opcode: int, payload: bytes, *, fin: bool = True) -> None:
        del fin
        self.frames.append((opcode, payload))

    def send_close(self, code: int = 1000) -> None:
        self.frames.append((0x8, struct.pack("!H", code)))

    def close(self) -> None:
        self.close_calls += 1


class _EOFNotingBridgeWebSocket(_FakeBridgeWebSocket):
    """A double that plays the pump's own EOF forward before the sentinel read.

    The loop's both-directions arm needs the TCP direction's EOF to have
    landed by the time the peer's empty binary sentinel reaches the loop.
    The real pump signals it from another thread, so whether it wins that
    race is scheduling -- the seam where a coverage run's union lost the
    arm while each side's own run had hit it. Here the same thread takes
    its turns in order: the second read forwards the EOF first and then
    returns the sentinel, so the arm is reached with no interleaving in it.
    """

    def __init__(self, messages: list[tuple[int, bytes] | None], registry: Any) -> None:
        super().__init__(messages)
        self._registry = registry
        self.read_calls = 0

    def recv_message(self) -> tuple[int, bytes] | None:
        self.read_calls += 1
        if self.read_calls == 2:
            # One bridge in the set: bridge_connection added it before the
            # loop's first read. The registry has no public read, and this
            # file's pins reach the module's internals by name throughout.
            bridge = next(iter(self._registry._bridges))
            bridge.forward_tcp_eof()
        return super().recv_message()


def test_pump_forwards_tcp_eof_as_one_empty_frame_and_keeps_the_pipe_alive() -> None:
    """The client's stdin ending sends exactly one sentinel and ends the pump
    thread -- never a close frame, never a shutdown of the loopback socket,
    whose read side is the stdout the CLI still reads."""
    transport_azure = _import_transport_azure()
    local, remote = socket.socketpair()
    websocket = _FakeBridgeWebSocket([])
    bridge = transport_azure._Bridge(local, websocket)
    pump = threading.Thread(
        target=transport_azure._pump_tcp_to_websocket,
        args=(bridge, local, websocket),
        daemon=True,
    )
    try:
        pump.start()
        remote.shutdown(socket.SHUT_WR)  # the client's stdin reaches EOF
        _wait_until(
            lambda: bool(websocket.frames), _HANG_GUARD_SECONDS, "the EOF sentinel"
        )
        _wait_until(lambda: not pump.is_alive(), _HANG_GUARD_SECONDS, "the pump ending")
        assert websocket.frames == [(0x2, b"")], (
            "exactly one empty-payload binary frame, never a close frame"
        )
        assert websocket.close_calls == 0, "a stdin EOF must not end the websocket"
        remote.settimeout(0.2)
        try:
            chunk = remote.recv(1)
        except TimeoutError:
            chunk = None
        assert chunk is None or chunk, (
            "the loopback write half must stay open for the stdout direction"
        )
    finally:
        local.close()
        remote.close()


def test_the_sentinel_and_shutdown_are_guarded_to_one_per_direction() -> None:
    transport_azure = _import_transport_azure()
    local, remote = socket.socketpair()
    websocket = _FakeBridgeWebSocket([])
    bridge = transport_azure._Bridge(local, websocket)
    try:
        assert bridge.note_peer_eof() is False, (
            "one direction's EOF alone keeps the pipe open"
        )
        bridge.forward_tcp_eof()
        bridge.forward_tcp_eof()
        assert websocket.frames == [(0x2, b"")], "at most one sentinel per direction"
        bridge.shut_tcp_write()
        bridge.shut_tcp_write()
        assert bridge.note_peer_eof() is True, (
            "both directions having ended is what finishes the pipe"
        )
        assert remote.recv(1) == b"", "the write half is shut exactly once"
    finally:
        local.close()
        remote.close()


def test_bridge_half_closes_the_client_when_the_peer_sends_the_sentinel() -> None:
    """An empty-payload binary frame from the peer becomes EOF toward the
    local docker CLI, while the bridge keeps reading until the close."""
    transport_azure = _import_transport_azure()
    local, remote = socket.socketpair()
    websocket = _FakeBridgeWebSocket(
        [
            (transport_azure._OP_BINARY, b"stdout-payload"),
            (transport_azure._OP_BINARY, b""),
            None,
        ]
    )
    try:
        transport_azure.bridge_connection(
            local,
            sender_opener=lambda: websocket,
            registry=transport_azure._BridgeRegistry(),
            namespace=_NAMESPACE,
        )
        remote.settimeout(_HANG_GUARD_SECONDS)
        assert remote.recv(65536) == b"stdout-payload"
        assert remote.recv(1) == b"", "the sentinel half-closes the client's write side"
        assert websocket.close_calls == 1, "the later peer close tears the pipe down"
    finally:
        local.close()
        remote.close()


def test_the_peer_sentinel_breaks_the_loop_once_both_directions_have_ended() -> None:
    """Both directions having ended is the pipe's end: the loop breaks, and the
    finally's removal and `finish` tear the bridge down.

    The break under the both-EOF arm was the union-coverage gap on the
    merged tree: each side's suite reached it only through a
    thread-scheduling interleaving the other side's run did not reproduce.
    This drive takes the same thread's turns in order -- the second read
    forwards the local EOF, then hands the peer's empty binary sentinel to
    the loop -- so `note_peer_eof` answers True and the break is taken,
    with no scheduling in it.
    """
    transport_azure = _import_transport_azure()
    local, remote = socket.socketpair()
    registry = transport_azure._BridgeRegistry()
    websocket = _EOFNotingBridgeWebSocket(
        [
            (transport_azure._OP_BINARY, b"stdout-tail"),
            (transport_azure._OP_BINARY, b""),
        ],
        registry,
    )
    try:
        transport_azure.bridge_connection(
            local,
            sender_opener=lambda: websocket,
            registry=registry,
            namespace=_NAMESPACE,
        )
        remote.settimeout(_HANG_GUARD_SECONDS)
        assert remote.recv(65536) == b"stdout-tail", (
            "the payload crossed the bridge before the sentinel"
        )
        assert remote.recv(1) == b"", (
            "the sentinel half-closed the loopback write side toward the CLI"
        )
        assert websocket.read_calls == 2, (
            "the loop broke on the both-EOF sentinel and read no further message"
        )
        assert websocket.frames == [
            (transport_azure._OP_BINARY, b""),
            (0x8, struct.pack("!H", transport_azure._CLOSE_NORMAL)),
        ], (
            "the local EOF went out as exactly one empty binary sentinel, and "
            "the close frame is the finish the finally ran; the peer's payload "
            "went to the loopback socket, never back as a frame"
        )
        assert websocket.close_calls == 1, (
            "the break ends the pipe through the finally's finish"
        )
        assert registry._bridges == set(), (
            "the finally removed the bridge from the registry"
        )
    finally:
        local.close()
        remote.close()


class _ScriptedRelayPeer:
    """One relay-service stand-in for a single scripted connection.

    Completes the upgrade handshake, records every client frame it receives
    (setting `sentinel_seen` on the empty-payload binary one), and lets the
    test drive server frames -- stdout payloads and a final close -- through
    the same socket.
    """

    def __init__(self) -> None:
        self.acceptor = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.acceptor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.acceptor.bind(("127.0.0.1", 0))
        self.acceptor.listen(1)
        self.port = int(self.acceptor.getsockname()[1])
        self.sentinel_seen = threading.Event()
        self.frames: list[tuple[int, bytes]] = []
        self._conn: socket.socket | None = None
        self._buffer = bytearray()
        self.thread = threading.Thread(target=self._serve_one, daemon=True)

    def start(self) -> int:
        self.thread.start()
        return self.port

    def _read_exact(self, count: int) -> bytes:
        conn = self._conn
        assert conn is not None
        while len(self._buffer) < count:
            chunk = conn.recv(65536)
            if not chunk:
                raise ConnectionError("test peer: client closed")
            self._buffer.extend(chunk)
        out = bytes(self._buffer[:count])
        del self._buffer[:count]
        return out

    def _serve_one(self) -> None:
        try:
            conn, _ = self.acceptor.accept()
            self._conn = conn
            buffer = bytearray()
            while b"\r\n\r\n" not in buffer:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buffer.extend(chunk)
            head, _, rest = bytes(buffer).partition(b"\r\n\r\n")
            key_line = next(
                line
                for line in head.decode("ascii", errors="replace").split("\r\n")
                if line.startswith("Sec-WebSocket-Key: ")
            )
            client_key = key_line.split(": ", 1)[1]
            accept = base64.b64encode(
                hashlib.sha1(
                    (client_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode(
                        "ascii"
                    ),
                    usedforsecurity=False,
                ).digest()
            ).decode("ascii")
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n"
                    "\r\n"
                ).encode("ascii")
            )
            self._buffer = bytearray(rest)
            while True:
                first, second = self._read_exact(2)
                opcode = first & 0x0F
                masked = bool(second & 0x80)
                length = second & 0x7F
                if length == 126:
                    (length,) = struct.unpack("!H", self._read_exact(2))
                elif length == 127:
                    (length,) = struct.unpack("!Q", self._read_exact(8))
                mask = self._read_exact(4) if masked else b""
                payload = self._read_exact(length) if length else b""
                if masked:
                    payload = bytes(
                        byte ^ mask[index % 4] for index, byte in enumerate(payload)
                    )
                if opcode == 0x8:
                    return
                self.frames.append((opcode, payload))
                if opcode == 0x2 and not payload:
                    self.sentinel_seen.set()
        except (OSError, ConnectionError):
            pass

    def _send_server_frame(self, opcode: int, payload: bytes) -> None:
        conn = self._conn
        assert conn is not None
        first = 0x80 | opcode
        length = len(payload)
        if length <= 125:
            header = struct.pack("!BB", first, length)
        elif length <= 0xFFFF:
            header = struct.pack("!BBH", first, 126, length)
        else:
            header = struct.pack("!BBQ", first, 127, length)
        conn.sendall(header + payload)

    def send_stdout(self, payload: bytes) -> None:
        self._send_server_frame(0x2, payload)

    def send_close_frame(self) -> None:
        self._send_server_frame(0x8, struct.pack("!H", 1000))

    def close(self) -> None:
        try:
            self.acceptor.close()
        except OSError:
            pass


def test_bridge_keeps_stdout_flowing_after_stdin_eof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `docker exec -i` contract, end to end over loopback: the client
    half-closes its write side, the relay peer receives the one sentinel --
    never a close frame -- and the stdout frames it sends afterwards still
    reach the client. Only the peer's close frame ends the bridge."""
    transport_azure = _import_transport_azure()
    monkeypatch.setenv("RELAY_DIAL_TIMEOUT", str(_HANG_GUARD_SECONDS))
    peer = _ScriptedRelayPeer()
    relay_port = peer.start()
    acceptor = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    acceptor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    acceptor.bind(("127.0.0.1", 0))
    acceptor.listen(1)
    bridge_port = int(acceptor.getsockname()[1])
    registry = transport_azure._BridgeRegistry()
    try:
        # The test plays the docker CLI: it dials the acceptor, and the
        # accepted server-side socket is the one the bridge serves.
        dialer = socket.create_connection(
            ("127.0.0.1", bridge_port), timeout=_HANG_GUARD_SECONDS
        )
        client, _ = acceptor.accept()
        bridge_thread = threading.Thread(
            target=transport_azure.bridge_connection,
            args=(client,),
            kwargs={
                "sender_opener": _loopback_sender_opener(transport_azure, relay_port),
                "registry": registry,
                "namespace": _NAMESPACE,
            },
            daemon=True,
        )
        bridge_thread.start()
        dialer.sendall(b"stdin-bytes")
        dialer.shutdown(socket.SHUT_WR)  # stdin done; stdout still wanted
        _wait_until(
            peer.sentinel_seen.is_set,
            _HANG_GUARD_SECONDS,
            "the EOF sentinel at the peer",
        )
        sentinels = [
            payload for opcode, payload in peer.frames if opcode == 0x2 and not payload
        ]
        assert sentinels == [b""], "exactly one empty-payload frame, never a close"
        peer.send_stdout(b"stdout-1")
        peer.send_stdout(b"stdout-2")
        received = b""
        dialer.settimeout(_HANG_GUARD_SECONDS)
        while received != b"stdout-1stdout-2":
            chunk = dialer.recv(65536)
            if not chunk:
                break
            received += chunk
        assert received == b"stdout-1stdout-2", "stdout must flow after stdin's EOF"
        peer.send_close_frame()
        _wait_until(
            lambda: not bridge_thread.is_alive(),
            _HANG_GUARD_SECONDS,
            "the peer's close frame ending the bridge",
        )
        assert dialer.recv(1) == b"", "the close tears the pipe down to a client EOF"
    finally:
        acceptor.close()
        peer.close()
        registry.close_all()


def test_serve_until_stopped_swallows_a_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The SIGINT path: the same clean stop, registry closed, handler restored."""
    transport_azure = _import_transport_azure()
    previous_handler = signal.getsignal(signal.SIGTERM)
    acceptor = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    acceptor.bind(("127.0.0.1", 0))

    def raising_loop(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(transport_azure, "_accept_loop", raising_loop)
    try:
        transport_azure.serve_until_stopped(
            acceptor,
            sender_opener=lambda: None,
            registry=transport_azure._BridgeRegistry(),
            namespace=_NAMESPACE,
        )
    finally:
        acceptor.close()
    assert signal.getsignal(signal.SIGTERM) is previous_handler, (
        "the previous SIGTERM handler must be restored on the way out"
    )


# ---------------------------------------------------------------------------
# The connect flow, end to end against fakes.
# ---------------------------------------------------------------------------


def _listener_start_command() -> tuple[str, ...]:
    """The exact az argv the connect flow's listener start issues."""
    return (
        "az",
        "vm",
        "run-command",
        "invoke",
        "--resource-group",
        "gd-rg",
        "--name",
        "gd-vm",
        "--command-id",
        "RunShellScript",
        "--scripts",
        "systemctl start gd-relay; systemctl is-active --quiet gd-relay",
        "--output",
        "none",
    )


def _connect_runner(
    context: str, *, recorded_port: int | None = None
) -> RecordingRunner:
    """The docker and az answers the connect flow needs, recorded for assertion."""

    def answer(command: tuple[str, ...]) -> CommandResult:
        if command == _context_inspect_command(context):
            if recorded_port is None:
                return _no_such_context_result(context)
            return _recorded_endpoint_result(recorded_port)
        if command[:3] == ("docker", "context", "create"):
            return _ok()
        if command[:3] == ("docker", "context", "update"):
            return _ok()
        if command == _listener_start_command():
            return _ok()
        raise AssertionError(f"unexpected command: {command}")

    return RecordingRunner(answer)


def _patch_serve_to_capture(
    monkeypatch: pytest.MonkeyPatch, transport_azure: ModuleType
) -> list[socket.socket]:
    """Replace serve_until_stopped with a clean-stop capture of the acceptor.

    The real daemon blocks forever; the capture closes the acceptor and
    returns, which is exactly what a SIGTERM produces, so the connect
    handler's own finally path runs for real.
    """
    captured: list[socket.socket] = []

    def fake_serve(acceptor: socket.socket, **kwargs: object) -> None:
        del kwargs
        captured.append(acceptor)
        acceptor.close()

    monkeypatch.setattr(transport_azure, "serve_until_stopped", fake_serve)
    return captured


def test_main_connect_full_flow_prints_the_marker_and_wires_the_context(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    transport_azure = _import_transport_azure()
    _issue_client_material(_NAME)
    _write_engine_address(_NAME)
    runner = _connect_runner(_CONTEXT)
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)
    captured = _patch_serve_to_capture(monkeypatch, transport_azure)

    exit_code = transport_azure.main(_connect_argv(_CONTEXT))

    assert exit_code == 0
    assert len(captured) == 1, "the acceptor must be bound before the marker prints"
    captured[0].close()
    connected = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("Connected:")
    ]
    assert connected == [
        f"Connected: docker context '{_CONTEXT}' -> {_NAME} over azure relay (relay "
        f"{_NAMESPACE})."
    ]
    commands = runner.commands
    create_commands = [c for c in commands if c[:3] == ("docker", "context", "create")]
    assert len(create_commands) == 1
    docker_value = create_commands[0][create_commands[0].index("--docker") + 1]
    certs_root = instances.certs_root()
    assert "host=tcp://127.0.0.1:" in docker_value
    for component in ("ca=", "cert=", "key="):
        assert component in docker_value, (
            "the mTLS context must carry all three material paths"
        )
    assert str(certs_root / _NAME) in docker_value, (
        "the material paths must address the instance's own certificate directory"
    )
    assert not any(
        command[:3] == ("docker", "context", "use") for command in commands
    ), (
        "connect must leave the machine's active docker context alone: `docker "
        "context use` changes the setting every other terminal shares"
    )
    # The az token was never fetched: no connection arrived, so no sender
    # opened -- the listener start is the only az call the flow makes.
    az_commands = [c for c in commands if c[0] == "az"]
    assert az_commands == [_listener_start_command()]
    assert not any(command[:2] == ("az", "account") for command in commands), (
        "no sender means no token fetch, even though the listener start dialed az"
    )


def test_main_connect_reuses_the_port_the_context_records(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    transport_azure = _import_transport_azure()
    _issue_client_material(_NAME)
    _write_engine_address(_NAME)
    recorded_port = 54321
    runner = _connect_runner(_CONTEXT, recorded_port=recorded_port)
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)
    captured = _patch_serve_to_capture(monkeypatch, transport_azure)

    exit_code = transport_azure.main(_connect_argv(_CONTEXT))

    assert exit_code == 0
    captured[0].close()
    create_commands = [
        c for c in runner.commands if c[:3] == ("docker", "context", "update")
    ]
    assert len(create_commands) == 1, "an existing context is updated in place"
    docker_value = create_commands[0][create_commands[0].index("--docker") + 1]
    assert docker_value.startswith(f"host=tcp://127.0.0.1:{recorded_port},"), (
        "the recorded port is the record: the context must keep it across reconnects"
    )


def test_main_connect_fails_fast_without_the_address_record(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    transport_azure = _import_transport_azure()
    _issue_client_material(_NAME)
    runner = _connect_runner(_CONTEXT)
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)

    exit_code = transport_azure.main(_connect_argv(_CONTEXT))

    assert exit_code == 1
    stderr = capsys.readouterr().err
    assert f"make instance-deploy INSTANCE={_NAME}" in stderr
    assert not runner.commands, "nothing may run before the address record exists"


def test_main_connect_refuses_a_context_that_does_not_name_the_instance(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    transport_azure = _import_transport_azure()
    _issue_client_material(_NAME)
    _write_engine_address(_NAME)
    runner = _connect_runner(_OTHER_CONTEXT)
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)

    exit_code = transport_azure.main(_connect_argv(_OTHER_CONTEXT))

    assert exit_code == 1
    stderr = capsys.readouterr().err
    assert _OTHER_CONTEXT in stderr
    assert _CONTEXT in stderr, (
        "the refusal names the context the instance actually owns"
    )


def test_main_connect_refuses_a_legacy_ssh_context(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    transport_azure = _import_transport_azure()
    _issue_client_material(_NAME)
    _write_engine_address(_NAME)

    def answer(command: tuple[str, ...]) -> CommandResult:
        if command == _context_inspect_command(_CONTEXT):
            return CommandResult(
                exit_code=0, stdout='{"docker": {"Host": "ssh://old-host"}}'
            )
        raise AssertionError(f"unexpected command: {command}")

    runner = RecordingRunner(answer)
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)

    exit_code = transport_azure.main(_connect_argv(_CONTEXT))

    assert exit_code == 1
    stderr = capsys.readouterr().err
    assert "ssh://" in stderr, "the legacy refusal names the scheme it refuses"
    assert not any(c[:3] == ("docker", "context", "update") for c in runner.commands), (
        "a legacy ssh:// context is refused, never overwritten"
    )


def test_main_connect_closes_the_acceptor_when_the_daemon_stops(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """When the daemon stops (SIGINT/SIGTERM inside the real serve loop), exit is 0.

    In production the interrupt is caught inside `serve_until_stopped` and
    never reaches `main`, so this test's stand-in stops the same way the
    real one does -- returning normally -- and the assertion is the port
    the acceptor held being free again afterwards.
    """
    transport_azure = _import_transport_azure()
    _issue_client_material(_NAME)
    _write_engine_address(_NAME)
    runner = _connect_runner(_CONTEXT)
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)
    port_holder: list[int] = []

    def stopping_serve(acceptor: socket.socket, **kwargs: object) -> None:
        del kwargs
        port_holder.append(int(acceptor.getsockname()[1]))
        acceptor.close()

    monkeypatch.setattr(transport_azure, "serve_until_stopped", stopping_serve)

    exit_code = transport_azure.main(_connect_argv(_CONTEXT))

    assert exit_code == 0
    assert "Connected:" in capsys.readouterr().out
    port = port_holder[0]
    _wait_until(
        lambda: not _port_accepts(port), _HANG_GUARD_SECONDS, "the acceptor closing"
    )


# ---------------------------------------------------------------------------
# The connect-time listener start: the argv, the ordering, the diagnoses.
# ---------------------------------------------------------------------------


def test_the_listener_start_argv_is_pinned() -> None:
    """The synchronous run command: start, then the is-active assert, no --no-wait."""
    transport_azure = _import_transport_azure()
    argv = transport_azure.build_listener_start_argv("gd-rg", "gd-vm")
    assert argv == [
        "vm",
        "run-command",
        "invoke",
        "--resource-group",
        "gd-rg",
        "--name",
        "gd-vm",
        "--command-id",
        "RunShellScript",
        "--scripts",
        "systemctl start gd-relay; systemctl is-active --quiet gd-relay",
        "--output",
        "none",
    ]
    assert "--no-wait" not in argv, "the invoke is synchronous: az waits"


def test_the_listener_start_reads_its_deadline_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    assert transport_azure.listener_start_timeout_seconds() == 240.0
    monkeypatch.setenv("AZURE_LISTENER_START_TIMEOUT", "31.5")
    assert transport_azure.listener_start_timeout_seconds() == 31.5
    monkeypatch.setenv("AZURE_LISTENER_START_TIMEOUT", "0")
    with pytest.raises(Exception, match="AZURE_LISTENER_START_TIMEOUT"):
        transport_azure.listener_start_timeout_seconds()


def test_start_listener_diagnoses_a_failed_invoke(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed or non-active start names the journalctl run command that shows why."""
    transport_azure = _import_transport_azure()
    _write_engine_address(_NAME)

    def failed(command: tuple[str, ...]) -> CommandResult:
        if command == _listener_start_command():
            return CommandResult(exit_code=1, stderr="run-command exit 1 inside the VM")
        raise AssertionError(f"unexpected command: {command}")

    runner = RecordingRunner(failed)
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)

    with pytest.raises(transport_azure.RelayTransportError) as exc_info:
        transport_azure.start_listener(
            transport_azure.transport.subprocess_command_runner, instance=_NAME
        )

    message = str(exc_info.value)
    assert "gd-relay listener on gd-vm did not come up active" in message
    assert "journalctl -u gd-relay -n 50" in message, (
        "the remedy shows the unit's own log"
    )
    assert "--resource-group gd-rg" in message
    assert f"make instance-start INSTANCE={_NAME}" in message


def test_start_listener_diagnoses_a_timed_out_invoke(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A start that outlives its deadline names the variable that extends it."""
    transport_azure = _import_transport_azure()
    _write_engine_address(_NAME)

    def slow(command: tuple[str, ...]) -> CommandResult:
        assert command == _listener_start_command()
        return CommandResult(exit_code=-1, timed_out=True)

    runner = RecordingRunner(slow)
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)

    with pytest.raises(transport_azure.RelayTransportError) as exc_info:
        transport_azure.start_listener(
            transport_azure.transport.subprocess_command_runner, instance=_NAME
        )

    message = str(exc_info.value)
    assert "did not finish in" in message
    assert "AZURE_LISTENER_START_TIMEOUT" in message
    assert "journalctl -u gd-relay -n 50" in message


def test_start_listener_refuses_a_record_without_the_addressing_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A record missing vm_name or resource_group names the deploy that writes them."""
    transport_azure = _import_transport_azure()
    instances.write_engine_address(
        _root(),
        _NAME,
        {
            "relay_namespace": _NAMESPACE,
            "hybrid_connection": _HYBRID_CONNECTION,
        },
    )
    runner = RecordingRunner(
        lambda command: (_ for _ in ()).throw(AssertionError(command))
    )
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)

    with pytest.raises(
        transport_azure.RelayTransportError, match="make instance-deploy"
    ):
        transport_azure.start_listener(
            transport_azure.transport.subprocess_command_runner, instance=_NAME
        )


def test_main_connect_fails_before_binding_when_the_listener_start_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A failed listener start ends the connect: no acceptor, no marker."""
    transport_azure = _import_transport_azure()
    _issue_client_material(_NAME)
    _write_engine_address(_NAME)

    def answer(command: tuple[str, ...]) -> CommandResult:
        if command == _context_inspect_command(_CONTEXT):
            return _no_such_context_result(_CONTEXT)
        if command[:3] == ("docker", "context", "create"):
            return _ok()
        if command == _listener_start_command():
            return CommandResult(exit_code=1, stderr="is-active answered non-active")
        raise AssertionError(f"unexpected command: {command}")

    def bind_not_expected(port: int) -> socket.socket:
        raise AssertionError(
            "a failed listener start ends the connect before the port is bound: the "
            "daemon would serve a listener that is not up"
        )

    runner = RecordingRunner(answer)
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)
    monkeypatch.setattr(transport_azure, "_bind_acceptor", bind_not_expected)

    exit_code = transport_azure.main(_connect_argv(_CONTEXT))

    assert exit_code == 1
    assert "Connected:" not in capsys.readouterr().out


def _port_accepts(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# The verify flow: one proof, everything torn down.
# ---------------------------------------------------------------------------


def _verify_runner(context: str) -> RecordingRunner:
    def answer(command: tuple[str, ...]) -> CommandResult:
        if command == _context_inspect_command(context):
            return _no_such_context_result(context)
        if command[:3] == ("docker", "context", "create"):
            return _ok()
        if command == (
            "docker",
            "--context",
            context,
            "version",
            "--format",
            "{{json .Server}}",
        ):
            return CommandResult(
                exit_code=0, stdout='{"Version":"28.6.0","ApiVersion":"1.51"}'
            )
        raise AssertionError(f"unexpected command: {command}")

    return RecordingRunner(answer)


def test_main_verify_prints_the_verdict_and_tears_everything_down(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    transport_azure = _import_transport_azure()
    _issue_client_material(_NAME)
    _write_engine_address(_NAME)
    runner = _verify_runner(_CONTEXT)
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)

    exit_code = transport_azure.main(["verify", "--name", _NAME, "--context", _CONTEXT])

    assert exit_code == 0
    out = capsys.readouterr().out
    verified = [line for line in out.splitlines() if line.startswith("Verified:")]
    assert verified == [
        f"Verified: docker context '{_CONTEXT}' -> relay {_NAMESPACE} (server 1.51)."
    ]
    version_commands = [
        c
        for c in runner.commands
        if c[:4] == ("docker", "--context", _CONTEXT, "version")
    ]
    assert len(version_commands) == 1, "verify opens exactly one proof connection"
    assert not any(
        command[:3] == ("docker", "context", "use") for command in runner.commands
    ), (
        "a proof must not switch the machine-wide docker context: the version call "
        "addresses the forward's context with --context"
    )
    # The serving thread is a daemon and the acceptor is closed before main
    # returns: within the guard the port refuses connections again.
    create_commands = [
        c for c in runner.commands if c[:3] == ("docker", "context", "create")
    ]
    docker_value = create_commands[0][create_commands[0].index("--docker") + 1]
    port = int(docker_value.split("tcp://127.0.0.1:")[1].split(",")[0])
    _wait_until(
        lambda: not _port_accepts(port), _HANG_GUARD_SECONDS, "the acceptor closing"
    )


def test_main_verify_reports_a_failed_handshake_and_tears_everything_down(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    transport_azure = _import_transport_azure()
    _issue_client_material(_NAME)
    _write_engine_address(_NAME)

    def answer(command: tuple[str, ...]) -> CommandResult:
        if command == _context_inspect_command(_CONTEXT):
            return _no_such_context_result(_CONTEXT)
        if command[:3] == ("docker", "context", "create"):
            return _ok()
        if command[:4] == ("docker", "--context", _CONTEXT, "version"):
            return CommandResult(
                exit_code=1, stderr="tls: failed to verify certificate"
            )
        raise AssertionError(f"unexpected command: {command}")

    runner = RecordingRunner(answer)
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)

    exit_code = transport_azure.main(["verify", "--name", _NAME, "--context", _CONTEXT])

    assert exit_code == 1
    stderr = capsys.readouterr().err
    assert "docker version handshake" in stderr
    create_commands = [
        c for c in runner.commands if c[:3] == ("docker", "context", "create")
    ]
    docker_value = create_commands[0][create_commands[0].index("--docker") + 1]
    port = int(docker_value.split("tcp://127.0.0.1:")[1].split(",")[0])
    _wait_until(
        lambda: not _port_accepts(port), _HANG_GUARD_SECONDS, "the acceptor closing"
    )


# ---------------------------------------------------------------------------
# install-material: the azure twin of transport.install_material's own test
# file's discipline (`tests/test_install_material.py`). The fake runner
# answers the ONE `az vm run-command invoke` with the run command's own
# JSON -- the invoke is the waiter, so its instance view is the only answer
# there is to read. The script the invoke carries is read at call time,
# while the 0600 `--scripts @file` still exists, so the content pins are
# the bytes production would hand azure. The deadline is injected through
# the environment and the runner seam's own timed-out outcome, the same
# seams the listener-start tests use, so nothing here waits on anything.
# ---------------------------------------------------------------------------

_RESOURCE_GROUP = "gd-rg"
_VM_NAME = "gd-vm"


class _InstallRunner:
    """A CommandRunner double that answers the one synchronous invoke.

    The invoke's answer is the agent's status list: `value[].code` carries
    the provisioning state (the `provisioning_state` argument) and
    `value[].message` carries the script's stdout/stderr blocks -- the
    stdout block ends with the `gd-install-ok` sentinel the script prints
    as its own last line, the stderr block carries the `stderr` argument
    when set. The script the invoke carries is read at call time, while
    the `--scripts @file` still exists. Only the invoke is recognized, so
    a stray second az call fails the test instead of passing silently.
    """

    def __init__(
        self, provisioning_state: str = "succeeded", *, stderr: str = ""
    ) -> None:
        self.commands: list[tuple[str, ...]] = []
        self.timeouts: list[float | None] = []
        self.script_text: str | None = None
        self.script_mode: int | None = None
        # When set, the invoke answers with this raw stdout instead of the
        # status-list JSON the state would otherwise render.
        self.raw_invoke_stdout: str | None = None
        self._state = provisioning_state
        self._stderr = stderr

    def __call__(
        self, command: Sequence[str], timeout_seconds: float | None
    ) -> CommandResult:
        command = tuple(command)
        self.commands.append(command)
        self.timeouts.append(timeout_seconds)
        if "invoke" not in command:
            raise AssertionError(f"unexpected command: {command}")
        scripts_at = command.index("--scripts")
        reference = Path(command[scripts_at + 1][len("@") :])
        assert reference.is_file(), (
            f"the script must be a regular file, not {reference}"
        )
        self.script_mode = stat.S_IMODE(reference.stat().st_mode)
        self.script_text = reference.read_text(encoding="utf-8")
        if self.raw_invoke_stdout is not None:
            return CommandResult(exit_code=0, stdout=self.raw_invoke_stdout)
        message = (
            "Enable succeeded: \n[stdout]\n"
            "server-key.pem written\nserver-cert.pem written\nca.pem written\n"
            "gd-install-ok\n"
            f"[stderr]\n{self._stderr}"
        )
        statuses = [
            {
                "code": f"ProvisioningState/{self._state}",
                "displayStatus": "Provisioning succeeded",
                "level": "Info",
                "message": message,
            }
        ]
        return CommandResult(exit_code=0, stdout=json.dumps({"value": statuses}))

    def invoke_command(self) -> tuple[str, ...]:
        return self.commands[0]


def _write_install_address(instance: str, *, vault_uri: str | None = None) -> None:
    record: dict[str, object] = {
        "relay_namespace": _NAMESPACE,
        "hybrid_connection": _HYBRID_CONNECTION,
        "resource_group": _RESOURCE_GROUP,
        "vm_name": _VM_NAME,
        "vault_name": "gd-vault",
    }
    if vault_uri is not None:
        record["vault_uri"] = vault_uri
    instances.write_engine_address(_root(), instance, record)


def _install(
    runner: _InstallRunner,
    *,
    daemon_user: str = "dockerd",
) -> None:
    transport_azure = _import_transport_azure()
    transport_azure.install_material(runner, instance=_NAME, daemon_user=daemon_user)


def test_install_invoke_argv_is_pinned() -> None:
    """The one synchronous invoke: --scripts @file, --output json, no --no-wait."""
    _write_install_address(_NAME)
    runner = _InstallRunner()

    _install(runner)

    invoke = runner.invoke_command()
    assert invoke[:4] == ("az", "vm", "run-command", "invoke")
    assert "--resource-group" in invoke
    assert invoke[invoke.index("--resource-group") + 1] == _RESOURCE_GROUP
    assert "--name" in invoke and invoke[invoke.index("--name") + 1] == _VM_NAME
    assert "--command-id" in invoke
    assert invoke[invoke.index("--command-id") + 1] == "RunShellScript"
    scripts_value = invoke[invoke.index("--scripts") + 1]
    assert scripts_value.startswith("@"), (
        "the script travels on a --scripts @file reference"
    )
    assert "--output" in invoke and invoke[invoke.index("--output") + 1] == "json"
    assert "--no-wait" not in invoke, (
        "the invoke is synchronous: az itself is the waiter"
    )
    assert f"'{_NAMESPACE}'" not in " ".join(invoke)


def test_a_succeeded_invoke_answer_returns_after_exactly_one_runner_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One invoke whose answer reports Succeeded: there is no second call.

    The invoke is the waiter, so its own JSON is the whole conversation;
    the old shape's follow-up `run-command show` reads are gone.
    """
    transport_azure = _import_transport_azure()
    _write_install_address(_NAME)
    runner = _InstallRunner()

    _install(runner)  # must return without raising

    assert len(runner.commands) == 1
    assert runner.timeouts == [
        transport_azure._AZURE_MATERIAL_INSTALL_TIMEOUT_DEFAULT_SECONDS
    ], "the single call is bounded by the default deadline"


def test_the_script_pulls_from_the_vault_through_the_instance_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The instance pulls. The script names secret URLs, never a value."""
    _write_install_address(_NAME)
    runner = _InstallRunner()

    _install(runner)

    script = runner.script_text
    assert script is not None
    assert "Metadata:true" in script
    assert "api-version=2018-02-01" in script
    assert "resource=https://vault.azure.net" in script
    assert "access_token" in script
    for secret_name in ("tls-server-key", "tls-server-cert", "tls-ca"):
        assert (
            f"https://gd-vault.vault.azure.net/secrets/{secret_name}?api-version=7.4"
            in script
        ), f"{secret_name} is published but never fetched"
        assert '["value"]' in script, (
            "the Key Vault answer is JSON; the value must be extracted"
        )
    assert "BEGIN" not in script
    assert "PRIVATE KEY" not in script


def test_the_script_never_briefly_world_readables_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_install_address(_NAME)
    runner = _InstallRunner()

    _install(runner)

    script = runner.script_text
    assert script is not None
    umask_at = next(
        index for index, line in enumerate(script.splitlines()) if line == "umask 077"
    )
    first_fetch = next(
        index
        for index, line in enumerate(script.splitlines())
        if "secrets/tls-" in line
    )
    assert umask_at < first_fetch, "the umask must be set before anything is written"
    assert f'chmod 0600 "$dir/{certs.SERVER_KEY_FILENAME}"' in script
    assert f'chmod 0644 "$dir/{certs.SERVER_CERT_FILENAME}"' in script
    assert f'chmod 0644 "$dir/{certs.CA_CERT_FILENAME}"' in script


def test_the_script_reaches_curl_with_the_bearer_token_off_argv() -> None:
    """The token rides stdin (`-H @-`), never a shell-expanded argv header.

    A `-H "Authorization: Bearer $token"` sits in the process table for the
    whole fetch; the printf-into-`-H @-` form keeps it off argv. Every
    secret fetch line carries the form, and the bearer text appears in the
    script only inside the printf format string.
    """
    _write_install_address(_NAME)
    runner = _InstallRunner()

    _install(runner)

    script = runner.script_text
    assert script is not None
    assert '-H "Authorization: Bearer $token"' not in script
    fetch_lines = [line for line in script.splitlines() if "secrets/tls-" in line]
    assert fetch_lines, "the script must fetch the published secrets"
    printf_form = "printf 'Authorization: Bearer %s\\n' \"$token\" | curl -sf -H @- "
    for line in fetch_lines:
        assert line.startswith(printf_form), (
            f"a fetch line expanded the token into argv: {line!r}"
        )
        assert "-H @-" in line
    assert script.count("Authorization: Bearer") == script.count(
        printf_form.rstrip()
    ), "the bearer text appears only inside the stdin printf, never an argv header"


def test_the_script_starts_the_daemon_after_the_material_is_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_install_address(_NAME)
    runner = _InstallRunner()

    _install(runner)

    script = runner.script_text
    assert script is not None
    lines = script.splitlines()
    last_write = max(
        index for index, line in enumerate(lines) if "chown" in line or "chmod" in line
    )
    start_at = next(
        index for index, line in enumerate(lines) if "restart docker.service" in line
    )
    assert start_at > last_write, (
        "the daemon must not start before its certificate exists"
    )
    assert any("is-active docker.service" in line for line in lines), (
        "the step must confirm the daemon is running rather than trusting the start's "
        "exit code"
    )


def test_the_script_is_handed_to_az_as_a_private_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_install_address(_NAME)
    runner = _InstallRunner()

    _install(runner)

    assert runner.script_mode == 0o600, (
        "the script carries no secret but is still private"
    )


class _BlockingRunner(_InstallRunner):
    """An invoke runner that never answers within its budget.

    The seam reports a deadline overrun as an outcome, the way
    transport.subprocess_command_runner's timeout branch does; the budget
    the call was given is still recorded for assertion.
    """

    def __call__(
        self, command: Sequence[str], timeout_seconds: float | None
    ) -> CommandResult:
        command = tuple(command)
        self.commands.append(command)
        self.timeouts.append(timeout_seconds)
        return CommandResult(exit_code=-1, timed_out=True)


def test_a_deadline_overrun_names_the_variable_that_extends_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An invoke outliving its budget fails naming the variable that widens it."""
    transport_azure = _import_transport_azure()
    _write_install_address(_NAME)
    monkeypatch.setenv(transport_azure.AZURE_MATERIAL_INSTALL_TIMEOUT_ENV_VAR, "41")
    runner = _BlockingRunner()

    with pytest.raises(transport_azure.MaterialInstallError) as excinfo:
        _install(runner)

    assert runner.timeouts == [41.0], (
        "the single call is bounded by the configured budget"
    )
    message = str(excinfo.value)
    assert transport_azure.AZURE_MATERIAL_INSTALL_TIMEOUT_ENV_VAR in message
    assert _VM_NAME in message


def test_a_terminal_failure_carries_the_instance_view_error_and_the_remedy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    _write_install_address(_NAME)
    runner = _InstallRunner("failed", stderr="cannot find the vault: not authorized")

    with pytest.raises(transport_azure.MaterialInstallError) as excinfo:
        _install(runner)

    message = str(excinfo.value)
    assert "did not complete" in message
    assert "cannot find the vault: not authorized" in message
    assert f"make cert-publish INSTANCE={_NAME}" in message
    assert f"make cert-install INSTANCE={_NAME}" in message
    assert len(runner.commands) == 1, (
        "a terminal answer ends the install, no follow-up call"
    )


def test_an_unparsable_invoke_answer_names_the_raw_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    _write_install_address(_NAME)

    runner = _InstallRunner()
    runner.raw_invoke_stdout = "not json"

    with pytest.raises(transport_azure.MaterialInstallError) as excinfo:
        _install(runner)

    message = str(excinfo.value)
    assert "unparsable output" in message
    assert "not json" in message, (
        "the raw answer is surfaced so the shape can be diagnosed"
    )

    # An answer of the wrong shape -- a name-only body with no status
    # list -- is refused the same way, never guessed at.
    runner = _InstallRunner()
    runner.raw_invoke_stdout = json.dumps({"name": "run-command-1"})

    with pytest.raises(transport_azure.MaterialInstallError) as excinfo:
        _install(runner)

    assert "unparsable output" in str(excinfo.value)


def test_a_vault_uri_in_the_record_is_used_verbatim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_install_address(_NAME, vault_uri="https://gd-vault.vault.azure.net/")
    runner = _InstallRunner()

    _install(runner)

    script = runner.script_text
    assert script is not None
    assert "https://gd-vault.vault.azure.net/secrets/tls-server-key" in script


@pytest.mark.parametrize("missing_key", ["vm_name", "resource_group", "vault_name"])
def test_a_record_missing_an_install_key_names_the_deploy_remedy(
    monkeypatch: pytest.MonkeyPatch, missing_key: str
) -> None:
    transport_azure = _import_transport_azure()
    record: dict[str, object] = {
        "relay_namespace": _NAMESPACE,
        "hybrid_connection": _HYBRID_CONNECTION,
        "resource_group": _RESOURCE_GROUP,
        "vm_name": _VM_NAME,
        "vault_name": "gd-vault",
    }
    del record[missing_key]
    instances.write_engine_address(_root(), _NAME, record)
    runner = _InstallRunner()

    with pytest.raises(transport_azure.RelayConfigError) as excinfo:
        _install(runner)

    message = str(excinfo.value)
    assert missing_key in message
    assert f"make instance-deploy INSTANCE={_NAME}" in message
    assert runner.commands == [], "nothing may run against azure without a whole record"


def test_a_vault_name_that_is_not_a_bare_label_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    instances.write_engine_address(
        _root(),
        _NAME,
        {
            "relay_namespace": _NAMESPACE,
            "hybrid_connection": _HYBRID_CONNECTION,
            "resource_group": _RESOURCE_GROUP,
            "vm_name": _VM_NAME,
            "vault_name": "https://elsewhere.vault.azure.net",
        },
    )

    with pytest.raises(transport_azure.RelayConfigError) as excinfo:
        _import_transport_azure().vault_url(
            instances.engine_address(_root(), _NAME), instance=_NAME
        )

    assert "bare vault name" in str(excinfo.value)


def test_install_material_argv_through_the_cli(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The subcommand certificates run reaches `install_material` and reports
    success."""
    transport_azure = _import_transport_azure()
    _write_install_address(_NAME)
    runner = _InstallRunner()
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)

    exit_code = transport_azure.main(
        ["install-material", "--instance", _NAME, "--daemon-user", "dockerd"]
    )

    assert exit_code == 0
    assert runner.invoke_command(), "the subcommand must issue the run command"
    assert "installed" in capsys.readouterr().out.lower()


# ---------------------------------------------------------------------------
# The readiness poll: the bounded power-plus-agent wait, the one home of the
# instance-view reads.
# ---------------------------------------------------------------------------


class _ReadyRunner:
    """A runner double answering the instance-view reads from scripted queues.

    The power queue and the agent queue are consumed independently, so a
    test scripts exactly the interleaving the poll should observe; a read
    with an empty queue answers empty output (the platform reporting no
    status yet), the same shape the real tsv query gives.
    """

    def __init__(
        self,
        power_states: list[str] | None = None,
        agent_statuses: list[str] | None = None,
        *,
        power_default: str = "",
    ) -> None:
        self._power = list(power_states or [])
        self._agent = list(agent_statuses or [])
        self._power_default = power_default
        self.commands: list[tuple[str, ...]] = []

    def __call__(
        self, command: Sequence[str], timeout_seconds: float | None
    ) -> CommandResult:
        del timeout_seconds
        self.commands.append(tuple(command))
        query = command[command.index("--query") + 1]
        if "vmAgent" in query:
            value = self._agent.pop(0) if self._agent else ""
        elif self._power:
            value = self._power.pop(0)
        else:
            value = self._power_default
        return CommandResult(exit_code=0, stdout=f"{value}\n")


class _SteppingClock:
    """A fake clock and pacer pair: every pace advances the clock one poll."""

    def __init__(self) -> None:
        self.now = 0.0
        self.paces: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.paces.append(seconds)
        self.now += seconds


def test_vm_power_and_agent_argv_are_pinned() -> None:
    transport_azure = _import_transport_azure()
    assert transport_azure.build_vm_power_argv("gd-rg", "gd-vm") == [
        "vm",
        "get-instance-view",
        "--resource-group",
        "gd-rg",
        "--name",
        "gd-vm",
        "--query",
        "instanceView.statuses[?starts_with(code,'PowerState')].code | [0]",
        "--output",
        "tsv",
    ]
    agent_argv = transport_azure.build_vm_agent_argv("gd-rg", "gd-vm")
    assert agent_argv[-3] == "instanceView.vmAgent.statuses[0].displayStatus"
    assert agent_argv[-2:] == ["--output", "tsv"]


def test_wait_agent_ready_returns_on_the_first_ready_read() -> None:
    transport_azure = _import_transport_azure()
    runner = _ReadyRunner(["PowerState/running"], ["Ready"])

    transport_azure.wait_agent_ready("gd-rg", "gd-vm", runner, deadline_seconds=60.0)

    assert len(runner.commands) == 2, (
        "ready on the first read: one power read, one agent read"
    )
    assert any("PowerState" in element for element in runner.commands[0])
    assert any("vmAgent" in element for element in runner.commands[1])


def test_wait_agent_ready_polls_until_running_then_agent_ready() -> None:
    transport_azure = _import_transport_azure()
    runner = _ReadyRunner(
        ["", "PowerState/stopped", "PowerState/running", "PowerState/running"],
        ["Starting", "Ready"],
    )
    clock = _SteppingClock()

    transport_azure.wait_agent_ready(
        "gd-rg",
        "gd-vm",
        runner,
        pace=clock.sleep,
        clock=clock.clock,
        deadline_seconds=600.0,
    )

    # The power queue is drained to running before the agent is read at all,
    # and each not-yet answer paced one poll interval.
    assert clock.paces, "the poll must pace, never spin"
    assert all(pace == 5.0 for pace in clock.paces)


def test_wait_agent_ready_timeout_names_the_last_observed_state_and_the_variable() -> (
    None
):
    transport_azure = _import_transport_azure()
    runner = _ReadyRunner(
        ["PowerState/deallocated"], power_default="PowerState/deallocated"
    )
    clock = _SteppingClock()

    with pytest.raises(transport_azure.RelayTransportError) as excinfo:
        transport_azure.wait_agent_ready(
            "gd-rg",
            "gd-vm",
            runner,
            pace=clock.sleep,
            clock=clock.clock,
            deadline_seconds=10.0,
        )

    message = str(excinfo.value)
    assert "PowerState/deallocated" in message, "the last observed state must surface"
    assert transport_azure.AZURE_AGENT_READY_TIMEOUT_ENV_VAR in message
    assert "gd-vm" in message


def test_wait_agent_ready_reads_its_deadline_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    monkeypatch.setenv(transport_azure.AZURE_AGENT_READY_TIMEOUT_ENV_VAR, "3")
    runner = _ReadyRunner(
        ["PowerState/deallocated"], power_default="PowerState/deallocated"
    )
    clock = _SteppingClock()

    with pytest.raises(transport_azure.RelayTransportError):
        transport_azure.wait_agent_ready(
            "gd-rg", "gd-vm", runner, pace=clock.sleep, clock=clock.clock
        )

    # One pace inside the 3s budget; the default 300s budget would pace
    # dozens of times before timing out.
    assert len(clock.paces) == 1, (
        "the deadline came from the environment, not the default"
    )


def test_agent_ready_timeout_rejects_a_non_positive_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    monkeypatch.setenv(
        transport_azure.AZURE_AGENT_READY_TIMEOUT_ENV_VAR, "not-a-number"
    )

    with pytest.raises(transport_azure.RelayTransportError) as excinfo:
        transport_azure.agent_ready_timeout_seconds()

    assert transport_azure.AZURE_AGENT_READY_TIMEOUT_ENV_VAR in str(excinfo.value)


def test_wait_agent_ready_surfaces_a_failed_az_call() -> None:
    transport_azure = _import_transport_azure()

    def failing(command: Sequence[str], timeout_seconds: float | None) -> CommandResult:
        del timeout_seconds
        assert command[0] == "az"
        return CommandResult(exit_code=1, stderr="ERROR: Please run az login")

    with pytest.raises(transport_azure.RelayConfigError) as excinfo:
        transport_azure.wait_agent_ready(
            "gd-rg", "gd-vm", failing, deadline_seconds=10.0
        )

    assert "az login" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Every deadline variable's refusal, every az seam's missing-binary answer,
# and the WebSocket protocol's own refusals, each on a real socketpair.
# ---------------------------------------------------------------------------


def test_an_unusable_material_install_timeout_names_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    monkeypatch.setenv(transport_azure.AZURE_MATERIAL_INSTALL_TIMEOUT_ENV_VAR, "later")

    with pytest.raises(transport_azure.RelayTransportError) as excinfo:
        transport_azure._material_install_timeout_seconds()

    message = str(excinfo.value)
    assert transport_azure.AZURE_MATERIAL_INSTALL_TIMEOUT_ENV_VAR in message
    assert "positive number of seconds" in message


def test_an_unusable_relay_dial_timeout_names_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    monkeypatch.setenv(transport_azure.RELAY_DIAL_TIMEOUT_ENV_VAR, "later")

    with pytest.raises(transport_azure.RelayTransportError) as excinfo:
        transport_azure.relay_dial_timeout_seconds()

    assert transport_azure.RELAY_DIAL_TIMEOUT_ENV_VAR in str(excinfo.value)


def test_an_unusable_handshake_budget_names_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    monkeypatch.setenv(transport_azure.DOCKER_HANDSHAKE_TIMEOUT_ENV_VAR, "later")

    with pytest.raises(transport_azure.RelayTransportError) as excinfo:
        transport_azure._handshake_budget_seconds()

    assert transport_azure.DOCKER_HANDSHAKE_TIMEOUT_ENV_VAR in str(excinfo.value)


def test_run_az_refuses_a_missing_az_binary() -> None:
    transport_azure = _import_transport_azure()

    class _Missing:
        def __call__(
            self, command: Sequence[str], timeout_seconds: float | None
        ) -> CommandResult:
            del command, timeout_seconds
            return CommandResult(exit_code=127, binary_missing=True)

    with pytest.raises(transport_azure.RelayConfigError, match="not on PATH"):
        transport_azure._run_az(_Missing(), ("account", "show"))


def test_install_material_refuses_a_missing_az_binary() -> None:
    transport_azure = _import_transport_azure()
    _write_install_address(_NAME)

    class _Missing:
        def __call__(
            self, command: Sequence[str], timeout_seconds: float | None
        ) -> CommandResult:
            del timeout_seconds
            assert "invoke" in tuple(command)
            return CommandResult(exit_code=127, binary_missing=True)

    with pytest.raises(transport_azure.RelayConfigError, match="not on PATH"):
        transport_azure.install_material(
            _Missing(), instance=_NAME, daemon_user="dockerd"
        )


def test_install_material_refuses_a_failed_invoke() -> None:
    transport_azure = _import_transport_azure()
    _write_install_address(_NAME)

    def failed(command: tuple[str, ...]) -> CommandResult:
        assert "invoke" in command
        return CommandResult(exit_code=1, stderr="ERROR: Please run az login")

    with pytest.raises(
        transport_azure.RelayConfigError, match="az vm run-command invoke failed"
    ) as excinfo:
        transport_azure.install_material(
            RecordingRunner(failed), instance=_NAME, daemon_user="dockerd"
        )

    assert "az login" in str(excinfo.value)


def test_start_listener_refuses_a_missing_az_binary() -> None:
    transport_azure = _import_transport_azure()
    _write_engine_address(_NAME)

    class _Missing:
        def __call__(
            self, command: Sequence[str], timeout_seconds: float | None
        ) -> CommandResult:
            del command, timeout_seconds
            return CommandResult(exit_code=127, binary_missing=True)

    with pytest.raises(transport_azure.RelayConfigError, match="not on PATH"):
        transport_azure.start_listener(_Missing(), instance=_NAME)


def _encode_server_frame(payload: bytes, *, masked: bool = False) -> bytes:
    """One server-to-client binary frame, of the length encoding `payload` needs."""
    first = 0x80 | 0x2
    length = len(payload)
    if length <= 125:
        header = struct.pack("!BB", first, (0x80 if masked else 0) | length)
        mask = b"\x01\x02\x03\x04" if masked else b""
    elif length <= 0xFFFF:
        header = struct.pack("!BBH", first, (0x80 if masked else 0) | 126, length)
        mask = b"\x01\x02\x03\x04" if masked else b""
    else:
        header = struct.pack("!BBQ", first, (0x80 if masked else 0) | 127, length)
        mask = b"\x01\x02\x03\x04" if masked else b""
    body = (
        bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        if masked
        else payload
    )
    return header + mask + body


def _bare_websocket(local: socket.socket) -> Any:
    """A RelayWebSocket bypassing the handshake, reading only through the socket.

    The frame reader's contract is the socket, the buffer and the send lock,
    the same bypass the oversized-frame test takes for the reads. The class is
    reached through its module at call time, so the double is the real thing
    and only its construction is bypassed.
    """
    transport_azure = _import_transport_azure()
    websocket: Any = object.__new__(transport_azure.RelayWebSocket)
    websocket._socket = local
    websocket._buffer = bytearray()
    websocket._send_lock = threading.Lock()
    return websocket


def test_a_two_byte_length_frame_reads_its_extended_length() -> None:
    _import_transport_azure()
    local, remote = socket.socketpair()
    payload = b"p" * 200
    try:
        remote.sendall(_encode_server_frame(payload))
        fin, opcode, read = _bare_websocket(local).recv_frame()

        assert (fin, opcode, read) == (True, 0x2, payload)
    finally:
        local.close()
        remote.close()


def test_a_masked_frame_has_the_server_mask_removed() -> None:
    _import_transport_azure()
    local, remote = socket.socketpair()
    payload = b"m" * 40
    try:
        remote.sendall(_encode_server_frame(payload, masked=True))
        _, _, read = _bare_websocket(local).recv_frame()

        assert read == payload
    finally:
        local.close()
        remote.close()


def test_a_64_bit_length_frame_reads_its_eight_byte_length() -> None:
    _import_transport_azure()
    local, remote = socket.socketpair()
    payload = b"q" * 70_000
    try:
        remote.sendall(_encode_server_frame(payload))
        _, _, read = _bare_websocket(local).recv_frame()

        assert read == payload
    finally:
        local.close()
        remote.close()


def test_a_connection_that_closes_mid_frame_raises_connection_error() -> None:
    _import_transport_azure()
    local, remote = socket.socketpair()
    try:
        remote.sendall(struct.pack("!BBH", 0x82, 126, 200))
        remote.close()
        with pytest.raises(ConnectionError, match="the relay connection closed"):
            _bare_websocket(local).recv_frame()
    finally:
        local.close()


def test_encode_client_frame_uses_the_64_bit_length_for_huge_payloads() -> None:
    transport_azure = _import_transport_azure()

    frame = transport_azure.encode_client_frame(0x1, b"x" * 65_537)

    first, second, declared = struct.unpack("!BBQ", frame[:10])
    assert first == 0x80 | 0x1
    assert second == 0x80 | 127
    assert declared == 65_537
    assert len(frame) == 10 + 4 + 65_537


def test_an_unsolicited_pong_is_dropped() -> None:
    _import_transport_azure()
    local, remote = socket.socketpair()
    try:
        remote.sendall(struct.pack("!BB", 0x8A, 0) + _encode_server_frame(b"hello"))
        opcode, payload = _bare_websocket(local).recv_message()

        assert (opcode, payload) == (0x2, b"hello")
    finally:
        local.close()
        remote.close()


def test_an_unexpected_opcode_is_refused() -> None:
    transport_azure = _import_transport_azure()
    local, remote = socket.socketpair()
    try:
        remote.sendall(struct.pack("!BB", 0x80 | 0x3, 0))
        with pytest.raises(
            transport_azure.RelayProtocolError, match="unexpected frame"
        ) as excinfo:
            _bare_websocket(local).recv_message()

        assert "opcode 3" in str(excinfo.value)
    finally:
        local.close()
        remote.close()


def test_send_close_tolerates_a_dead_socket() -> None:
    _import_transport_azure()
    local, remote = socket.socketpair()
    websocket = _bare_websocket(local)
    local.close()
    remote.close()

    websocket.send_close()


def test_close_tolerates_a_peer_that_closed_first() -> None:
    """A socket whose close the OS refuses (the peer's RST already arrived) still
    ends the close, the tolerance the bridge teardown leans on."""
    transport_azure = _import_transport_azure()
    websocket = object.__new__(transport_azure.RelayWebSocket)

    class _RefusingClose:
        def close(self) -> None:
            raise OSError("already reset by peer")

    websocket._socket = _RefusingClose()

    websocket.close()


class _OneShotDial:
    """A dial that hands back one end of a socketpair the test holds the other of."""

    def __init__(self, local: socket.socket) -> None:
        self._local = local

    def __call__(self, host: str, port: int, timeout_seconds: float) -> socket.socket:
        del host, port, timeout_seconds
        return self._local


def _handshake_answer(head: str) -> bytes:
    return head.encode("ascii")


_BAD_ACCEPT = "dGhlIHNhbXBsZSBub25jZQ==wrong=="


def test_a_non_101_handshake_answer_refuses_with_the_status_and_a_redacted_body() -> (
    None
):
    transport_azure = _import_transport_azure()
    local, remote = socket.socketpair()
    remote.sendall(
        _handshake_answer(
            "HTTP/1.1 503 Busy\r\n"
            f"ServiceBusAuthorization: {_CREDENTIAL} echoed in the answer\r\n"
            "\r\n"
        )
    )
    try:
        with pytest.raises(transport_azure._HandshakeRefusal) as excinfo:
            transport_azure.RelayWebSocket(
                "wss://relay.example/$hc/x",
                _CREDENTIAL,
                timeout_seconds=_HANG_GUARD_SECONDS,
                dial=_OneShotDial(local),
            )
    finally:
        remote.close()

    assert excinfo.value.status == 503
    assert _CREDENTIAL not in excinfo.value.body, (
        "the token in the answer is scrubbed from the body"
    )
    assert "echoed in the answer" in excinfo.value.body


def test_a_101_answer_with_a_bad_accept_key_is_refused() -> None:
    transport_azure = _import_transport_azure()
    local, remote = socket.socketpair()
    remote.sendall(
        _handshake_answer(
            "HTTP/1.1 101 Switching Protocols\r\n"
            f"Sec-WebSocket-Accept: {_BAD_ACCEPT}\r\n"
            "\r\n"
        )
    )
    try:
        with pytest.raises(
            transport_azure.RelayProtocolError, match="bad Sec-WebSocket-Accept"
        ):
            transport_azure.RelayWebSocket(
                "wss://relay.example/$hc/x",
                None,
                timeout_seconds=_HANG_GUARD_SECONDS,
                dial=_OneShotDial(local),
            )
    finally:
        remote.close()


def test_a_connection_that_closes_during_the_handshake_refuses() -> None:
    """A relay that answers nothing and hangs up is a refusal whose body says the
    connection closed, never a hang: the half-shut pair here sends the same EOF
    the production dial reads."""
    transport_azure = _import_transport_azure()
    local, remote = socket.socketpair()
    remote.shutdown(socket.SHUT_WR)

    with pytest.raises(transport_azure._HandshakeRefusal) as excinfo:
        transport_azure.RelayWebSocket(
            "wss://relay.example/$hc/x",
            None,
            timeout_seconds=_HANG_GUARD_SECONDS,
            dial=_OneShotDial(local),
        )

    assert excinfo.value.status is None
    assert "connection closed during handshake" in excinfo.value.body


def test_a_socket_that_refuses_to_read_during_the_handshake_refuses() -> None:
    """A socket whose read the network refuses is a refusal, never a hang: the
    short timeout here is answered by a read that raises, the outcome every
    refused read produces, with no data to wait for."""
    transport_azure = _import_transport_azure()
    local, remote = socket.socketpair()

    with pytest.raises(transport_azure._HandshakeRefusal) as excinfo:
        transport_azure.RelayWebSocket(
            "wss://relay.example/$hc/x",
            None,
            timeout_seconds=0.05,
            dial=_OneShotDial(local),
        )

    assert excinfo.value.status is None
    remote.close()


def test_a_refused_handshake_closes_its_socket() -> None:
    transport_azure = _import_transport_azure()
    local, remote = socket.socketpair()
    remote.sendall(_handshake_answer("HTTP/1.1 500 Internal\r\n\r\n"))
    try:
        with pytest.raises(transport_azure._HandshakeRefusal):
            transport_azure.RelayWebSocket(
                "wss://relay.example/$hc/x",
                None,
                timeout_seconds=_HANG_GUARD_SECONDS,
                dial=_OneShotDial(local),
            )
    finally:
        remote.close()

    assert local.fileno() == -1, "the refused dial's socket is closed"


def test_the_production_dial_wraps_the_connection_in_tls_naming_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    local, remote = socket.socketpair()
    names: list[str] = []

    class _Context:
        def wrap_socket(
            self, raw: socket.socket, server_hostname: str
        ) -> socket.socket:
            names.append(server_hostname)
            return raw

    monkeypatch.setattr(
        transport_azure.socket, "create_connection", lambda *_, **__: local
    )
    monkeypatch.setattr(
        transport_azure.ssl, "create_default_context", lambda **_: _Context()
    )
    try:
        wrapped = transport_azure.dial_wss("relay.example", 443, _HANG_GUARD_SECONDS)
        assert wrapped is local
        assert names == ["relay.example"]
    finally:
        local.close()
        remote.close()


def test_a_failed_tls_wrap_closes_the_raw_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport_azure = _import_transport_azure()
    local, remote = socket.socketpair()
    closed: list[bool] = []

    class _Raw:
        def close(self) -> None:
            closed.append(True)

    class _RawFactory:
        def __call__(self, *_: object, **__: object) -> _Raw:
            return _Raw()

    class _Context:
        def wrap_socket(self, raw: object, server_hostname: str) -> socket.socket:
            del server_hostname
            del raw
            raise OSError("certificate verify failed")

    monkeypatch.setattr(transport_azure.socket, "create_connection", _RawFactory())
    monkeypatch.setattr(
        transport_azure.ssl, "create_default_context", lambda **_: _Context()
    )

    with pytest.raises(OSError, match="certificate verify failed"):
        transport_azure.dial_wss("relay.example", 443, _HANG_GUARD_SECONDS)

    assert closed == [True], "the raw connection is closed on a failed wrap"
    remote.close()


def test_open_relay_sender_never_retries_a_second_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both the cached and the refreshed token refused is a dead end: one retry,
    then the refusal propagates with the instance named."""
    transport_azure = _import_transport_azure()
    tokens_seen: list[str] = []
    double = _RefusingWebSocket(transport_azure, [401, 401], tokens_seen)
    _swap_websocket(monkeypatch, transport_azure, double)
    cache = transport_azure.TokenCache(_TokenRunner())

    with pytest.raises(transport_azure.RelayHandshakeError) as excinfo:
        transport_azure.open_relay_sender(
            cache,
            namespace=_NAMESPACE,
            hybrid_connection=_HYBRID_CONNECTION,
            instance=_NAME,
            timeout_seconds=_HANG_GUARD_SECONDS,
        )

    assert tokens_seen == ["token-1", "token-2"], (
        "the retry dials with the refreshed token"
    )
    assert excinfo.value.status == 401


class _RefusingSocket:
    """A client socket whose every teardown call is refused, as a dead peer's is."""

    def shutdown(self, how: int) -> None:
        del how
        raise OSError("the peer is gone")

    def close(self) -> None:
        raise OSError("the peer is gone")


def test_shutting_the_tcp_write_tolerates_a_socket_that_refuses_it() -> None:
    transport_azure = _import_transport_azure()
    bridge = transport_azure._Bridge(_RefusingSocket(), _FakeBridgeWebSocket([]))

    bridge.shut_tcp_write()
    bridge.shut_tcp_write()


def test_finishing_a_bridge_tolerates_a_socket_that_refuses_its_close() -> None:
    transport_azure = _import_transport_azure()
    websocket = _FakeBridgeWebSocket([])
    bridge = transport_azure._Bridge(_RefusingSocket(), websocket)

    bridge.finish()

    assert websocket.close_calls == 1


def test_finishing_a_bridge_twice_sends_the_close_frame_once() -> None:
    """`finish` closes both ends once: the second call is the return of a
    bridge that is already finished, whatever thread reaches it first."""
    transport_azure = _import_transport_azure()
    websocket = _FakeBridgeWebSocket([])
    bridge = transport_azure._Bridge(_RefusingSocket(), websocket)

    bridge.finish()
    bridge.finish()

    assert websocket.close_calls == 1, "the close frame is not repeated"


def test_closing_the_registry_finishes_every_bridge_it_holds() -> None:
    """The daemon's stop closes what it holds: each bridge in the registry is
    finished, and a registry left empty closes nothing."""
    transport_azure = _import_transport_azure()
    websocket = _FakeBridgeWebSocket([])
    bridge = transport_azure._Bridge(_RefusingSocket(), websocket)
    registry = transport_azure._BridgeRegistry()

    registry.close_all()
    assert websocket.close_calls == 0, "an empty registry holds nothing to close"

    registry.add(bridge)
    registry.close_all()

    assert websocket.close_calls == 1
    registry.close_all()
    assert websocket.close_calls == 1, "a finished bridge is not finished twice"


def test_a_pump_over_a_socket_that_refuses_reads_tears_the_pipe_down() -> None:
    transport_azure = _import_transport_azure()
    websocket = _FakeBridgeWebSocket([])

    class _RefusingRead:
        def recv(self, count: int) -> bytes:
            del count
            raise OSError("the peer is gone")

        def close(self) -> None:
            pass

    bridge = transport_azure._Bridge(_RefusingRead(), websocket)
    pump = threading.Thread(
        target=transport_azure._pump_tcp_to_websocket,
        args=(bridge, _RefusingRead(), websocket),
        daemon=True,
    )
    pump.start()
    _wait_until(lambda: not pump.is_alive(), _HANG_GUARD_SECONDS, "the pump ending")

    assert websocket.close_calls == 1, "a refused read finishes the whole pipe"


def test_a_sender_that_never_opens_closes_the_accepted_socket(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The daemon's accept loop goes on: one connection's failed sender is logged
    and its socket closed, even when the close itself is refused."""
    transport_azure = _import_transport_azure()
    closed: list[bool] = []

    class _Client:
        def close(self) -> None:
            closed.append(True)
            raise OSError("the peer is gone")

    transport_azure.bridge_connection(
        _Client(),
        sender_opener=lambda: (_ for _ in ()).throw(
            transport_azure.RelayTransportError("the relay is down")
        ),
        registry=transport_azure._BridgeRegistry(),
        namespace=_NAMESPACE,
    )

    assert closed == [True], "the accepted socket is closed with the sender gone"
    assert "the relay is down" in capsys.readouterr().err, (
        "the daemon log names the failure"
    )


def test_a_name_that_is_not_an_instance_is_refused_before_the_context_read() -> None:
    transport_azure = _import_transport_azure()

    with pytest.raises(transport_azure.RelayConfigError, match=_NAME):
        transport_azure._validated_pair(f"{_NAME}/extra", _CONTEXT)


def test_a_taken_port_is_refused_naming_the_remedy() -> None:
    transport_azure = _import_transport_azure()
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = int(holder.getsockname()[1])
    try:
        with pytest.raises(
            transport_azure.RelayTransportError, match="could not bind"
        ) as excinfo:
            transport_azure._bind_acceptor(port)

        assert "free it and retry" in str(excinfo.value)
    finally:
        holder.close()


def test_a_docker_version_answer_that_is_not_the_two_fields_is_refused() -> None:
    transport_azure = _import_transport_azure()

    for stdout in (
        "not json at all",
        '{"ApiVersion": "1.51"}',
        '[{"Version": "x", "ApiVersion": "1.51"}]',
    ):
        with pytest.raises(transport_azure.RelayTransportError, match="unparsable"):
            transport_azure._parse_server_payload(stdout, _CONTEXT)


def test_the_verify_refuses_a_missing_docker_binary_and_tears_everything_down(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    transport_azure = _import_transport_azure()
    _issue_client_material(_NAME)
    _write_engine_address(_NAME)

    def answer(command: tuple[str, ...]) -> CommandResult:
        if command == _context_inspect_command(_CONTEXT):
            return _no_such_context_result(_CONTEXT)
        if command[:3] == ("docker", "context", "create"):
            return _ok()
        if command[:4] == ("docker", "--context", _CONTEXT, "version"):
            return CommandResult(exit_code=127, binary_missing=True)
        raise AssertionError(f"unexpected command: {command}")

    runner = RecordingRunner(answer)
    monkeypatch.setattr(transport_azure.transport, "subprocess_command_runner", runner)

    exit_code = transport_azure.main(["verify", "--name", _NAME, "--context", _CONTEXT])

    assert exit_code == 1
    stderr = capsys.readouterr().err
    assert "docker is not on PATH" in stderr
    create_commands = [
        c for c in runner.commands if c[:3] == ("docker", "context", "create")
    ]
    docker_value = create_commands[0][create_commands[0].index("--docker") + 1]
    port = int(docker_value.split("tcp://127.0.0.1:")[1].split(",")[0])
    _wait_until(
        lambda: not _port_accepts(port), _HANG_GUARD_SECONDS, "the acceptor closing"
    )
