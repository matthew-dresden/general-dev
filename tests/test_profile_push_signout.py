"""Signing an account out of a container stays in the container: it never reaches the
host.

A push signs `gh` out of an account the profile no longer declares. The container holds
a copy of the token the Mac holds for that account, so a sign-out that revokes the token
on GitHub ends the Mac's own sign-in too, and a sign-out clears git's saved credentials
for the host, which is the `~/.git-credentials` the push has just written. The push
therefore signs out with `--no-revoke` and writes nothing that a sign-out clears before
the last sign-out has run.

The `gh` stand-in (`profile_push_support`) has both effects of `gh auth logout`, so each
case reads them: `FakeGitHub` holds the tokens a sign-out revoked, and
`FakeMac.token_is_valid` is the Mac's own sign-in judged by it. The stand-in's own two
cases come first, since every other case here is only as good as the model they pin.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
from gd_kit.profile import Profile
from profile_push_support import (
    PROJECT,
    ContainerCall,
    Edit,
    FakeContainer,
    a_container,
    a_mac,
    module,
    profile_of,
    push_profile,
    said_in,
    verify_profile,
)
from profile_support import TEMPLATES

_HOST = "github.com"
_LOGOUT = ("gh", "auth", "logout")
_PERSONAL = "personal-user"
_WORK = "work-user"
_EXTRA = "extra-user"


def _accounts(*users: str) -> Edit:
    return (
        ("github", "accounts"),
        {
            user: {"name": user.title(), "email": f"{user}@example.com"}
            for user in users
        },
    )


def _orgs(routes: dict[str, str]) -> Edit:
    return (("github", "orgs"), routes)


def _three_accounts() -> Profile:
    return profile_of(
        _accounts(_PERSONAL, _WORK, _EXTRA),
        _orgs({"example-org": _WORK, "other-org": _EXTRA}),
    )


def _only_personal() -> Profile:
    return profile_of(_accounts(_PERSONAL), _orgs({}))


def _without_work() -> Profile:
    return profile_of(_accounts(_PERSONAL, _EXTRA), _orgs({"other-org": _EXTRA}))


def _logouts(container: FakeContainer) -> list[ContainerCall]:
    return [call for call in container.calls if call.argv[:3] == _LOGOUT]


def _credential_users(container: FakeContainer) -> list[str]:
    """The user of each line of `~/.git-credentials`, in the order of the lines."""
    return [
        unquote(urlsplit(line).username or "")
        for line in container.read(".git-credentials").splitlines()
    ]


@pytest.mark.parametrize(
    "flags", [(), ("--no-revoke",)], ids=["revoking", "local-only"]
)
def test_the_stand_in_models_both_effects_of_a_sign_out(
    tmp_path: Path, flags: tuple[str, ...]
) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    push_profile(profile_of(), container, mac)
    assert sorted(_credential_users(container)) == [_PERSONAL, _WORK]
    assert mac.token_is_valid(_WORK, container.github)

    done = container(
        ("gh", "auth", "logout", "--hostname", _HOST, "--user", _WORK, *flags)
    )

    assert done.returncode == 0, done.stderr
    still_valid = "--no-revoke" in flags
    assert mac.token_is_valid(_WORK, container.github) is still_valid, (
        "a sign-out revokes the token unless it is given --no-revoke"
    )
    assert mac.token_is_valid(_PERSONAL, container.github), (
        "only the account named is revoked"
    )
    assert container.read(".git-credentials") == "", (
        "every sign-out, with the flag or without it, removes the host's saved "
        "credentials"
    )


def test_the_stand_in_refuses_an_account_that_is_not_signed_in(tmp_path: Path) -> None:
    """`gh auth logout --user <name>` for an account that is not logged in is an error
    and changes nothing. That is `gh`'s behavior as recalled, with nothing here that
    could run `gh auth` to confirm it, so no case depends on the wording, only on the
    refusal."""
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    push_profile(profile_of(), container, mac)
    saved = container.read(".git-credentials")

    done = container(
        ("gh", "auth", "logout", "--hostname", _HOST, "--user", "nobody-user")
    )

    assert done.returncode != 0
    assert "not logged in" in done.stderr
    assert container.read(".git-credentials") == saved, "a refused sign-out changed it"
    assert mac.token_is_valid(_WORK, container.github)
    assert mac.token_is_valid(_PERSONAL, container.github)


def test_the_stand_in_refuses_a_token_that_a_sign_out_revoked(tmp_path: Path) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    push_profile(profile_of(), container, mac)
    container(("gh", "auth", "logout", "--hostname", _HOST, "--user", _WORK))

    done = container(
        (
            "gh",
            "auth",
            "login",
            "--with-token",
            "--insecure-storage",
            "--hostname",
            _HOST,
        ),
        values[f"gh-{_WORK}"] + "\n",
    )

    assert done.returncode == 1
    assert "HTTP 401" in done.stderr


def test_the_sign_out_step_is_the_local_only_form_and_its_error_is_quoted(
    tmp_path: Path,
) -> None:
    push = module("profile_push")
    mac, values = a_mac()
    container = a_container(tmp_path, values)

    step = push.GhLogout(_HOST, _WORK).prepare(push.Context(mac, container))

    assert step.argv == (
        "gh",
        "auth",
        "logout",
        "--no-revoke",
        "--hostname",
        _HOST,
        "--user",
        _WORK,
    ), "without --no-revoke gh revokes the token, which the Mac holds a copy of"
    assert step.stdin is None, "a sign-out is given no token"
    assert step.tool_may_echo_value is False, (
        "so the first line of what gh says is shown when it fails"
    )


def test_a_push_signs_every_account_it_drops_out_with_no_revoke(tmp_path: Path) -> None:
    mac, values = a_mac(accounts=(_EXTRA,))
    container = a_container(tmp_path, values)
    push_profile(_three_accounts(), container, mac)

    push_profile(_only_personal(), container, mac)

    assert [call.argv for call in _logouts(container)] == [
        ("gh", "auth", "logout", "--no-revoke", "--hostname", _HOST, "--user", account)
        for account in (_EXTRA, _WORK)
    ]


def test_the_report_lists_each_sign_out_as_removed_and_never_as_written(
    tmp_path: Path,
) -> None:
    mac, values = a_mac(accounts=(_EXTRA,))
    container = a_container(tmp_path, values)
    push_profile(_three_accounts(), container, mac)

    report = push_profile(_only_personal(), container, mac)

    assert [item for item in report.removed if item.startswith("gh sign-out ")] == [
        f"gh sign-out {_EXTRA}",
        f"gh sign-out {_WORK}",
    ]
    assert not [item for item in report.written if item.startswith("gh sign-out ")]


def test_a_push_that_drops_an_account_leaves_the_hosts_token_valid(
    tmp_path: Path,
) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    push_profile(profile_of(), container, mac)

    push_profile(_only_personal(), container, mac)

    assert container.github.revoked() == frozenset(), "no token was revoked on GitHub"
    for user in (_PERSONAL, _WORK):
        assert mac.token_is_valid(user, container.github), (
            f"the sign-in of {user} on this machine must outlive the push"
        )


def test_an_account_dropped_and_declared_again_signs_in_with_its_own_token(
    tmp_path: Path,
) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    push_profile(profile_of(), container, mac)
    push_profile(_only_personal(), container, mac)

    push_profile(profile_of(), container, mac)

    assert verify_profile(profile_of(), container).ok
    assert sorted(_credential_users(container)) == [_PERSONAL, _WORK]


def test_one_push_that_drops_an_account_keeps_the_git_credentials_of_every_other(
    tmp_path: Path,
) -> None:
    mac, values = a_mac(accounts=(_EXTRA,))
    container = a_container(tmp_path, values)
    push_profile(_three_accounts(), container, mac)
    assert sorted(_credential_users(container)) == [_EXTRA, _PERSONAL, _WORK]

    push_profile(_without_work(), container, mac)

    assert sorted(_credential_users(container)) == [_EXTRA, _PERSONAL], (
        "the one push leaves a line for each account that remains and none for the one "
        "dropped"
    )
    credentials = container.read(".git-credentials")
    assert (
        values[f"git-{_PERSONAL}"] in credentials
        and values[f"git-{_EXTRA}"] in credentials
    )
    assert verify_profile(_without_work(), container).ok


def test_the_plan_signs_every_account_out_before_it_writes_the_git_credentials(
    tmp_path: Path,
) -> None:
    push = module("profile_push")
    mac, values = a_mac(accounts=(_EXTRA,))
    container = a_container(tmp_path, values)
    push_profile(_three_accounts(), container, mac)
    kept = _only_personal()
    settings = push.settings_for(kept, TEMPLATES)
    observed = module("profile_state").collect(kept, container, settings)

    planned = push.plan(kept, observed, settings, PROJECT)

    items = [operation.item for operation in planned.operations]
    sign_outs = [i for i, item in enumerate(items) if item.startswith("gh sign-out ")]
    sign_ins = [i for i, item in enumerate(items) if item.startswith("gh sign-in ")]
    writes = [i for i, item in enumerate(items) if item == "git credentials file"]
    assert len(sign_outs) == 2 and len(sign_ins) == 1 and len(writes) >= 1, items
    assert max(sign_outs) < max(writes), (
        "the credentials a sign-out removes must be written after the last sign-out, "
        "or again"
    )
    assert max(sign_outs) < min(sign_ins), "a sign-out never follows a sign-in"


def test_a_gh_that_does_not_know_no_revoke_fails_the_push_and_names_the_flag(
    tmp_path: Path,
) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    push_profile(profile_of(), container, mac)
    credentials = container.read(".git-credentials")
    hosts = container.read(".config/gh/hosts.yml")
    container.gh_unknown_flags = ("--no-revoke",)

    with pytest.raises(module("profile_push").PushError) as raised:
        push_profile(_only_personal(), container, mac)

    message = str(raised.value)
    assert f"gh sign-out {_WORK} failed (exit 1)" in message
    assert message.endswith("unknown flag: --no-revoke"), (
        "the sign-out is given no value, so the first line of what gh said is shown, "
        "and no more"
    )
    assert not said_in(values, message)
    assert len(_logouts(container)) == 1, "the push stops at the first step that fails"
    assert container.read(".git-credentials") == credentials, (
        "nothing was written before it"
    )
    assert container.read(".config/gh/hosts.yml") == hosts
    assert container.github.revoked() == frozenset()
