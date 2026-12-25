"""The Mac half of the git credentials of a profile: one credential for each named
account.

A profile names its accounts, so the Mac is asked for each by name, the default
included, and the Mac's own `credential.*` settings are never read. `gh auth token
--user` gives the token of one account for `gh`, and it runs without the variables `gh`
reads in place of its own sign-in. Every failure names the account and the remedy and
never a value. The `~/.config/git/config` text is `render_credential_config`, and
`gitcreds` no longer has a renderer of its own for it.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Mapping, Sequence

import pytest
from executable_support import MISSING_TOOL_ERRORS
from profile_push_support import FakeMac, module, sentinel

_HOST = "github.com"


def _mac(**tokens: str) -> FakeMac:
    return FakeMac(git=tokens, gh=tokens, keychain={}, aws={})


def test_gitcreds_has_no_renderer_of_the_credential_config_of_its_own() -> None:
    gitcreds = module("gitcreds")

    assert not hasattr(gitcreds, "render_config"), (
        "render_credential_config is the one renderer"
    )


def test_each_account_is_asked_for_by_name_in_the_order_given() -> None:
    gitcreds = module("gitcreds")
    assert hasattr(gitcreds, "resolve_profile_accounts"), (
        "resolve_profile_accounts does not exist"
    )
    first, second = sentinel("first"), sentinel("second")
    mac = _mac(**{"one-user": first, "two-user": second})

    accounts = gitcreds.resolve_profile_accounts(_HOST, ("two-user", "one-user"), mac)

    assert [(account.username, account.secret) for account in accounts] == [
        ("two-user", second),
        ("one-user", first),
    ]
    assert mac.asked_of_git() == [
        "protocol=https\nhost=github.com\nusername=two-user\n\n",
        "protocol=https\nhost=github.com\nusername=one-user\n\n",
    ]
    assert not [call for call in mac.calls if call.argv[:2] == ("git", "config")]
    assert all(
        call.env is not None
        and call.env["GIT_TERMINAL_PROMPT"] == "0"
        and call.env["GCM_INTERACTIVE"] == "false"
        for call in mac.calls
    )


def test_an_account_the_mac_has_no_credential_for_is_named_and_the_value_is_not() -> (
    None
):
    gitcreds = module("gitcreds")
    assert hasattr(gitcreds, "resolve_profile_accounts"), (
        "resolve_profile_accounts does not exist"
    )
    known = sentinel("known")
    mac = _mac(**{"one-user": known})

    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.resolve_profile_accounts(_HOST, ("one-user", "two-user"), mac)

    assert "two-user" in str(raised.value) and _HOST in str(raised.value)
    assert known not in str(raised.value)


def test_an_answer_for_another_account_is_refused() -> None:
    gitcreds = module("gitcreds")
    assert hasattr(gitcreds, "resolve_profile_accounts"), (
        "resolve_profile_accounts does not exist"
    )

    def other(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            list(argv), 0, "username=someone\npassword=x\n", ""
        )

    with pytest.raises(gitcreds.GitCredsError, match="one-user"):
        gitcreds.resolve_profile_accounts(_HOST, ("one-user",), other)


def test_a_host_that_is_not_a_bare_hostname_is_refused() -> None:
    gitcreds = module("gitcreds")
    assert hasattr(gitcreds, "resolve_profile_accounts"), (
        "resolve_profile_accounts does not exist"
    )

    with pytest.raises(gitcreds.GitCredsError, match="bare hostname"):
        gitcreds.resolve_profile_accounts("github.com/org", ("one-user",), _mac())


def test_token_of_one_account_comes_from_gh_with_its_name_on_the_command_line() -> None:
    gitcreds = module("gitcreds")
    assert hasattr(gitcreds, "resolve_gh_token"), "resolve_gh_token does not exist"
    token = sentinel("token")
    mac = _mac(**{"one-user": token})

    found = gitcreds.resolve_gh_token(_HOST, "one-user", mac)

    assert found == token
    (call,) = mac.calls
    assert call.argv == (
        "gh",
        "auth",
        "token",
        "--hostname",
        _HOST,
        "--user",
        "one-user",
    )
    assert call.stdin is None


def test_the_token_variables_of_the_mac_are_not_passed_to_gh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gitcreds = module("gitcreds")
    assert hasattr(gitcreds, "resolve_gh_token"), "resolve_gh_token does not exist"
    for name in (
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GH_ENTERPRISE_TOKEN",
        "GITHUB_ENTERPRISE_TOKEN",
    ):
        monkeypatch.setenv(name, sentinel(name))
    monkeypatch.setenv("KEPT_FOR_THE_CHILD", "kept")
    mac = _mac(**{"one-user": sentinel("token")})

    gitcreds.resolve_gh_token(_HOST, "one-user", mac)

    env = mac.calls[0].env
    assert env is not None and env["KEPT_FOR_THE_CHILD"] == "kept"
    for name in (
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GH_ENTERPRISE_TOKEN",
        "GITHUB_ENTERPRISE_TOKEN",
    ):
        assert name not in env, f"{name} would answer for every account"


def test_an_account_gh_has_no_token_for_is_named_with_the_remedy() -> None:
    gitcreds = module("gitcreds")
    assert hasattr(gitcreds, "resolve_gh_token"), "resolve_gh_token does not exist"

    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.resolve_gh_token(_HOST, "one-user", _mac())

    assert "one-user" in str(raised.value) and "gh auth login" in str(raised.value)


@pytest.mark.parametrize(
    "missing", MISSING_TOOL_ERRORS.values(), ids=list(MISSING_TOOL_ERRORS)
)
def test_a_missing_gh_binary_is_named(missing: Callable[[str], Exception]) -> None:
    gitcreds = module("gitcreds")
    assert hasattr(gitcreds, "resolve_gh_token"), "resolve_gh_token does not exist"

    def absent(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        raise missing(argv[0])

    with pytest.raises(gitcreds.GitCredsError, match="gh"):
        gitcreds.resolve_gh_token(_HOST, "one-user", absent)


def test_an_empty_token_is_never_a_token() -> None:
    gitcreds = module("gitcreds")
    assert hasattr(gitcreds, "resolve_gh_token"), "resolve_gh_token does not exist"

    def empty(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), 0, "\n", "")

    with pytest.raises(gitcreds.GitCredsError, match="one-user"):
        gitcreds.resolve_gh_token(_HOST, "one-user", empty)
