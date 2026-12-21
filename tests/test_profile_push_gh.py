"""The `gh` half of a profile push: every account signed in, the default active, tokens on stdin.

`gh` is signed in as every account of a profile that says `gh: true`, through
`gh auth login --with-token --insecure-storage` with the token on stdin, one call for each account,
the default last so that it is the active one. The token comes from `gh auth token --user` on the
Mac, which runs without the token variables `gh` reads in place of its own sign-in, since one of
them would answer for every account. A profile that says `gh: false` leaves no `hosts.yml`, and an
account the profile drops is signed out. The file is mode 600 whatever `gh` made it.

`gh` itself is a stand-in in the container folder (`profile_push_support`), which keeps `hosts.yml`
in the shape `gh` does, so the cases read the file the push produced.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from profile_push_support import (
    a_container,
    a_mac,
    module,
    profile_of,
    push_profile,
    sentinel,
    verify_profile,
)

_LOGIN = ("gh", "auth", "login", "--with-token", "--insecure-storage", "--hostname", "github.com")


def _signed_in(hosts: str) -> tuple[list[str], str]:
    """The accounts under `users:` in a `hosts.yml` and the active one."""
    users: list[str] = []
    active = ""
    inside = False
    for line in hosts.splitlines():
        if line.startswith("    users:"):
            inside = True
        elif line.startswith("    ") and not line.startswith("     "):
            inside = False
            if line.startswith("    user:"):
                active = line.split(":", 1)[1].strip()
        elif inside and line.startswith("        ") and not line.startswith("         "):
            users.append(line.strip().rstrip(":"))
    return users, active


@pytest.mark.parametrize("default", ["personal-user", "work-user"])
def test_hosts_yml_holds_every_account_with_the_default_active_and_tokens_only_on_stdin(
    tmp_path: Path, default: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = "work-user" if default == "personal-user" else "personal-user"
    profile = profile_of(
        (("github", "default"), default), (("github", "orgs"), {"example-org": other})
    )
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    environment_token = sentinel("environment-token")
    monkeypatch.setenv("GH_TOKEN", environment_token)
    monkeypatch.setenv("GITHUB_TOKEN", environment_token)

    report = push_profile(profile, container, mac)

    users, active = _signed_in(container.read(".config/gh/hosts.yml"))
    assert sorted(users) == ["personal-user", "work-user"]
    assert active == default
    logins = [call for call in container.calls if call.argv == _LOGIN]
    assert [call.stdin for call in logins] == [
        values[f"gh-{other}"] + "\n",
        values[f"gh-{default}"] + "\n",
    ], "each account is signed in with its own token on stdin, the default last"
    for user in ("personal-user", "work-user"):
        assert container.stdin_holding(values[f"gh-{user}"]) == [
            call for call in logins if call.stdin == values[f"gh-{user}"] + "\n"
        ]
    tokens = [call for call in mac.calls if call.argv[:3] == ("gh", "auth", "token")]
    assert sorted(call.argv for call in tokens) == [
        ("gh", "auth", "token", "--hostname", "github.com", "--user", account)
        for account in ("personal-user", "work-user")
    ]
    for call in tokens:
        assert call.env is not None
        assert "GH_TOKEN" not in call.env and "GITHUB_TOKEN" not in call.env, (
            "a token variable of the Mac would answer for every account"
        )
    exposed = "\n".join([container.argv_text(), mac.argv_text(), *report.lines()])
    assert not any(values[f"gh-{user}"] in exposed for user in ("personal-user", "work-user"))
    assert environment_token not in container.argv_text() + "".join(
        call.stdin or "" for call in container.calls
    )


def test_a_failed_login_names_the_account_and_never_the_token(tmp_path: Path) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    container.gh_tokens = {}
    (container.root / "gh-tokens.json").write_text("{}", encoding="utf-8")

    with pytest.raises(module("profile_push").PushError) as raised:
        push_profile(profile_of(), container, mac)

    message = str(raised.value)
    assert "gh sign-in" in message and "work-user" in message
    assert not any(value in message for value in values.values())


def test_gh_false_removes_hosts_yml(tmp_path: Path) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    push_profile(profile_of(), container, mac)
    assert container.path(".config/gh/hosts.yml").is_file()
    tokens_asked = len([call for call in mac.calls if call.argv[:3] == ("gh", "auth", "token")])

    report = push_profile(profile_of((("github", "gh"), False)), container, mac)

    assert not container.path(".config/gh/hosts.yml").exists()
    assert any("gh" in item for item in report.removed)
    assert len([call for call in mac.calls if call.argv[:3] == ("gh", "auth", "token")]) == (
        tokens_asked
    ), "no token is asked for when gh is not signed in"
    assert not [call for call in container.calls[-1:] if call.argv == _LOGIN]
    assert verify_profile(profile_of((("github", "gh"), False)), container).ok


def test_hosts_yml_mode_is_600(tmp_path: Path) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)

    push_profile(profile_of(), container, mac)

    assert container.mode(".config/gh/hosts.yml") == 0o600, (
        "gh made it 644 in this container, so the push has to set the mode"
    )
    container.path(".config/gh/hosts.yml").chmod(0o644)
    problems = [
        (item.item, item.problem) for item in verify_profile(profile_of(), container).findings
    ]
    assert problems == [("gh hosts file", "has the wrong mode")]


def test_an_account_dropped_from_the_profile_is_signed_out(tmp_path: Path) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    push_profile(profile_of(), container, mac)
    only_personal = profile_of(
        (
            ("github", "accounts"),
            {"personal-user": {"name": "Personal User", "email": "p@example.com"}},
        ),
        (("github", "orgs"), {}),
    )

    report = push_profile(only_personal, container, mac)

    users, active = _signed_in(container.read(".config/gh/hosts.yml"))
    assert users == ["personal-user"] and active == "personal-user"
    assert any("work-user" in item for item in report.removed)
    assert [call.argv for call in container.calls if call.argv[:3] == ("gh", "auth", "logout")] == [
        ("gh", "auth", "logout", "--hostname", "github.com", "--user", "work-user")
    ]
    assert verify_profile(only_personal, container).ok
