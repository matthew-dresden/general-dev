"""The relay listener's identity-token fetch and handshake check, run rather than read.

`tests/test_relay_listener_script.py` pins the listener's shape from its source text.
This module loads the script as a module and runs two of its functions:

- `fetch_identity_token` against a real HTTP server on the loopback interface standing
  in for the instance metadata endpoint: the token it returns, the `Metadata` header it
  sends, the bounded retries when the endpoint keeps failing, and the refusal to read
  anything but an `http` URL, so a `file` URL can never be what the fetch opens.
- The RFC 6455 handshake check in `RelayWebSocket`, against a fake socket that answers
  with an accept value computed independently from the key the client sent: the RFC's
  own sample, a correct answer, and a wrong one.

Nothing leaves the machine, and the retry backoff is replaced by a no-op so a failing
endpoint costs no waiting.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from script_loader import load_module

_LISTENER = (
    Path(__file__).resolve().parent.parent
    / "provider"
    / "azure"
    / "modules"
    / "compute"
    / "gd-relay-listener.py"
)
_WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_RFC_SAMPLE_KEY = "dGhlIHNhbXBsZSBub25jZQ=="
_RFC_SAMPLE_ACCEPT = "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
# The field of the IMDS identity answer that carries the token, named once: the
# stand-in answers with it and the pins read it.
_IDENTITY_FIELD = "access_token"
_ATTEMPTS = 3
_SERVER_SHUTDOWN_SECONDS = 10.0


@pytest.fixture
def listener(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    module = load_module(_LISTENER)
    monkeypatch.setattr(module, "IMDS_ATTEMPTS", _ATTEMPTS)
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    return module


# ---------------------------------------------------------------------------
# fetch_identity_token
# ---------------------------------------------------------------------------


class _Imds:
    """What the stand-in metadata endpoint answers, and what it was asked."""

    def __init__(self) -> None:
        self.status = 200
        self.body = b""
        self.url = ""
        self.requests: list[tuple[str, str | None]] = []


@pytest.fixture
def imds() -> Iterator[_Imds]:
    state = _Imds()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state.requests.append((self.path, self.headers.get("Metadata")))
            self.send_response(state.status)
            self.send_header("Content-Length", str(len(state.body)))
            self.end_headers()
            self.wfile.write(state.body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}/token"
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=_SERVER_SHUTDOWN_SECONDS)


def test_the_token_the_endpoint_issues_is_returned_with_the_metadata_header_sent(
    listener: ModuleType, imds: _Imds, monkeypatch: pytest.MonkeyPatch
) -> None:
    imds.body = json.dumps({_IDENTITY_FIELD: "issued-token"}).encode("utf-8")
    monkeypatch.setattr(listener, "IMDS_IDENTITY_URL", imds.url)
    assert listener.fetch_identity_token() == "issued-token"
    assert imds.requests == [("/token", "true")]


def test_an_endpoint_that_keeps_failing_is_retried_then_raises(
    listener: ModuleType, imds: _Imds, monkeypatch: pytest.MonkeyPatch
) -> None:
    imds.status = 500
    monkeypatch.setattr(listener, "IMDS_IDENTITY_URL", imds.url)
    with pytest.raises(RuntimeError, match=f"after {_ATTEMPTS} attempts"):
        listener.fetch_identity_token()
    assert len(imds.requests) == _ATTEMPTS


def test_an_answer_without_a_token_is_not_accepted(
    listener: ModuleType, imds: _Imds, monkeypatch: pytest.MonkeyPatch
) -> None:
    imds.body = json.dumps({_IDENTITY_FIELD: ""}).encode("utf-8")
    monkeypatch.setattr(listener, "IMDS_IDENTITY_URL", imds.url)
    with pytest.raises(RuntimeError, match="identity token unavailable"):
        listener.fetch_identity_token()


def test_a_file_url_is_refused_rather_than_read(
    listener: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token_file = tmp_path / "token.json"
    token_file.write_text(
        json.dumps({_IDENTITY_FIELD: "read-from-disk"}), encoding="utf-8"
    )
    monkeypatch.setattr(listener, "IMDS_IDENTITY_URL", token_file.as_uri())
    with pytest.raises(RuntimeError, match="identity token unavailable"):
        listener.fetch_identity_token()


# ---------------------------------------------------------------------------
# The RFC 6455 handshake check
# ---------------------------------------------------------------------------


def _accept_for(request_head: bytes) -> str:
    """The accept value a correct server derives from the key in `request_head`."""
    key = next(
        line.split(b": ", 1)[1].decode("ascii")
        for line in request_head.split(b"\r\n")
        if line.startswith(b"Sec-WebSocket-Key: ")
    )
    digest = hashlib.sha1(
        (key + _WEBSOCKET_GUID).encode("ascii"), usedforsecurity=False
    ).digest()
    return base64.b64encode(digest).decode("ascii")


class _ServerSocket:
    """A socket whose peer answers the upgrade with `accept` derived from the request.

    With `refusal`, the peer sends those bytes instead, as a relay that refuses the
    upgrade does.
    """

    def __init__(self, *, correct: bool, refusal: bytes | None = None) -> None:
        self._correct = correct
        self._refusal = refusal
        self._sent = b""
        self.closed = False

    def settimeout(self, _seconds: float) -> None:
        return

    def sendall(self, data: bytes) -> None:
        self._sent += data

    def recv(self, _size: int) -> bytes:
        if self._refusal is not None:
            return self._refusal
        accept = (
            _accept_for(self._sent) if self._correct else "AAAAAAAAAAAAAAAAAAAAAAAAAAA="
        )
        return (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        ).encode("ascii")

    def close(self) -> None:
        self.closed = True


def _dial(peer: _ServerSocket) -> Any:
    return lambda _host, _port, _timeout: peer


def test_the_accept_key_for_the_rfc_sample_key_is_the_rfc_sample_answer(
    listener: ModuleType,
) -> None:
    assert listener.websocket_accept_key(_RFC_SAMPLE_KEY) == _RFC_SAMPLE_ACCEPT


def test_a_correct_accept_value_completes_the_handshake(listener: ModuleType) -> None:
    peer = _ServerSocket(correct=True)
    listener.RelayWebSocket(
        "wss://relay.example/hc", None, timeout_seconds=1.0, dial=_dial(peer)
    )
    assert not peer.closed


def test_a_wrong_accept_value_fails_the_handshake_and_closes_the_socket(
    listener: ModuleType,
) -> None:
    peer = _ServerSocket(correct=False)
    with pytest.raises(ValueError, match="bad Sec-WebSocket-Accept"):
        listener.RelayWebSocket(
            "wss://relay.example/hc", None, timeout_seconds=1.0, dial=_dial(peer)
        )
    assert peer.closed


def test_a_refused_upgrade_raises_the_handshake_error_with_the_token_scrubbed(
    listener: ModuleType,
) -> None:
    """A relay that answers the upgrade with a status other than 101 is a handshake
    error.

    The status line and the response head are what the journal keeps, so neither may
    carry the connection's own token, which an error page can reflect back.
    """
    presented = "secret-token-value"
    head = f"HTTP/1.1 401 Unauthorized\r\nX-Reflected: {presented}\r\n\r\n"
    peer = _ServerSocket(correct=True, refusal=head.encode("ascii"))
    with pytest.raises(listener.RelayHandshakeError) as raised:
        listener.RelayWebSocket(
            "wss://relay.example/hc", presented, timeout_seconds=1.0, dial=_dial(peer)
        )
    error = raised.value
    assert error.status_line == "HTTP/1.1 401 Unauthorized"
    assert "X-Reflected: ***" in error.body
    assert presented not in str(error)
    assert "401 Unauthorized" in str(error)
    assert peer.closed
