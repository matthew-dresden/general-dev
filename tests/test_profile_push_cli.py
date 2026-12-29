"""`profile-push`, `profile-verify` and `profile-diff`: what `make push-creds`,
`make verify-container` and `make profile-diff` run, over a container and a Mac that
are fakes.

The engine they drive is `devcontainer_config.profile_push` and `profile_verify`, which
`tests/test_profile_push_*.py` cover. These cases pin the commands around it: the
options, what is printed and where, the exit status, and that no value of a credential
is anywhere a person or a log could read it. Each case plants the sentinels `FakeMac`
answers with (`tests/push_wire_support.py`) and asserts where they may appear: in the
standard input of the write that carries one, in the file that write makes, and nowhere
else. A command line, a report, an error and the Mac's own command lines are all places
they may not be.

A command that does not exist yet is argparse's exit code 2, so every case here fails on
its assertion about the exit code before the commands are written.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from gd_kit.profile.bundles import DEFAULT_BUNDLES
from profile_push_support import sentinel
from push_wire_support import (
    CONTAINER_ID,
    ROOT_USER,
    USER,
    Machines,
    machines,
    profile_on_disk,
    run_profile_command,
)

PUSH = "profile-push"
VERIFY = "profile-verify"
DIFF = "profile-diff"

SETTINGS = "/etc/claude-code/managed-settings.json"
HOSTCREDS_FRAGMENT = ".hostcreds/EXAMPLE_API_TOKEN.env"
GITCONFIG = ".gitconfig"

# One line of a diff: a mark, a section, and a name. A name may hold what a path holds.
DIFF_LINE = re.compile(r"^[+~-] [a-z.]+ \S+( \(needs a rebuild: .+\))?$")

# A container built from one release of the tooling, and a profile that pins another:
# the one difference only a rebuild changes, which a push reports and never writes.
_BUILT_WITH = "devcontainer--v2.0.0"
_PINNED_TO = "devcontainer--v2.0.1"


def _pinned_profile(tmp_path: Path) -> Path:
    """The fixture profile on disk, pinned to a release other than the one `_BUILT_WITH`
    names."""
    return profile_on_disk(tmp_path, (("tool_ref",), _PINNED_TO))


def _no_value_anywhere(world: Machines, *texts: str) -> None:
    """No sentinel is in any command line of either machine, or in any text the case
    collected."""
    for value in world.sentinels():
        assert value not in world.wire.argv_text(), "a value is on a command line"
        assert value not in world.container.argv_text()
        assert value not in world.container.output_text(), "a command printed a value"
        for text in texts:
            assert value not in text, "a value is in what the command printed"


def _pushed(
    world: Machines,
    profile: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> str:
    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, PUSH, profile_file=profile
    )
    assert code == 0, err
    return out


# ---------------------------------------------------------------------------
# profile-push
# ---------------------------------------------------------------------------


def test_a_push_writes_what_the_profile_declares_and_prints_names_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)

    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, PUSH, profile_file=profile
    )

    assert code == 0, err
    reported = out.splitlines()
    for item in (
        "secret EXAMPLE_API_TOKEN",
        "secret ZAI_API_KEY",
        "aws export example-dev",
        "git credentials file",
        "git credential config",
        "git include stanza",
        "aws config",
        "claude managed settings",
    ):
        assert f"wrote {item}" in reported, reported
    assert world.values["keychain-token"] in world.container.read(HOSTCREDS_FRAGMENT)
    assert world.values["git-work-user"] in world.container.read(".git-credentials")
    _no_value_anywhere(world, out, err)


def test_a_push_with_nothing_for_a_rebuild_ends_saying_the_profile_is_in_the_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)

    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, PUSH, profile_file=profile_on_disk(tmp_path)
    )

    assert code == 0, err
    assert out.splitlines()[-1] == "the profile is in the container"
    assert out.count("the profile is in the container") == 1


def test_a_push_with_entries_for_a_rebuild_says_so_in_its_last_line_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path, tool_ref=_BUILT_WITH)

    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, PUSH, profile_file=_pinned_profile(tmp_path)
    )

    assert code == 0, err
    lines = out.splitlines()
    assert (
        "tool ref: differs from the container's environment, which only a rebuild "
        "changes"
    ) in lines
    assert lines[-1] == (
        "the profile's files and credentials are in the container, and the entries "
        "listed above wait for a rebuild: make rebuild PROFILE=demo"
    )
    assert "the profile is in the container" not in out


def test_a_push_that_fails_prints_no_closing_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    world.mac.keychain.clear()

    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, PUSH, profile_file=profile_on_disk(tmp_path)
    )

    assert code == 1
    assert "in the container" not in out + err


def test_a_value_reaches_the_container_on_the_standard_input_of_its_one_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    _pushed(world, profile_on_disk(tmp_path), monkeypatch, capsys)

    for key, path in (
        ("keychain-token", HOSTCREDS_FRAGMENT),
        ("keychain-zai", ".hostcreds/ZAI_API_KEY.env"),
        ("git-personal-user", ".git-credentials"),
        ("git-work-user", ".git-credentials"),
    ):
        carriers = world.container.stdin_holding(world.values[key])
        assert [call.argv[4] for call in carriers] == [path], (key, carriers)
    for key in ("gh-personal-user", "gh-work-user"):
        (login,) = world.container.stdin_holding(world.values[key])
        assert login.argv[:3] == ("gh", "auth", "login"), (
            "the token goes to gh on its stdin"
        )


def test_every_container_command_runs_in_the_given_container_as_the_given_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    _pushed(world, profile_on_disk(tmp_path), monkeypatch, capsys)

    assert world.wire.docker, "the push ran nothing in the container"
    assert {call.container for call in world.wire.docker} == {CONTAINER_ID}
    assert {call.user for call in world.wire.docker} == {USER, ROOT_USER}
    as_root = [call for call in world.wire.docker if call.user == ROOT_USER]
    assert [call.inside[4] for call in as_root] == [SETTINGS], (
        "only the managed settings under /etc are written as root"
    )


def test_a_push_that_cannot_get_a_value_stops_naming_the_item_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    world.mac.keychain.clear()

    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, PUSH, profile_file=profile_on_disk(tmp_path)
    )

    assert code == 1
    assert err.startswith("ERROR: "), err
    assert "EXAMPLE_API_TOKEN" in err, "the item that could not be had is named"
    assert out == ""
    for written in (".hostcreds", ".git-credentials", ".config/git/config", GITCONFIG):
        assert not world.container.path(written).exists(), f"{written} was written"
    _no_value_anywhere(world, out, err)


def test_a_profile_that_is_not_valid_is_refused_before_either_machine_is_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path, (("schema",), 2))

    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, PUSH, profile_file=profile
    )

    assert code == 1
    assert "schema" in err and "profile.json" in err, err
    assert out == ""
    assert world.wire.docker == [] and world.mac.calls == []


def test_a_profile_file_that_is_not_there_is_refused_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    absent = tmp_path / "profiles" / "demo" / "profile.json"

    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, PUSH, profile_file=absent
    )

    assert code == 1
    assert str(absent) in err
    assert world.wire.docker == []


@pytest.mark.parametrize("command", [PUSH, VERIFY, DIFF])
def test_each_command_needs_a_profile_file_a_container_and_a_user(
    command: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = machines(tmp_path)

    code, out, err = run_profile_command(monkeypatch, capsys, world.wire, command)

    assert code == 2
    assert out == ""
    for option in ("--profile-file", "--container", "--user"):
        assert option in err, f"{command} does not say it needs {option}: {err}"
    assert world.wire.docker == []


# ---------------------------------------------------------------------------
# profile-verify
# ---------------------------------------------------------------------------


def test_verify_passes_every_item_of_a_container_that_was_just_pushed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    _pushed(world, profile, monkeypatch, capsys)

    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 0, err
    assert err == ""
    passed = out.splitlines()
    for item in ("secret EXAMPLE_API_TOKEN", "git include stanza", "gh active account"):
        assert f"PASS {item}" in passed, passed
    assert not [line for line in passed if not line.startswith("PASS ")], passed
    _no_value_anywhere(world, out, err)


def test_verify_names_each_failed_item_and_never_a_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    _pushed(world, profile, monkeypatch, capsys)
    world.container.path(HOSTCREDS_FRAGMENT).chmod(0o644)
    world.container.path(".aws/config").unlink()
    leftover = sentinel("leftover")
    world.container.write(
        ".hostcreds/OLD_SECRET.env", f"export OLD_SECRET='{leftover}'\n"
    )

    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 1
    failed = err.splitlines()
    assert "FAIL secret EXAMPLE_API_TOKEN: has the wrong mode" in failed, failed
    assert "FAIL aws config: is missing" in failed, failed
    assert (
        "FAIL secrets OLD_SECRET: is in the container and the profile does not declare "
        "it" in failed
    ), failed
    assert "PASS secret ZAI_API_KEY" in out.splitlines()
    assert "FAIL" not in out, (
        "a failure is on standard error, where a script looks for it"
    )
    assert leftover not in out + err
    _no_value_anywhere(world, out, err)


def _after_the_count(err: str) -> list[str]:
    """The lines of standard error after the line that counts the failed checks."""
    lines = err.splitlines()
    counts = [
        n for n, line in enumerate(lines) if re.fullmatch(r"\d+ checks? failed", line)
    ]
    assert len(counts) == 1, lines
    return lines[counts[0] + 1 :]


def test_verify_says_a_push_fixes_what_a_push_writes_and_a_rebuild_what_it_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    _pushed(world, profile, monkeypatch, capsys)
    world.container.path(HOSTCREDS_FRAGMENT).chmod(0o644)

    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 1
    assert _after_the_count(err) == [
        "For secret EXAMPLE_API_TOKEN: push the profile again, then check again:",
        "  make push-creds PROFILE=demo",
        "  make verify-container PROFILE=demo",
    ]


def test_verify_says_a_rebuild_fixes_a_bundle_the_container_lacks_and_a_push_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path, installed=())
    profile = profile_on_disk(tmp_path)
    _pushed(world, profile, monkeypatch, capsys)

    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 1
    failed = [line for line in err.splitlines() if line.startswith("FAIL bundle ")]
    assert failed, err
    items = ", ".join(line.removeprefix("FAIL ").partition(":")[0] for line in failed)
    assert _after_the_count(err) == [
        f"For {items}: only a rebuild applies it, then check again:",
        "  make rebuild PROFILE=demo",
        "  make verify-container PROFILE=demo",
    ]
    assert "make push-creds" not in err, "a push cannot put a command in the image"


def test_verify_names_both_remedies_when_both_kinds_of_item_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path, tool_ref=_BUILT_WITH)
    profile = _pinned_profile(tmp_path)
    _pushed(world, profile, monkeypatch, capsys)
    world.container.path(".aws/config").unlink()

    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 1
    assert _after_the_count(err) == [
        "For aws config: push the profile again, then check again:",
        "  make push-creds PROFILE=demo",
        "  make verify-container PROFILE=demo",
        "For tool ref: only a rebuild applies it, then check again:",
        "  make rebuild PROFILE=demo",
        "  make verify-container PROFILE=demo",
    ]


def test_verify_names_a_rebuild_for_a_container_that_records_no_bundles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A container built before bundles were recorded records no bundles, which only a
    # rebuild records.
    world = machines(tmp_path, bundles=None, installed=DEFAULT_BUNDLES)
    profile = profile_on_disk(tmp_path)
    _pushed(world, profile, monkeypatch, capsys)

    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 1
    assert (
        "For bundles (not recorded): only a rebuild applies it, then check again:"
        in (_after_the_count(err))
    )


def test_verify_that_passes_prints_no_remedy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    _pushed(world, profile, monkeypatch, capsys)

    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 0
    assert err == ""


def test_verify_rechecks_the_include_stanza_after_something_else_wrote_gitconfig(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    _pushed(world, profile, monkeypatch, capsys)
    # Git keeps the last value it reads, so a `user` section after the stanza beats the
    # profile's identity: this is what an editor or an extension does when it writes the
    # file.
    gitconfig = world.container.path(GITCONFIG)
    gitconfig.write_text(
        gitconfig.read_text(encoding="utf-8") + "[user]\n\tname = somebody else\n",
        encoding="utf-8",
    )

    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 1
    assert (
        "FAIL git include stanza: is not the last thing in ~/.gitconfig"
        in err.splitlines()
    )
    assert "PASS git credentials file" in out.splitlines()


def test_verify_of_a_container_that_holds_nothing_fails_every_declared_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)

    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile_on_disk(tmp_path)
    )

    assert code == 1
    assert "FAIL secret EXAMPLE_API_TOKEN: is missing" in err.splitlines()
    assert out == "" or "PASS secret EXAMPLE_API_TOKEN" not in out


# ---------------------------------------------------------------------------
# profile-diff
# ---------------------------------------------------------------------------


def _expected_additions() -> list[tuple[str, str]]:
    """What a push of the fixture profile adds to a container that holds nothing of
    it."""
    return sorted(
        [
            ("secrets", "EXAMPLE_API_TOKEN"),
            ("secrets", "ZAI_API_KEY"),
            ("aws.export", "example-dev"),
            ("gh.accounts", "personal-user"),
            ("gh.accounts", "work-user"),
            ("git.accounts", "personal-user"),
            ("git.accounts", "work-user"),
            ("identity", "(default)"),
            ("identity", "example-org"),
            ("claude", "provider"),
            ("files", ".git-credentials"),
            ("files", ".config/git/config"),
            ("files", ".config/git/profile-identity"),
            ("files", ".config/git/identity-work-user"),
            ("files", ".config/gh/hosts.yml"),
            ("files", ".aws/config"),
            ("files", SETTINGS),
        ]
    )


def test_diff_prints_sections_and_names_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    undeclared = sentinel("undeclared")
    world.container.write(
        ".hostcreds/OLD_SECRET.env", f"export OLD_SECRET='{undeclared}'\n"
    )
    profile = profile_on_disk(tmp_path)

    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, DIFF, profile_file=profile
    )

    assert code == 0, err
    lines = out.splitlines()
    assert [line for line in lines if line.startswith("+ ")] == [
        f"+ {section} {name}" for section, name in _expected_additions()
    ]
    assert [line for line in lines if line.startswith("- ")] == ["- secrets OLD_SECRET"]
    assert [line for line in lines if line.startswith("~ ")] == []
    entries = [line for line in lines if line[:1] in "+~-"]
    assert all(DIFF_LINE.match(line) for line in entries), entries
    assert undeclared not in out + err
    _no_value_anywhere(world, out, err)
    assert world.container.path(".hostcreds/OLD_SECRET.env").exists(), (
        "a diff changes nothing"
    )
    assert not world.container.path(".git-credentials").exists()


def test_diff_marks_a_tool_ref_that_needs_a_rebuild_and_says_which_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path, tool_ref=_BUILT_WITH)
    profile = _pinned_profile(tmp_path)

    code, out, _ = run_profile_command(
        monkeypatch, capsys, world.wire, DIFF, profile_file=profile
    )

    assert code == 0
    assert "~ tool ref (needs a rebuild: make rebuild PROFILE=demo)" in out.splitlines()


def test_diff_of_a_pushed_container_says_it_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    _pushed(world, profile, monkeypatch, capsys)

    code, out, err = run_profile_command(
        monkeypatch, capsys, world.wire, DIFF, profile_file=profile
    )

    assert code == 0, err
    assert out == "the container matches the profile demo\n"
