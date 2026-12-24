"""The resolver against an origin served over http that asks who is calling.

`tests/test_tool_ref.py` covers what is split out of the URL of origin and what is never
printed, over origins that are folders. What it cannot say is whether git, given what
the resolver hands it, gets in. These cases run the real resolver and the real git
against a host that answers 401 until the request carries credentials it allows
(`tests/tool_ref_support.py`, `HttpOrigin`), with the machine's credential helper in a
global git configuration the case writes, and so say what the server saw for each way a
clone URL can name its account:

- a user name and no password (`https://user@host/...`, the form Azure DevOps hands
  out): git needs the user name to ask the machine's helper for the password;
- a token as the user name and no password, which is in no argument of git or of any
  process git starts and which git does not send as a login with an empty password;
- a user name and a password, which is refused before git runs, so the host is never
  asked.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from urllib.parse import quote

import pytest
from gd_kit.runner import Runner, subprocess_runner
from gitfixtures import generated_root
from origin_password_cases import PASSWORD_REFUSAL
from tool_ref_support import (
    FLOOR,
    HttpOrigin,
    Origin,
    RecordingRunner,
    Resolved,
    secret_text,
    seeded_origin,
    tool_ref_module,
)


@pytest.fixture
def origin(tmp_path: Path) -> Origin:
    return seeded_origin(tmp_path)


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    return generated_root(tmp_path)


def a_helper_that_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, password: str
) -> None:
    """Configure git, for this process and what it starts, with a helper that answers
    `password`.

    The helper gives a password and no user name, so the account is the one the URL
    names.
    """
    config = tmp_path / f"gitconfig-{uuid.uuid4().hex}"
    config.write_text(
        f'[credential]\n\thelper = "!f() {{ echo password={password}; }}; f"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))


def resolved(url: str, cache: Path, runner: Runner = subprocess_runner) -> Resolved:
    resolution: Resolved = tool_ref_module().resolve(
        FLOOR, origin=url, cache_dir=cache, runner=runner
    )
    return resolution


def test_a_user_name_and_no_password_lets_the_machines_helper_give_the_password(
    origin: Origin, cache: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, password = f"user-{uuid.uuid4().hex}", secret_text()
    a_helper_that_holds(monkeypatch, tmp_path, password)
    runner = RecordingRunner()

    with HttpOrigin(origin, {user: password}) as server:
        resolution = resolved(server.url(user), cache, runner)

    assert resolution.kind == "tag"
    assert (user, password) in server.seen, (
        "git sent the helper's password for the named user"
    )
    assert not any(word.startswith("credential.helper") for word in runner.words()), (
        "the machine's helpers are the only source of the password, so none is dropped"
    )


def test_a_token_as_the_user_name_with_no_password_is_not_sent_with_an_empty_one(
    origin: Origin, cache: Path
) -> None:
    """The user name reaches git as a setting and not in the address, so git asks the
    machine's helpers for the password of that user and sends nothing before it has one.
    A host that would take the token with an empty password is not asked with it, and a
    token given as the user name fails at the host, since a token never belongs in the
    URL."""
    token = secret_text()

    with HttpOrigin(origin, {token: None}) as server:
        with pytest.raises(tool_ref_module().ToolRefError) as raised:
            resolved(server.url(token), cache)

    message = str(raised.value)
    assert message.startswith("ERROR: cannot read origin (")
    assert token not in message
    assert server.seen == [], (
        "git sent no credentials, the token as the user name included"
    )


def test_a_token_as_the_user_name_is_in_no_argument_of_git_or_of_what_git_starts(
    origin: Origin, cache: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git's own trace names every process it starts, with its arguments, the remote
    helper that makes the request among them."""
    token, password = secret_text(), secret_text()
    a_helper_that_holds(monkeypatch, tmp_path, password)
    trace = tmp_path / "git-trace.log"
    monkeypatch.setenv("GIT_TRACE", str(trace))
    runner = RecordingRunner()

    with HttpOrigin(origin, {token: password}) as server:
        resolution = resolved(server.url(token), cache, runner)

    assert resolution.kind == "tag"
    assert (token, password) in server.seen, "git still sent the token as the user name"
    assert runner.calls
    assert all(token not in word for word in runner.words())
    traced = trace.read_text(encoding="utf-8")
    assert "remote-http" in traced, "the trace holds the helper that asked the host"
    assert token not in traced


@pytest.mark.parametrize(
    "login",
    [
        "{uuid}@example.com",
        "name {uuid}",
        'quote"{uuid}',
        "back\\slash{uuid}",
        "percent%{uuid}",
    ],
    ids=["an at sign", "a space", "a quote", "a backslash", "a percent sign"],
)
def test_a_user_name_that_is_percent_encoded_in_origin_reaches_the_host_as_written(
    origin: Origin,
    cache: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    login: str,
) -> None:
    user, password = login.format(uuid=uuid.uuid4().hex), secret_text()
    a_helper_that_holds(monkeypatch, tmp_path, password)

    with HttpOrigin(origin, {user: password}) as server:
        resolution = resolved(server.url(quote(user, safe="")), cache)

    assert resolution.kind == "tag"
    assert (user, password) in server.seen


def test_a_user_name_and_a_password_in_origin_are_refused_and_the_host_is_never_asked(
    origin: Origin, cache: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, password, held = f"user-{uuid.uuid4().hex}", secret_text(), secret_text()
    a_helper_that_holds(monkeypatch, tmp_path, held)
    runner = RecordingRunner()

    with HttpOrigin(origin, {user: password}) as server:
        with pytest.raises(tool_ref_module().ToolRefError) as raised:
            resolved(server.url(f"{user}:{password}"), cache, runner)

    message = str(raised.value)
    assert message == PASSWORD_REFUSAL
    assert user not in message and password not in message
    assert runner.calls == [], "no git ran"
    assert server.seen == [], (
        "the host saw no request, with the password or with the helper's"
    )


def test_an_origin_with_no_user_info_is_asked_of_the_machines_helper_alone(
    origin: Origin, cache: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no user name there is none to give, so a host that needs one is refused by
    git's own message, which the resolver passes on and which holds no part of the
    user-info."""
    a_helper_that_holds(monkeypatch, tmp_path, secret_text())

    with HttpOrigin(origin, {"someone": secret_text()}) as server:
        with pytest.raises(tool_ref_module().ToolRefError) as raised:
            resolved(server.url(), cache)

    assert "cannot read origin" in str(raised.value)
    assert server.seen == []


@pytest.mark.parametrize(
    "login", ["{token}", "{token}@example.com"], ids=["plain", "an at sign"]
)
def test_a_login_the_host_refuses_names_no_part_of_the_user_info(
    origin: Origin, cache: Path, login: str
) -> None:
    token = secret_text()

    with HttpOrigin(origin, {}) as server:
        with pytest.raises(tool_ref_module().ToolRefError) as raised:
            resolved(server.url(quote(login.format(token=token), safe="")), cache)

    message = str(raised.value)
    assert token not in message
    assert message.startswith(
        f"ERROR: cannot read origin (http://127.0.0.1:{server.port}/"
    )
