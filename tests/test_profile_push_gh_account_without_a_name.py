"""A `gh` account that no command can name is told to the person, and never run.

The collector prints the name of an account of `hosts.yml` only when it is a GitHub user
name, and `(unrecognized)` otherwise (`tests/test_profile_state_names.py`). A pasted
token can be the key of an account, and so can any string a person types into the file.
`gh auth logout --user <name>` is how a push signs `gh` out of an account the profile
does not declare, and no `<name>` can be given for such an entry: the word
`(unrecognized)` is not its name, and its name is not something to put on a command
line. So a push that finds one stops before its first step and says what to do, and the
verification says the same in place of "push the profile again", which cannot help.

The container is a folder and runs the real scripts (`profile_push_support`). Its `gh`
refuses to sign out an account that is not signed in, as `gh` does as recalled, so a
push that did run the command would fail at it with another message, and one that
skipped the account would go on and succeed: each is a different result from the
refusal, and each case reads which it got.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest
from profile_push_support import (
    FakeContainer,
    FakeMac,
    a_container,
    a_mac,
    module,
    profile_of,
    push_profile,
    said_in,
    with_gh_account,
)
from push_wire_support import machines, profile_on_disk, run_profile_command
from token_samples_support import a_github_token

PUSH = "profile-push"
VERIFY = "profile-verify"
CREDENTIALS = ".git-credentials"
GH_HOSTS_FILE = ".config/gh/hosts.yml"
HOSTS_ITEM = "no undeclared token in ~/.config/gh/hosts.yml"
OTHER_HOSTS_ITEM = "no undeclared token in another host of ~/.config/gh/hosts.yml"
CREDENTIALS_ITEM = "no undeclared token in ~/.git-credentials"
NAMELESS = "gh.accounts (unrecognized)"
NAMELESS_GIT = "git.accounts (unrecognized)"

# What a name that no command can use is made of, by what it is: a token of each of two
# shapes, and a string that is no token and is no user name either.
NAMES: dict[str, Callable[[], str]] = {
    "a classic token": lambda: a_github_token("ghs_"),
    "a fine-grained token": lambda: a_github_token("github_pat_"),
    "a string with a space": lambda: "has space",
}


def _refusal(profile_name: str) -> str:
    return (
        "an account of the container's gh hosts.yml is named by something that is not "
        "a GitHub user name, such as a token, so no gh command can name it, and "
        "nothing was changed: remove that entry from ~/.config/gh/hosts.yml in the "
        f"container by hand, or run `make rebuild PROFILE={profile_name}`, which "
        "recreates the container, keeps the volumes that outlive a rebuild and pushes "
        "the profile again"
    )


def _by_hand(items: str, profile_name: str) -> list[str]:
    """The lines the verification prints for `items` when only the person or a rebuild
    can clear them."""
    return [
        f"For {items}: remove that entry from ~/.config/gh/hosts.yml in the container "
        "by hand, or rebuild, then check again:",
        f"  make rebuild PROFILE={profile_name}",
        f"  make verify-container PROFILE={profile_name}",
    ]


def _remedies(err: str) -> list[str]:
    """The lines of standard error after the line that counts the failed checks."""
    lines = err.splitlines()
    counts = [
        n for n, line in enumerate(lines) if re.fullmatch(r"\d+ checks? failed", line)
    ]
    assert len(counts) == 1, lines
    return lines[counts[0] + 1 :]


def _files_of(container: FakeContainer) -> dict[Path, bytes]:
    """Every file under the container's folder and what it holds."""
    return {
        path: path.read_bytes() for path in container.root.rglob("*") if path.is_file()
    }


def _a_container_with_an_account_named(
    tmp_path: Path, name: str
) -> tuple[FakeContainer, FakeMac, str]:
    """A container the fixture profile was pushed into and then given a `gh` account
    named `name`: it, the Mac that pushed it, and the account's token."""
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    push_profile(profile_of(), container, mac)
    return container, mac, with_gh_account(container, name)


@pytest.mark.parametrize("label", sorted(NAMES))
@pytest.mark.parametrize("gh", [True, False], ids=["gh-declared", "gh-not-declared"])
def test_a_push_stops_before_its_first_step_when_a_gh_account_has_no_usable_name(
    tmp_path: Path, label: str, gh: bool
) -> None:
    """Whether or not the profile has the push run `gh`: the entry is one a push cannot
    clear, and the person is told so at the push and not by a later verification."""
    name = NAMES[label]()
    profile = profile_of((("github", "gh"), gh))
    container, mac, token = _a_container_with_an_account_named(tmp_path, name)
    saved = _files_of(container)
    before = len(container.calls)

    with pytest.raises(module("profile_push").PushError) as raised:
        push_profile(profile, container, mac)

    message = str(raised.value)
    assert message == _refusal(profile.name)
    assert name not in message
    assert token not in message
    assert _files_of(container) == saved, "it changed a file of the container"
    ran = container.calls[before:]
    assert ran, "the push did not even read the container"
    assert not [call for call in ran if call.argv[:1] == ("gh",)], "it ran gh"


