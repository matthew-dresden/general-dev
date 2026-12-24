"""The git half of a profile push: credentials, the username rules, identity and the
include stanza.

A push writes `~/.git-credentials` from the values `git credential fill` gives on the
Mac, one line for the default account and one for each account an organization routes
to, and it asks for every account by name: the default is explicit, and nothing is read
from the Mac's own `credential.*` settings. `~/.config/git/config` is the text
`render_credential_config` returns, the identity files are what `render_identity`
returns, and the include stanza that makes the profile identity win is the last thing in
`~/.gitconfig`. Whatever the profile stops declaring is removed.

The container is a folder and every command runs for real in it
(`profile_push_support`), so a mode, a path and a text are read from the file system,
and the Mac answers with sentinels, so each case can say where a value may appear: in
the stdin of the step that writes it and nowhere else.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from profile_push_support import (
    PROJECT,
    a_container,
    a_mac,
    module,
    nothing_observed,
    profile_of,
    push_profile,
    verify_profile,
)
from profile_support import TEMPLATES, profile_module


def test_credentials_are_written_from_filled_values_at_push_time_only(
    tmp_path: Path,
) -> None:
    push = module("profile_push")
    profile = profile_of()
    mac, values = a_mac()
    container = a_container(tmp_path, values)

    planned = push.plan(profile, nothing_observed(), "{}\n", PROJECT)
    assert mac.calls == [] and container.calls == []
    assert not any(value in repr(planned) for value in values.values()), (
        "the plan names where each value comes from and holds none of them"
    )

    report = push_profile(profile, container, mac)

    credentials = container.read(".git-credentials")
    for user in ("personal-user", "work-user"):
        assert values[f"git-{user}"] in credentials
    writers = container.stdin_holding(values["git-personal-user"])
    assert len(writers) == 1 and ".git-credentials" in writers[0].argv
    assert container.stdin_holding(values["git-work-user"]) == writers

    kit = profile_module()
    rendered = [
        kit.render_credential_config(profile),
        *kit.render_identity(profile).values(),
        kit.render_aws_config(profile),
        push.managed_settings_text(
            profile, push.load_provider_template(TEMPLATES, "anthropic-oauth")
        ),
    ]
    elsewhere = "\n".join(
        [
            container.argv_text(),
            mac.argv_text(),
            "\n".join(report.lines()),
            repr(report),
            *rendered,
        ]
    )
    assert not any(value in elsewhere for value in values.values())


def test_the_default_username_is_explicit_and_per_org_rules_follow_the_profile(
    tmp_path: Path,
) -> None:
    profile = profile_of()
    mac, values = a_mac()
    container = a_container(tmp_path, values)

    push_profile(profile, container, mac)

    assert mac.asked_of_git() == [
        "protocol=https\nhost=github.com\nusername=personal-user\n\n",
        "protocol=https\nhost=github.com\nusername=work-user\n\n",
    ], "every account is asked for by name, the default first"
    config = container.read(".config/git/config")
    assert config == profile_module().render_credential_config(profile)
    assert (
        '[credential "https://github.com/example-org"]\n\tusername = work-user\n'
        in config
    )
    assert not [call for call in mac.calls if call.argv[:2] == ("git", "config")], (
        "the Mac's own credential settings are never read"
    )
    fills = [
        call for call in mac.calls if call.argv[:3] == ("git", "credential", "fill")
    ]
    assert all(
        call.env is not None and call.env["GIT_TERMINAL_PROMPT"] == "0"
        for call in fills
    )


def test_the_default_is_asked_for_by_name_whichever_account_it_is(
    tmp_path: Path,
) -> None:
    profile = profile_of(
        (("github", "default"), "work-user"),
        (("github", "orgs"), {"example-org": "personal-user"}),
    )
    mac, values = a_mac()

    push_profile(profile, a_container(tmp_path, values), mac)

    asked = mac.asked_of_git()
    assert asked[0] == "protocol=https\nhost=github.com\nusername=work-user\n\n"
    assert all("username=" in request for request in asked), (
        "no request leaves the account to the Mac's helper"
    )


def test_identity_files_and_the_include_stanza_are_written_last_in_gitconfig(
    tmp_path: Path,
) -> None:
    kit = profile_module()
    profile = profile_of()
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    own = "[user]\n\tname = Someone Else\n[core]\n\teditor = vi\n"
    container.write(".gitconfig", own, mode=0o644)

    push_profile(profile, container, mac)

    for relative, text in kit.render_identity(profile).items():
        assert container.read(relative) == text
    gitconfig = container.read(".gitconfig")
    assert gitconfig.startswith(own)
    assert gitconfig.endswith(kit.IDENTITY_STANZA)
    assert gitconfig.count(kit.IDENTITY_BEGIN_MARKER) == 1
    written = [call.argv[4] for call in container.calls if call.argv[3:4] == ("write",)]
    assert written.index(".gitconfig") > written.index(kit.IDENTITY_PATH), (
        "the include is added after the file it includes exists"
    )


def test_the_include_stanza_is_restored_when_gitconfig_was_rewritten(
    tmp_path: Path,
) -> None:
    kit = profile_module()
    profile = profile_of()
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    push_profile(profile, container, mac)

    def findings() -> list[str]:
        return [item.item for item in verify_profile(profile, container).findings]

    assert findings() == []

    container.write(".gitconfig", "[user]\n\tname = Rewritten By A Tool\n", mode=0o644)
    assert findings() == ["git include stanza"]

    container.write(
        ".gitconfig", kit.IDENTITY_STANZA + "[user]\n\tname = Later\n", mode=0o644
    )
    assert findings() == ["git include stanza"], (
        "the stanza is only right when it is last"
    )

    push_profile(profile, container, mac)

    assert findings() == []
    assert container.read(".gitconfig").endswith(kit.IDENTITY_STANZA)
    assert "name = Later" in container.read(".gitconfig")


def test_a_damaged_stanza_stops_the_push_before_anything_is_written(
    tmp_path: Path,
) -> None:
    kit = profile_module()
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    container.write(
        ".gitconfig", f"{kit.IDENTITY_BEGIN_MARKER}\n[user]\n\tname = Mine\n", 0o644
    )

    with pytest.raises(module("profile_push").PushError, match="git include stanza"):
        push_profile(profile_of(), container, mac)

    assert not [call for call in container.calls if call.argv[3:4] == ("write",)]
    assert container.read(".gitconfig").startswith(kit.IDENTITY_BEGIN_MARKER)


def test_an_account_dropped_from_the_profile_loses_its_identity_file_and_credential(
    tmp_path: Path,
) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    push_profile(profile_of(), container, mac)
    assert container.path(".config/git/identity-work-user").is_file()
    assert values["git-work-user"] in container.read(".git-credentials")
    asked_before = len(mac.asked_of_git())

    report = push_profile(profile_of((("github", "orgs"), {})), container, mac)

    assert not container.path(".config/git/identity-work-user").exists()
    credentials = container.read(".git-credentials")
    assert values["git-work-user"] not in credentials
    assert values["git-personal-user"] in credentials
    assert "git identity of work-user" in report.removed
    assert mac.asked_of_git()[asked_before:] == [
        "protocol=https\nhost=github.com\nusername=personal-user\n\n"
    ], "no credential is asked for an account the profile no longer routes to"
    assert "work-user" not in container.read(".config/git/profile-identity")
    assert "work-user" not in container.read(".config/git/config")
