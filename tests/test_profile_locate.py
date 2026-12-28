"""`profile_select.locate`: the profile a variable names, read as its file stands.

`resolve` starts from `locate` and adds what a build must not start without: an engine
that agrees with the profile and a profile folder that is committed and pushed. The two
commands that only read the file, `profile-validate` and the copy `profile-init` makes,
stop at `locate`, so an edit that is not yet committed is checked and copied as it is.
These cases pin that `locate` asks git about the repository and about nothing else, what
it says when a variable is not usable and which variable it names, and that `resolve`
still refuses everything it refused before.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from devcontainer_config import profile_select
from gd_kit.profile import ProfileError
from profile_select_support import (
    GIT_FATAL,
    PROFILE,
    PROFILES_VARIABLE,
    FakeGit,
    completed,
    profile_file,
    profiles_repo,
    valid_documents,
)
from profile_support import changed, fixture_document


def _locate(
    root: Path | str | None,
    *,
    profile: str | None = PROFILE,
    runner: FakeGit | None = None,
    variable: str = profile_select.PROFILE_ENV,
    purpose: str = profile_select.PURPOSE_ACT_ON,
) -> profile_select.Located:
    return profile_select.locate(
        profiles_dir=None if root is None else str(root),
        profile=profile,
        variable=variable,
        purpose=purpose,
        runner=runner or FakeGit(),
    )


def test_locate_returns_the_repository_the_file_and_the_profile(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    located = _locate(root)

    assert located.root == root
    assert located.path == profile_file(root)
    assert located.profile.name == PROFILE


def test_locate_asks_git_only_whether_this_is_a_repository(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    runner = FakeGit()

    _locate(root, runner=runner)

    assert runner.calls == [("rev-parse", "--show-toplevel")], (
        "no status, no log, no tag and no commit: the state of the folder is not asked"
    )


def test_locate_reads_a_profile_with_changes_that_are_not_committed_or_pushed(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    edited = changed(fixture_document(), (("github", "gh"), False))
    profile_file(root).write_text(json.dumps(edited, indent=2) + "\n", encoding="utf-8")
    dirty = FakeGit(
        status=completed(" M profiles/demo/profile.json\n"), ahead=completed("abc\n")
    )

    located = _locate(root, runner=dirty)

    assert located.profile.github.gh is False, (
        "the file as it stands, not as it was committed"
    )
    assert dirty.ran("status") == []
    assert dirty.ran("log") == []


def test_resolve_still_refuses_what_locate_reads(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    dirty = FakeGit(status=completed(" M profiles/demo/profile.json\n"))

    with pytest.raises(
        profile_select.ProfileSelectError, match="has uncommitted changes"
    ):
        profile_select.resolve(
            profiles_dir=str(root),
            profile=PROFILE,
            engine=None,
            allow_unsaved=False,
            runner=dirty,
        )

    assert _locate(root, runner=dirty).profile.name == PROFILE


@pytest.mark.parametrize(
    ("variable", "purpose", "hint"),
    [
        (
            "PROFILE",
            profile_select.PURPOSE_ACT_ON,
            "Name the profile to act on: PROFILE=<name>",
        ),
        ("FROM", profile_select.PURPOSE_COPY, "Name the profile to copy: FROM=<name>"),
        (
            "PROFILE",
            profile_select.PURPOSE_CREATE,
            "Name the profile to create: PROFILE=<name>",
        ),
    ],
)
def test_a_name_that_is_not_set_names_its_variable_and_what_it_is_for(
    tmp_path: Path, variable: str, purpose: str, hint: str
) -> None:
    root = profiles_repo(tmp_path, valid_documents("alpha"))

    with pytest.raises(profile_select.ProfileSelectError) as raised:
        _locate(root, profile=None, variable=variable, purpose=purpose)

    message = str(raised.value)
    assert f"ERROR: {variable} is not set" in message
    assert hint in message
    assert "Available profiles: alpha" in message


def test_every_problem_with_the_name_and_the_directory_is_in_the_one_failure() -> None:
    with pytest.raises(profile_select.ProfileSelectError) as raised:
        _locate(None, profile="Bad_Name", variable="FROM")

    message = str(raised.value)
    assert "FROM is not usable" in message
    assert f"{PROFILES_VARIABLE} is not set" in message


def test_locate_refuses_a_directory_that_is_not_a_repository(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    with pytest.raises(
        profile_select.ProfileSelectError, match="is not inside a git repository"
    ):
        _locate(
            root,
            runner=FakeGit(
                toplevel=completed("", GIT_FATAL, "fatal: not a git repository")
            ),
        )


def test_locate_refuses_a_profile_that_is_not_valid(tmp_path: Path) -> None:
    root = profiles_repo(
        tmp_path, {PROFILE: changed(fixture_document(), (("schema",), 2))}
    )

    with pytest.raises(ProfileError, match="schema"):
        _locate(root)


def test_locate_refuses_a_folder_that_holds_a_profile_of_another_name(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents("real"))
    (root / "profiles" / PROFILE).symlink_to(
        root / "profiles" / "real", target_is_directory=True
    )

    with pytest.raises(
        profile_select.ProfileSelectError, match="holds a profile called"
    ):
        _locate(root)


def test_locate_reads_the_two_variables_the_environment_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    monkeypatch.setenv("PROFILE", PROFILE)
    monkeypatch.setenv(PROFILES_VARIABLE, str(root))

    located = profile_select.locate_from_environment(runner=FakeGit())

    assert located.path == profile_file(root)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("demo", []), ("a-b-1", []), ("repo", "reserved"), ("Demo", "not a valid name")],
)
def test_the_name_check_is_one_function_for_every_variable(
    value: str, expected: list[str] | str
) -> None:
    for variable in ("PROFILE", "FROM"):
        problems = profile_select.name_input_problems(variable, value, "act on")

        if isinstance(expected, str):
            assert len(problems) == 1
            assert problems[0].startswith(f"ERROR: {variable} is not usable: ")
            assert expected in problems[0]
        else:
            assert problems == expected
