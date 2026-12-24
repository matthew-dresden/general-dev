"""The git credential of one account: what is asked of this machine's helper and what is
said.

`devcontainer_config.gitcreds` asks this machine's git credential helper for each
account a profile names, renders the `~/.git-credentials` document of the answers, and
keeps every secret out of an argument list, a repr and a message.
`tests/test_gitcreds_profile.py` covers which accounts are asked for and in what order,
and the `gh` token. These cases cover the document, the exact words an operator reads
when an account cannot be resolved, and where a secret may not be.

Every test runs against a fake runner: no git, no network.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence

import pytest
from devcontainer_config import gitcreds, hostcreds

_HOST = "github.com"
_SECRETS = {
    "personal-user": "personal-secret-value",
    "work_user": "work-secret-value",
}
_REMEDY = (
    "on this machine (for example run git ls-remote on one of its private "
    "repositories, "
    "or gh auth login), then retry."
)


def _answering(stdout: str, code: int = 0, stderr: str = "") -> hostcreds.Runner:
    def runner(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, code, stdout, stderr)

    return runner


def test_no_secret_is_ever_placed_on_an_argv() -> None:
    seen: list[list[str]] = []

    def runner(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        seen.append(list(argv))
        user = (stdin or "").split("username=", 1)[1].splitlines()[0]
        return subprocess.CompletedProcess(
            argv, 0, f"username={user}\npassword={_SECRETS[user]}\n", ""
        )

    accounts = gitcreds.resolve_profile_accounts(_HOST, tuple(_SECRETS), runner)

    assert [account.secret for account in accounts] == list(_SECRETS.values())
    assert seen == [["git", "credential", "fill"]] * 2
    for argv in seen:
        for secret in _SECRETS.values():
            assert all(secret not in part for part in argv)


def test_an_account_never_shows_its_secret_in_its_repr() -> None:
    account = gitcreds.Account("someone", "the-secret")
    assert "the-secret" not in repr(account)


def test_the_credentials_file_has_one_line_per_account() -> None:
    text = gitcreds.render_credentials(
        _HOST,
        [
            gitcreds.Account("personal-user", "a:b@c/d"),
            gitcreds.Account("work_user", "plain"),
        ],
    )
    assert (
        text
        == "https://personal-user:a%3Ab%40c%2Fd@github.com\nhttps://work_user:plain@github.com\n"
    )


def test_the_not_a_bare_host_message_is_exact() -> None:
    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.resolve_profile_accounts("a/b", ("one-user",), _answering(""))
    assert (
        str(raised.value)
        == "'a/b' is not a bare hostname (no scheme, path, port or user)"
    )


def test_the_missing_account_message_is_exact() -> None:
    runner = _answering("", code=128, stderr="fatal: nothing\n")

    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.resolve_profile_accounts(_HOST, ("one-user",), runner)

    assert str(raised.value) == (
        "no credential for one-user on github.com: fatal: nothing. "
        f"Sign one-user in to github.com {_REMEDY}"
    )


def test_an_answer_without_a_password_is_refused_with_an_exact_message() -> None:
    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.resolve_profile_accounts(
            _HOST, ("one-user",), _answering("username=one-user\n")
        )

    assert str(raised.value) == (
        "the credential helper gave no complete credential for one-user on "
        f"github.com. Sign one-user in to github.com {_REMEDY}"
    )


def test_an_answer_for_another_account_has_an_exact_message() -> None:
    runner = _answering("username=wanted-not\npassword=x\n")

    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.resolve_profile_accounts(_HOST, ("wanted",), runner)

    assert str(raised.value) == (
        "asked for wanted on github.com, the credential helper answered for another "
        "account. "
        f"Sign wanted in to github.com {_REMEDY}"
    )


def test_a_secret_containing_equals_signs_is_kept_whole() -> None:
    accounts = gitcreds.resolve_profile_accounts(
        _HOST, ("u",), _answering("username=u\npassword=a=b==\n")
    )

    assert accounts == [gitcreds.Account("u", "a=b==")]
