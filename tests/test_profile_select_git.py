"""What git says about a profile: its ref, and the guard against a dirty or unpushed one.

A container records the git ref of the profile it was built from, the `profiles/<name>/vX.Y.Z` tag
at HEAD when there is one and the commit otherwise, and a build refuses a profile whose own folder
has uncommitted changes or commits that are not pushed, unless `FORCE=1` says it is meant. The
decisions are driven through the injected `Runner` with a fake, so each branch is a case that
starts no repository and the fake's answers are the whole of what the code can know. The cases at
the end of each section run the same command against real git in a temporary repository, which is
what shows the fake says what git says.

The guard looks at `profiles/<name>/` alone: a change to another profile, or to a file outside the
profiles folder, is not a reason to refuse this one.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from gitfixtures import commit_text, rev_parse
from profile_select_support import (
    GIT_FATAL,
    PROFILE,
    PROFILES_VARIABLE,
    FakeGit,
    completed,
    git,
    keys_of,
    profile_file,
    profiles_repo,
    pushed,
    resolve,
    run_module,
    select_module,
    select_with,
    valid_documents,
)
from profile_support import changed, fixture_document

# ---------------------------------------------------------------------------
# the ref
# ---------------------------------------------------------------------------

COMMIT = "b" * 40


def test_ref_is_the_profile_tag_at_head_else_the_commit(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    tags = completed(
        "\n".join(
            [
                "profiles/demo/v1.9.0",
                "profiles/demo/v1.10.0",
                "profiles/demo/v1.2.0",
                "profiles/demo/v1.11.0-rc1",
                "profiles/demo/vlatest",
                "profiles/demo/v01.2.0",
            ]
        )
        + "\n"
    )
    tagged = FakeGit(tags=tags, head=completed(f"{COMMIT}\n"))
    untagged = FakeGit(head=completed(f"{COMMIT}\n"))

    with_tag = select_with(root, tagged, force=True)
    without_tag = select_with(root, untagged, force=True)

    assert with_tag.profile_ref == "profiles/demo/v1.10.0"
    assert without_tag.profile_ref == COMMIT
    (command,) = tagged.ran("tag")
    assert "--points-at" in command
    assert "HEAD" in command
    assert "profiles/demo/v*" in command
    assert tagged.directories == [str(root)] * len(tagged.calls)


@pytest.mark.parametrize(
    "head",
    [
        pytest.param(completed("not-a-commit\n"), id="not-a-commit"),
        pytest.param(completed("", GIT_FATAL, "fatal: ambiguous argument 'HEAD'"), id="no-commit"),
    ],
)
def test_a_head_that_is_not_a_commit_is_refused(
    tmp_path: Path, head: subprocess.CompletedProcess[str]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    with pytest.raises(select_module().ProfileSelectError, match="HEAD"):
        select_with(root, FakeGit(head=head), force=True)


def test_the_ref_in_a_real_repository_follows_the_tag_at_head(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE, "other"))
    selection = {PROFILES_VARIABLE: str(root), "PROFILE": PROFILE, "FORCE": "1"}
    git(root, "tag", "profiles/demo/v1.2.0")
    git(root, "tag", "profiles/demo/v1.10.0")
    git(root, "tag", "profiles/demo/v1.10.0-rc1")
    git(root, "tag", "profiles/other/v9.0.0")
    git(root, "tag", "unrelated")

    tagged = resolve(**selection)
    commit_text(root, "README.md", "profiles, changed\n", "move head past the tags")
    untagged = resolve(**selection)

    assert tagged.returncode == 0, tagged.stderr
    assert untagged.returncode == 0, untagged.stderr
    assert keys_of(tagged.stdout)["PROFILE_REF"] == "profiles/demo/v1.10.0"
    assert keys_of(untagged.stdout)["PROFILE_REF"] == rev_parse(root, "HEAD")


# ---------------------------------------------------------------------------
# the guard
# ---------------------------------------------------------------------------

DIRTY = completed(" M profiles/demo/profile.json\n?? profiles/demo/notes\n")
AHEAD = completed("abc1234 change the demo profile\n")
NO_UPSTREAM = completed("", GIT_FATAL, "fatal: no upstream configured for branch 'main'\n")


@pytest.mark.parametrize(
    ("answers", "needles"),
    [
        pytest.param(
            {"status": DIRTY},
            ("uncommitted", " M profiles/demo/profile.json", "?? profiles/demo/notes", "FORCE=1"),
            id="dirty",
        ),
        pytest.param(
            {"ahead": AHEAD},
            ("not pushed", "abc1234 change the demo profile", "push", "FORCE=1"),
            id="unpushed",
        ),
        pytest.param(
            {"ahead": NO_UPSTREAM},
            ("cannot tell", "upstream", "FORCE=1"),
            id="no-upstream",
        ),
    ],
)
def test_dirty_or_unpushed_profile_is_refused_unless_force(
    tmp_path: Path, answers: dict[str, subprocess.CompletedProcess[str]], needles: tuple[str, ...]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    refused = FakeGit(**answers)
    forced = FakeGit(**answers)

    with pytest.raises(select_module().ProfileSelectError) as raised:
        select_with(root, refused)
    selection = select_with(root, forced, force=True)

    for needle in needles:
        assert needle in str(raised.value), needle
    assert selection.profile == PROFILE
    assert forced.ran("status") == []
    assert forced.ran("log") == []


def test_the_guard_looks_only_at_the_profiles_own_folder(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    fake = FakeGit()

    select_with(root, fake)

    (status,) = fake.ran("status")
    (log,) = fake.ran("log")
    assert "--porcelain" in status
    assert status[-2:] == ("--", "profiles/demo/")
    assert "@{upstream}..HEAD" in log
    assert log[-2:] == ("--", "profiles/demo/")
    assert fake.directories == [str(root)] * len(fake.calls)


def test_a_profiles_dir_that_git_does_not_know_is_refused_before_anything_else(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    fake = FakeGit(toplevel=completed("", GIT_FATAL, "fatal: not a git repository"))

    with pytest.raises(select_module().ProfileSelectError) as raised:
        select_with(root, fake, force=True)

    assert PROFILES_VARIABLE in str(raised.value)
    assert "not inside a git repository" in str(raised.value)
    assert fake.calls == [("rev-parse", "--show-toplevel")]


def test_a_missing_git_binary_is_a_named_failure(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    def no_git(argv: object, stdin: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("git")

    with pytest.raises(select_module().ProfileSelectError, match="git is not installed"):
        select_module().resolve(
            profiles_dir=str(root), profile=PROFILE, engine=None, force=True, runner=no_git
        )


def test_a_clean_pushed_profile_resolves_without_force(tmp_path: Path) -> None:
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert done.returncode == 0, done.stderr
    assert keys_of(done.stdout)["PROFILE_REF"] == rev_parse(root, "HEAD")


def test_a_repository_with_no_upstream_is_refused_and_force_goes_ahead(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    refused = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)
    forced = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, FORCE="1")

    assert refused.returncode == 1
    assert refused.stdout == ""
    assert "upstream" in refused.stderr
    assert "FORCE=1" in refused.stderr
    assert forced.returncode == 0, forced.stderr


def test_an_edited_profile_is_refused_in_a_real_repository(tmp_path: Path) -> None:
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    profile_file(root).write_text(
        profile_file(root).read_text(encoding="utf-8") + "\n", encoding="utf-8"
    )

    refused = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)
    forced = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, FORCE="1")

    assert refused.returncode == 1
    assert refused.stdout == ""
    assert "profiles/demo/profile.json" in refused.stderr
    assert forced.returncode == 0, forced.stderr


def test_a_profile_commit_that_is_not_pushed_is_refused_in_a_real_repository(
    tmp_path: Path,
) -> None:
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    renamed = changed(
        fixture_document(), (("github", "accounts", "personal-user", "name"), "Someone Else")
    )
    commit_text(root, "profiles/demo/profile.json", json.dumps(renamed), "rename the account")

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert done.returncode == 1
    assert done.stdout == ""
    assert "rename the account" in done.stderr


def test_changes_outside_the_profiles_own_folder_do_not_count(tmp_path: Path) -> None:
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE, "other")))
    (root / "README.md").write_text("edited\n", encoding="utf-8")
    profile_file(root, "other").write_text("{}", encoding="utf-8")
    (root / "profiles" / "third").mkdir()
    (root / "profiles" / "third" / "profile.json").write_text("{}", encoding="utf-8")
    commit_text(root, "NOTES.md", "a commit that touches no profile\n", "note")

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert done.returncode == 0, done.stderr


def test_a_profiles_dir_below_the_repository_root_is_guarded_by_its_own_folder(
    tmp_path: Path,
) -> None:
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE), folder="nested"))
    nested = root / "nested"

    clean = resolve(GD_PROFILES_DIR=str(nested), PROFILE=PROFILE)
    file = nested / "profiles" / PROFILE / "profile.json"
    file.write_text(file.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    dirty = resolve(GD_PROFILES_DIR=str(nested), PROFILE=PROFILE)

    assert clean.returncode == 0, clean.stderr
    assert keys_of(clean.stdout)["PROFILE_FILE"] == str(file)
    assert dirty.returncode == 1
    assert "profiles/demo" in dirty.stderr


@pytest.mark.parametrize(
    ("answers", "force", "needles"),
    [
        pytest.param(
            {"status": completed("", GIT_FATAL, "fatal: bad status\n")},
            False,
            ("cannot read the git status", "git said: fatal: bad status"),
            id="status",
        ),
        pytest.param(
            {"tags": completed("", GIT_FATAL, "fatal: bad tag\n")},
            True,
            ("cannot list the tags", "git said: fatal: bad tag"),
            id="tags",
        ),
        pytest.param(
            {"ahead": completed("", GIT_FATAL, "")},
            False,
            ("cannot tell", "git said: no message"),
            id="silent-failure",
        ),
    ],
)
def test_a_git_command_that_fails_is_a_named_failure_with_what_git_said(
    tmp_path: Path,
    answers: dict[str, subprocess.CompletedProcess[str]],
    force: bool,
    needles: tuple[str, ...],
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    with pytest.raises(select_module().ProfileSelectError) as raised:
        select_with(root, FakeGit(**answers), force=force)

    for needle in needles:
        assert needle in str(raised.value), needle


# ---------------------------------------------------------------------------
# a target that acts on a container and builds or pushes nothing from the file
# ---------------------------------------------------------------------------


def _allowing_unsaved(**selection: str) -> subprocess.CompletedProcess[str]:
    """`profile-resolve --allow-unsaved` over the selection the keyword arguments name."""
    return run_module(["profile-resolve", "--allow-unsaved"], selection)


def test_a_target_that_builds_nothing_resolves_an_edited_profile(tmp_path: Path) -> None:
    """Stopping, starting or opening a container that exists reads nothing from the profile file,
    so an edit to it that is not committed is no reason to refuse. The refusal protects the ref a
    build records, and these targets record none."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    profile_file(root).write_text(
        profile_file(root).read_text(encoding="utf-8") + "\n", encoding="utf-8"
    )

    refused = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)
    allowed = _allowing_unsaved(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert refused.returncode == 1
    assert allowed.returncode == 0, allowed.stderr
    assert keys_of(allowed.stdout)["PROFILE"] == PROFILE


def test_a_target_that_builds_nothing_resolves_a_profile_commit_that_is_not_pushed(
    tmp_path: Path,
) -> None:
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    commit_text(root, "profiles/demo/profile.json", json.dumps(fixture_document()), "an edit")

    allowed = _allowing_unsaved(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert allowed.returncode == 0, allowed.stderr


def test_a_repository_with_no_upstream_resolves_for_a_target_that_builds_nothing(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    allowed = _allowing_unsaved(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert allowed.returncode == 0, allowed.stderr


@pytest.mark.parametrize(
    ("selection", "needle"),
    [
        pytest.param({"PROFILE": "missing"}, "no profile named 'missing'", id="unknown"),
        pytest.param({"PROFILE": PROFILE, "ENGINE": "elsewhere"}, "'elsewhere'", id="engine"),
        pytest.param({"PROFILE": "../x"}, "PROFILE is not usable", id="name"),
        pytest.param({}, "PROFILE is not set", id="unset"),
    ],
)
def test_allowing_unsaved_changes_relaxes_nothing_else(
    tmp_path: Path, selection: dict[str, str], needle: str
) -> None:
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))

    done = _allowing_unsaved(GD_PROFILES_DIR=str(root), **selection)

    assert done.returncode == 1
    assert done.stdout == ""
    assert needle in done.stderr, done.stderr


def test_allowing_unsaved_changes_still_needs_a_git_repository(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    profile_file(plain).parent.mkdir(parents=True)
    profile_file(plain).write_text(json.dumps(fixture_document()), encoding="utf-8")

    done = _allowing_unsaved(GD_PROFILES_DIR=str(plain), PROFILE=PROFILE)

    assert done.returncode == 1
    assert "not inside a git repository" in done.stderr


# ---------------------------------------------------------------------------
# the ref is the commit the guard checked (decision D23)
# ---------------------------------------------------------------------------


def _last_commit_of(root: Path, name: str = PROFILE) -> str:
    """The last commit that touched the folder of the profile `name`."""
    return git(root, "log", "-1", "--format=%H", "--", f"profiles/{name}").strip()


def _edit_profile(root: Path, name: str, message: str) -> str:
    """Commit a valid change to the profile `name` alone; the commit."""
    document = changed(
        fixture_document(), (("github", "accounts", "personal-user", "name"), message)
    )
    return commit_text(root, f"profiles/{name}/profile.json", json.dumps(document), message)


def _upstream_holds(root: Path, commit: str) -> bool:
    """Whether the upstream of the branch has `commit`, as a clone elsewhere would."""
    done = subprocess.run(
        ["git", "-C", str(root), "merge-base", "--is-ancestor", commit, "@{upstream}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode == 0


def test_an_unpushed_commit_of_another_profile_does_not_become_the_ref(tmp_path: Path) -> None:
    """The guard looks at `profiles/demo/` alone, so it passes, and the ref the container records
    is the one that guard checked: on origin, where a clone elsewhere can fetch it."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE, "other")))
    checked = _last_commit_of(root)
    head = _edit_profile(root, "other", "an edit that touches only the other profile")
    assert head != checked
    assert not _upstream_holds(root, head)

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert done.returncode == 0, done.stderr
    ref = keys_of(done.stdout)["PROFILE_REF"]
    assert ref != head, "the ref names a commit that exists on this machine alone"
    assert ref == checked
    assert _upstream_holds(root, ref)


def test_the_ref_is_the_tag_on_the_commit_that_last_touched_the_profile(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE, "other"))
    checked = _last_commit_of(root)
    git(root, "tag", "profiles/demo/v1.2.0", checked)
    git(root, "tag", "profiles/demo/v1.10.0", checked)
    git(root, "tag", "profiles/other/v7.0.0")
    assert rev_parse(root, "HEAD") != checked

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, FORCE="1")

    assert done.returncode == 0, done.stderr
    assert keys_of(done.stdout)["PROFILE_REF"] == "profiles/demo/v1.10.0"


def test_a_profile_that_no_commit_touched_has_no_ref_to_record_even_with_force(
    tmp_path: Path,
) -> None:
    """A folder that was never committed has no commit to name, and HEAD would name one that does
    not hold it. `FORCE=1` skips the guard of what is saved, and records nothing false."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    fresh = profile_file(root, "fresh")
    fresh.parent.mkdir(parents=True)
    fresh.write_text(json.dumps(valid_documents("fresh")["fresh"]), encoding="utf-8")

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE="fresh", FORCE="1")

    assert done.returncode == 1, done.stdout
    assert done.stdout == ""
    assert "profiles/fresh/" in done.stderr
    assert "no commit" in done.stderr


# ---------------------------------------------------------------------------
# a profile file that git does not show as changed
# ---------------------------------------------------------------------------

_PROFILE_PATH = "profiles/demo/profile.json"


def _edit_in_place(root: Path) -> None:
    file = profile_file(root)
    file.write_text(file.read_text(encoding="utf-8") + "\n", encoding="utf-8")


def _ignored_and_edited(tmp_path: Path) -> Path:
    """A pushed repository whose profile file is untracked, ignored and edited: git status is
    empty and the file read is not the one committed."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    (root / ".gitignore").write_text(f"{_PROFILE_PATH}\n", encoding="utf-8")
    git(root, "add", ".gitignore")
    git(root, "rm", "--cached", "--quiet", _PROFILE_PATH)
    git(root, "commit", "--quiet", "-m", "stop tracking the profile")
    git(root, "push", "--quiet")
    _edit_in_place(root)
    assert git(root, "status", "--porcelain") == "", "git shows nothing: the file is ignored"
    return root


def test_a_profile_file_that_is_ignored_and_not_committed_is_refused(tmp_path: Path) -> None:
    root = _ignored_and_edited(tmp_path)

    refused = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)
    forced = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, FORCE="1")

    assert refused.returncode == 1, refused.stdout
    assert refused.stdout == ""
    assert _PROFILE_PATH in refused.stderr
    assert "not committed" in refused.stderr
    assert "FORCE=1" in refused.stderr
    assert forced.returncode == 0, forced.stderr


def test_a_target_that_builds_nothing_resolves_a_profile_file_that_is_ignored(
    tmp_path: Path,
) -> None:
    root = _ignored_and_edited(tmp_path)

    allowed = _allowing_unsaved(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert allowed.returncode == 0, allowed.stderr


@pytest.mark.parametrize("flag", ["--skip-worktree", "--assume-unchanged"])
def test_an_edit_that_git_was_told_not_to_look_at_is_refused(tmp_path: Path, flag: str) -> None:
    """A tracked file with either index flag is edited and `git status` shows nothing."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    git(root, "update-index", flag, _PROFILE_PATH)
    _edit_in_place(root)
    assert git(root, "status", "--porcelain") == "", "the flag hides the edit"

    refused = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)
    forced = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, FORCE="1")

    assert refused.returncode == 1, refused.stdout
    assert refused.stdout == ""
    assert _PROFILE_PATH in refused.stderr
    assert "differs from the committed" in refused.stderr
    assert "FORCE=1" in refused.stderr
    assert forced.returncode == 0, forced.stderr


def test_a_profile_file_that_is_committed_and_unchanged_is_not_refused_by_the_file_check(
    tmp_path: Path,
) -> None:
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    git(root, "update-index", "--skip-worktree", _PROFILE_PATH)

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert done.returncode == 0, done.stderr


# ---------------------------------------------------------------------------
# a detached HEAD has no branch to give an upstream
# ---------------------------------------------------------------------------


def test_a_detached_head_is_told_to_check_out_a_branch_not_to_push_one(tmp_path: Path) -> None:
    """`git push --set-upstream origin HEAD` fails on a detached HEAD, so it is not the advice."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    git(root, "checkout", "--detach", "--quiet")

    refused = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert refused.returncode == 1, refused.stdout
    assert refused.stdout == ""
    assert "detached" in refused.stderr
    assert "check out a branch" in refused.stderr
    assert "--set-upstream origin HEAD" not in refused.stderr
    assert "FORCE=1" in refused.stderr


def test_a_branch_with_no_upstream_is_still_told_to_push_it(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    refused = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert refused.returncode == 1
    assert "push --set-upstream origin HEAD" in refused.stderr
    assert "detached" not in refused.stderr