@pytest.mark.parametrize("label", ["a classic token", "a fine-grained token"])
def test_the_command_fails_with_what_to_do_and_prints_no_part_of_the_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    label: str,
) -> None:
    name = NAMES[label]()
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    run_profile_command(monkeypatch, capsys, world.wire, PUSH, profile_file=profile)
    with_gh_account(world.container, name)

    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, PUSH, profile_file=profile
    )

    assert code != 0
    assert _refusal("demo") in err
    heard = "\n".join([out, err, world.wire.argv_text(), world.container.argv_text()])
    assert not said_in({"the name": name}, heard)


@pytest.mark.parametrize(
    ("label", "items"),
    [
        ("a classic token", f"{HOSTS_ITEM}, {NAMELESS}"),
        ("a string with a space", NAMELESS),
    ],
)
def test_the_verification_says_to_remove_the_entry_by_hand_or_rebuild(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    label: str,
    items: str,
) -> None:
    """A push cannot clear this one, so its finding is not sent to the push, and a token
    that names the account is the same entry, so its finding goes with it."""
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    run_profile_command(monkeypatch, capsys, world.wire, PUSH, profile_file=profile)
    with_gh_account(world.container, NAMES[label]())

    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 1
    assert _remedies(err) == _by_hand(items, "demo")
    assert "push the profile again" not in err


def test_the_verification_keeps_a_push_for_what_a_push_fixes_beside_the_by_hand_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    run_profile_command(monkeypatch, capsys, world.wire, PUSH, profile_file=profile)
    with_gh_account(world.container, "has space")
    world.container.path(".aws/config").unlink()

    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 1
    assert _remedies(err) == [
        "For aws config: push the profile again, then check again:",
        "  make push-creds PROFILE=demo",
        "  make verify-container PROFILE=demo",
        *_by_hand(NAMELESS, "demo"),
    ]


def test_a_container_with_every_kind_of_finding_has_each_in_the_group_that_clears_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A push refuses while the nameless account is there, so the finding it shares
    `hosts.yml` with goes with it to the person. An undeclared account of `github.com`
    and a line of the credentials file are still a push's, once the entry is gone, and a
    token in another host's block is a rebuild's."""
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    run_profile_command(monkeypatch, capsys, world.wire, PUSH, profile_file=profile)
    container = world.container
    with_gh_account(container, a_github_token("ghr_"))
    with_gh_account(container, "stranger")
    container.write(
        GH_HOSTS_FILE,
        container.read(GH_HOSTS_FILE)
        + f"ghe.example.invalid:\n    oauth_token: {a_github_token('gho_')}\n",
    )
    container.write(
        CREDENTIALS,
        container.read(CREDENTIALS)
        + f"https://old-user:{a_github_token('ghs_')}@github.com\n",
    )

    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 1
    assert _remedies(err) == [
        f"For {CREDENTIALS_ITEM}, gh.accounts stranger, git.accounts old-user: "
        "push the profile again, then check again:",
        "  make push-creds PROFILE=demo",
        "  make verify-container PROFILE=demo",
        f"For {OTHER_HOSTS_ITEM}: only a rebuild applies it, then check again:",
        "  make rebuild PROFILE=demo",
        "  make verify-container PROFILE=demo",
        *_by_hand(f"{HOSTS_ITEM}, {NAMELESS}", "demo"),
    ]


def test_a_git_account_that_has_no_usable_name_is_still_a_push_to_fix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A push writes the credentials file whole, so a line that names no account is
    gone after it. Only an account of `gh` has no command to name it."""
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    run_profile_command(monkeypatch, capsys, world.wire, PUSH, profile_file=profile)
    token = a_github_token("ghs_")
    world.container.write(
        CREDENTIALS,
        world.container.read(CREDENTIALS)
        + f"https://{token}:x-oauth-basic@github.com\n",
    )

    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 1
    assert _remedies(err) == [
        f"For {CREDENTIALS_ITEM}, {NAMELESS_GIT}: push the profile again, then check "
        "again:",
        "  make push-creds PROFILE=demo",
        "  make verify-container PROFILE=demo",
    ]
    run_profile_command(monkeypatch, capsys, world.wire, PUSH, profile_file=profile)
    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )
    assert code == 0, err
