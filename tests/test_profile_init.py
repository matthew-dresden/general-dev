"""`profile-init`: a new profile as a copy of an existing one, or a named refusal.

`devcontainer_config.profile_init.init_profile` writes `profiles/<name>/profile.json` as
a copy of the profile it is given and nothing else. It checks the new name with the one
name check `profile_select` holds before it builds a path, reads the source through
`profile_select.locate`, so the source has to exist and be valid in a clone of the
profiles repository, and makes the folder with `mkdir`, so a name that is taken is never
replaced or merged into.

The cases run it in-process over a real profiles repository under `tmp_path` and a fake
git for the checks of the repository, and the command in a child process for what it
prints and its exit code. The suite that runs the real make target is
`tests/test_profile_make_targets.py`.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest
from devcontainer_config import profile_init, profile_select
from gd_kit.profile import ProfileError
from profile_select_support import (
    GIT_FATAL,
    PROFILES_VARIABLE,
    FakeGit,
    completed,
    git,
    profile_file,
    profiles_repo,
    run_module,
    valid_documents,
)
from profile_support import changed, fixture_document

SOURCE = "source"
NEW = "fresh"


def _init(
    root: Path | str | None,
    *,
    name: str | None = NEW,
    source: str | None = SOURCE,
    runner: FakeGit | None = None,
) -> profile_init.Created:
    return profile_init.init_profile(
        profiles_dir=None if root is None else str(root),
        name=name,
        source=source,
        runner=runner or FakeGit(),
    )


def _refusal(
    root: Path | str | None,
    *,
    name: str | None = NEW,
    source: str | None = SOURCE,
    runner: FakeGit | None = None,
) -> str:
    with pytest.raises(
        (profile_init.ProfileInitError, profile_select.ProfileSelectError, ProfileError)
    ) as raised:
        _init(root, name=name, source=source, runner=runner)
    return str(raised.value)


def _tree(root: Path) -> set[str]:
    return {
        str(path.relative_to(root))
        for path in root.rglob("*")
        if ".git" not in path.relative_to(root).parts
    }


# ---------------------------------------------------------------------------
# the copy
# ---------------------------------------------------------------------------


def test_the_new_profile_is_a_byte_for_byte_copy_in_a_folder_of_its_own(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))
    profile_file(root, SOURCE).write_text(
        json.dumps(fixture_document(), indent=4, sort_keys=True), encoding="utf-8"
    )
    original = profile_file(root, SOURCE).read_bytes()
    before = _tree(root)

    created = _init(root)

    assert created.name == NEW
    assert created.source == SOURCE
    assert created.path == profile_file(root, NEW)
    assert created.path.read_bytes() == original, "the formatting of the source is kept"
    assert _tree(root) - before == {f"profiles/{NEW}", f"profiles/{NEW}/profile.json"}
    assert profile_file(root, SOURCE).read_bytes() == original


def test_what_it_prints_is_the_file_and_the_next_step(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))

    first, second = _init(root).lines()

    assert first == f"created {profile_file(root, NEW)}, a copy of the profile {SOURCE}"
    assert second == (
        f"next: edit it, run make profile-validate PROFILE={NEW}, then open a pull "
        "request in "
        f'the profiles repository titled "feat({NEW}): add the profile"'
    )


def test_the_variables_are_read_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))
    monkeypatch.setenv("PROFILE", NEW)
    monkeypatch.setenv("FROM", SOURCE)
    monkeypatch.setenv(PROFILES_VARIABLE, str(root))

    created = profile_init.init_from_environment(runner=FakeGit())

    assert created.path == profile_file(root, NEW)
    assert created.path.is_file()


# ---------------------------------------------------------------------------
# what it refuses
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "repo",
        "Bad_Name",
        "UPPER",
        "-lead",
        "trail-",
        "a b",
        "a/b",
        "../escape",
        "a..b",
        "",
    ],
)
def test_a_name_outside_the_grammar_is_refused_before_any_path_is_built(
    tmp_path: Path, name: str
) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))
    before = _tree(root)
    runner = FakeGit()

    message = _refusal(root, name=name, runner=runner)

    assert "PROFILE is not " in message
    assert _tree(root) == before
    assert runner.calls == [], (
        "the name is checked before git or the file system is asked"
    )


def test_a_missing_name_says_so_and_a_bad_one_stops_before_the_repository_is_read() -> (
    None
):
    assert "PROFILE is not set" in _refusal(None, name=None)

    message = _refusal(None, name="repo")

    assert "reserved" in message
    assert PROFILES_VARIABLE not in message, (
        "the name is what is wrong, and only the name is said"
    )


def test_a_name_that_is_taken_is_never_replaced_or_merged_into(tmp_path: Path) -> None:
    existing = changed(fixture_document(), (("github", "gh"), False))
    root = profiles_repo(tmp_path, {**valid_documents(SOURCE), NEW: existing})
    before = profile_file(root, NEW).read_bytes()
    tree = _tree(root)

    message = _refusal(root)

    assert f"the profile '{NEW}' already exists at {root / 'profiles' / NEW}" in message
    assert "never replaces a profile" in message
    assert profile_file(root, NEW).read_bytes() == before
    assert _tree(root) == tree


def test_a_folder_that_holds_no_profile_file_is_taken_too(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))
    (root / "profiles" / NEW).mkdir()
    (root / "profiles" / NEW / "notes.txt").write_text("keep", encoding="utf-8")

    assert "already exists" in _refusal(root)
    assert (root / "profiles" / NEW / "notes.txt").read_text(encoding="utf-8") == "keep"
    assert not profile_file(root, NEW).exists()


def test_a_name_that_is_a_dangling_link_is_taken_too(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))
    os.symlink(tmp_path / "nowhere", root / "profiles" / NEW)

    assert "already exists" in _refusal(root)
    assert not (tmp_path / "nowhere").exists(), "nothing was written through the link"


def test_a_source_that_is_not_set_lists_the_profiles_there_are(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents("alpha", "beta"))

    message = _refusal(root, source=None)

    assert "FROM is not set" in message
    assert "Name the profile to copy: FROM=<name>" in message
    assert "Available profiles: alpha, beta" in message
    assert not profile_file(root, NEW).exists()


def test_a_source_that_does_not_exist_lists_the_profiles_there_are(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents("alpha", "beta"))

    message = _refusal(root, source="gamma")

    assert "no profile named 'gamma'" in message
    assert "Available profiles: alpha, beta" in message
    assert not profile_file(root, NEW).exists()


def test_a_source_name_that_is_not_a_name_is_refused_naming_its_variable(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))

    message = _refusal(root, source="../source")

    assert "FROM is not usable" in message
    assert "PROFILE" not in message, "the variable that is wrong is the one named"
    assert not (tmp_path / "source").exists()


def test_a_source_that_is_not_a_valid_profile_is_not_copied(tmp_path: Path) -> None:
    broken = changed(
        fixture_document(), (("schema",), 2), (("github", "default"), "nobody")
    )
    root = profiles_repo(tmp_path, {SOURCE: broken})
    before = _tree(root)

    message = _refusal(root)

    assert "github.default" in message
    assert (
        len([line for line in message.splitlines() if line.startswith("ERROR:")]) >= 2
    )
    assert _tree(root) == before


def test_a_directory_that_is_not_a_clone_of_the_profiles_repository_is_refused(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))
    not_a_clone = FakeGit(
        toplevel=completed("", GIT_FATAL, "fatal: not a git repository")
    )

    message = _refusal(root, runner=not_a_clone)

    assert "is not inside a git repository" in message
    assert not profile_file(root, NEW).exists()


@pytest.mark.parametrize("profiles_dir", [None, ""], ids=["unset", "empty"])
def test_a_profiles_directory_that_is_not_set_is_refused(
    profiles_dir: str | None,
) -> None:
    message = _refusal(profiles_dir)

    assert f"{PROFILES_VARIABLE} is not set" in message


# ---------------------------------------------------------------------------
# a folder that cannot be written leaves nothing behind
# ---------------------------------------------------------------------------


def test_a_failed_write_removes_the_folder_it_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))
    before = _tree(root)

    def failing(self: Path, data: bytes) -> int:
        self.touch()
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(Path, "write_bytes", failing)

    message = _refusal(root)

    assert f"cannot write {root / 'profiles' / NEW / 'profile.json'}" in message
    assert "No space left on device" in message
    assert _tree(root) == before, "neither the folder nor the half-written file is left"


def test_a_folder_that_cannot_be_made_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))

    def denied(
        self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))

    monkeypatch.setattr(Path, "mkdir", denied)

    message = _refusal(root)

    assert f"cannot create {root / 'profiles' / NEW}: Permission denied" in message


def test_a_source_that_cannot_be_read_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))
    source = profile_file(root, SOURCE)
    real = Path.read_bytes

    def unreadable(self: Path) -> bytes:
        if self == source:
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", unreadable)

    message = _refusal(root)

    assert f"cannot read {source}: Permission denied" in message
    assert not (root / "profiles" / NEW).exists()


# ---------------------------------------------------------------------------
# the command
# ---------------------------------------------------------------------------


def test_the_command_prints_the_next_step_and_exits_0(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))

    done = run_module(
        ["profile-init"], {PROFILES_VARIABLE: str(root), "PROFILE": NEW, "FROM": SOURCE}
    )

    assert done.returncode == 0, done.stderr
    assert (
        done.stdout.splitlines()[0]
        == f"created {profile_file(root, NEW)}, a copy of the profile {SOURCE}"
    )
    assert done.stderr == ""
    assert git(root, "status", "--porcelain").splitlines() == [f"?? profiles/{NEW}/"], (
        "the profile is written and not staged or committed: the developer edits it "
        "first"
    )


@pytest.mark.parametrize(
    ("selection", "needle"),
    [
        ({"PROFILE": NEW}, "FROM is not set"),
        ({"FROM": SOURCE}, "PROFILE is not set"),
        ({"PROFILE": "repo", "FROM": SOURCE}, "reserved"),
        ({"PROFILE": SOURCE, "FROM": SOURCE}, "already exists"),
        ({"PROFILE": NEW, "FROM": "nope"}, "no profile named 'nope'"),
    ],
    ids=["no source", "no name", "reserved", "taken", "unknown source"],
)
def test_the_command_refuses_with_exit_1_and_prints_nothing_to_stdout(
    tmp_path: Path, selection: dict[str, str], needle: str
) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))
    before = _tree(root)

    done = run_module(["profile-init"], {PROFILES_VARIABLE: str(root), **selection})

    assert done.returncode == 1
    assert done.stdout == ""
    assert needle in done.stderr
    assert _tree(root) == before
