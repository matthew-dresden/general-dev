"""The unpushed-work guard: every repository under a workspace, on every engine.

`make clean`, `make rebuild` and `make check` refuse to destroy a workspace volume that
holds work which exists nowhere else. The decision is
`devcontainer_config.workspace_guard`: it walks every directory that holds a `.git` (a
directory or a gitfile, so worktrees and submodules count), and reports an uncommitted
change, a branch with no upstream, a commit that no remote ref contains, on a branch
or on a detached HEAD, a stash, and a tag whose commit no remote-tracking ref
contains. Each git call has a deadline, and the report is cut at a limit of findings and
of detail lines, with the number left out said. It runs inside the container from a
file: the command sends a program on the standard input of `docker exec -i ...
python3 -I -` that plants this checkout's kit and this checkout's copy of the guard
beside each other and runs the guard from there, so what runs is this checkout's copy
and the kit it imports, never what the container was built with.

These cases run the module against real repositories built under `tmp_path`, with real
`git`. The session is already free of every variable that points git at a repository
(the conftest makes it so), so no case can act on the repository that runs the suite.
The command that ships the kit and the guard to the container is tested with a fake
runner, and the bash that calls it is tested in `tests/test_container_lifecycle.py`.

The module is imported when a case runs, never when the file is collected, and a case
fails naming the module while it does not exist yet.
"""

from __future__ import annotations

import math
import os
import re
import select
import shutil
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Protocol

import pytest
from command_wait_support import deadline_seconds, stand_in_lifetime_seconds
from devcontainer_config import hostcreds
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gd_kit.executables import resolve_executable
from gitfixtures import commit_text, generated_root, init_repo, run_cli
from profile_push_support import module, sentinel
from profile_select_support import completed, git
from signed_commit_support import (
    commit_signed,
    show_signatures,
    signing_key,
    verify_with,
)

_TIMEOUT_ENV_VAR = "WORKSPACE_GUARD_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0


def _timeout() -> float:
    """The seconds one subprocess of a case may take, read from the environment."""
    return read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)


class Finding(Protocol):
    """What the module reports for one thing that would be lost."""

    repository: str
    kind: str
    summary: str
    details: tuple[str, ...]


class Report(Protocol):
    """What the module found under a workspace."""

    workspace: str
    repositories: tuple[str, ...]
    findings: tuple[Finding, ...]


def guard() -> ModuleType:
    """`devcontainer_config.workspace_guard`, or an explicit failure naming it."""
    return module("workspace_guard")


@dataclass(frozen=True)
class Seeded:
    """A workspace folder holding one clone of a bare origin that holds everything the
    clone has."""

    workspace: Path
    origin: Path
    clone: Path


def bare_origin(tmp_path: Path) -> Path:
    """A bare repository holding one commit, the way an origin that has been pushed to
    does."""
    origin = tmp_path / f"origin-{uuid.uuid4().hex}.git"
    subprocess.run(
        [resolve_executable("git"), "init", "--bare", str(origin)],
        check=True,
        capture_output=True,
        timeout=_timeout(),
    )
    source = generated_root(tmp_path)
    init_repo(source)
    commit_text(source, "README.md", "seed\n", "seed")
    git(source, "remote", "add", "origin", str(origin))
    git(source, "push", "origin", "HEAD")
    return origin


def clone_of(origin: Path, destination: Path) -> Path:
    """`destination`, a clone of `origin` that can commit."""
    subprocess.run(
        [resolve_executable("git"), "clone", str(origin), str(destination)],
        check=True,
        capture_output=True,
        timeout=_timeout(),
    )
    init_repo(destination)
    return destination


def seeded(tmp_path: Path) -> Seeded:
    """A workspace with one clean, pushed clone in it: the shape of a container just
    built."""
    origin = bare_origin(tmp_path)
    workspace = generated_root(tmp_path)
    return Seeded(workspace, origin, clone_of(origin, workspace / "general-dev"))


def branch_of(root: Path) -> str:
    return git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()


def scan(root: Path) -> Report:
    """The report of the guard over `root`."""
    report: Report = guard().scan(str(root), guard().DEFAULT_GIT_TIMEOUT_SECONDS)
    return report


def render(report: Report) -> str:
    """What the guard prints for `report`, with the limit it has when none is set."""
    text: str = guard().render(report, guard().DEFAULT_REPORT_LIMIT)
    return text


def pairs(report: Report) -> list[tuple[str, str]]:
    """Each finding as the folder name of its repository and its kind, sorted."""
    return sorted(
        (Path(finding.repository).name, finding.kind) for finding in report.findings
    )


def source_of_module() -> str:
    """The program the container runs: what `cli` builds from this checkout, the kit
    and the guard beside each other in repository shape."""
    from devcontainer_config.cli import _container_guard_payload

    return _container_guard_payload()


def find_kit_root() -> Path:
    """The directory of the kit package in this checkout."""
    root = find_root(Path(__file__).resolve().parent)
    return root / "packages" / "gd-kit" / "src" / "gd_kit"


# ---------------------------------------------------------------------------
# 1. a clean, pushed repository passes
# ---------------------------------------------------------------------------


def test_a_clean_pushed_repository_passes(tmp_path: Path) -> None:
    world = seeded(tmp_path)

    report = scan(world.workspace)

    assert report.findings == ()
    assert report.repositories == (str(world.clone),)


# ---------------------------------------------------------------------------
# 2. an uncommitted change
# ---------------------------------------------------------------------------


def test_an_uncommitted_change_is_a_finding(tmp_path: Path) -> None:
    world = seeded(tmp_path)
    (world.clone / "README.md").write_text("changed\n", encoding="utf-8")
    (world.clone / "notes.txt").write_text("new\n", encoding="utf-8")

    report = scan(world.workspace)

    assert pairs(report) == [("general-dev", guard().UNCOMMITTED)]
    (finding,) = report.findings
    assert finding.summary.startswith("2 uncommitted change")
    assert any("README.md" in line for line in finding.details)
    assert any("notes.txt" in line for line in finding.details)


# ---------------------------------------------------------------------------
# 3. a branch with no upstream
# ---------------------------------------------------------------------------


def test_a_branch_with_no_upstream_is_a_finding(tmp_path: Path) -> None:
    world = seeded(tmp_path)
    git(world.clone, "checkout", "-b", "feature")

    report = scan(world.workspace)

    assert pairs(report) == [("general-dev", guard().NO_UPSTREAM)]
    (finding,) = report.findings
    assert "feature" in finding.summary
    assert "has no upstream" in finding.summary
    assert "no longer exists" not in finding.summary, "it never had one to lose"


def test_a_branch_whose_upstream_is_gone_is_a_finding(tmp_path: Path) -> None:
    world = seeded(tmp_path)
    git(world.clone, "checkout", "-b", "feature")
    git(world.clone, "push", "--set-upstream", "origin", "feature")
    assert pairs(scan(world.workspace)) == []
    git(world.clone, "push", "origin", "--delete", "feature")

    report = scan(world.workspace)

    assert pairs(report) == [("general-dev", guard().NO_UPSTREAM)], (
        "git still names an upstream for the branch, and nothing is there to compare "
        "it with"
    )
    (finding,) = report.findings
    assert "feature" in finding.summary
    assert "no longer exists" in finding.summary


def test_a_branch_another_remote_ref_holds_is_a_no_upstream_finding_and_nothing_more(
    tmp_path: Path,
) -> None:
    world = seeded(tmp_path)
    git(world.clone, "checkout", "-b", "topic")
    git(world.clone, "push", "origin", "topic:other")
    git(world.clone, "fetch", "origin")

    report = scan(world.workspace)

    assert pairs(report) == [("general-dev", guard().NO_UPSTREAM)], (
        "its commits are on origin/other, so no commit is missing from the remote"
    )


# ---------------------------------------------------------------------------
# 4. a commit no remote ref contains
# ---------------------------------------------------------------------------


def test_a_commit_no_remote_ref_contains_is_a_finding(tmp_path: Path) -> None:
    world = seeded(tmp_path)
    commit_text(world.clone, "work.txt", "work\n", "work in progress")

    report = scan(world.workspace)

    assert pairs(report) == [("general-dev", guard().UNPUSHED)]
    (finding,) = report.findings
    assert finding.summary.startswith("branch " + branch_of(world.clone))
    assert "1 commit" in finding.summary
    assert any("work in progress" in line for line in finding.details)


def test_a_pushed_commit_is_not_a_finding(tmp_path: Path) -> None:
    world = seeded(tmp_path)
    commit_text(world.clone, "work.txt", "work\n", "work that is pushed")
    git(world.clone, "push")

    assert scan(world.workspace).findings == ()


# ---------------------------------------------------------------------------
# 5. a detached HEAD
# ---------------------------------------------------------------------------


def test_a_commit_on_a_detached_head_that_no_remote_ref_contains_is_a_finding(
    tmp_path: Path,
) -> None:
    world = seeded(tmp_path)
    git(world.clone, "checkout", "--detach")
    commit_text(world.clone, "work.txt", "work\n", "work on no branch")

    report = scan(world.workspace)

    assert pairs(report) == [("general-dev", guard().UNPUSHED)]
    (finding,) = report.findings
    assert "detached" in finding.summary
    assert any("work on no branch" in line for line in finding.details)


def test_a_detached_head_that_a_remote_ref_contains_is_clean(tmp_path: Path) -> None:
    world = seeded(tmp_path)
    git(world.clone, "checkout", "--detach")

    assert scan(world.workspace).findings == ()


def test_a_detached_head_on_a_branchs_commits_is_reported_once_for_the_branch(
    tmp_path: Path,
) -> None:
    world = seeded(tmp_path)
    commit_text(world.clone, "work.txt", "work\n", "work on a branch")
    git(world.clone, "checkout", "--detach")

    report = scan(world.workspace)

    assert pairs(report) == [("general-dev", guard().UNPUSHED)]
    (finding,) = report.findings
    assert finding.summary.startswith("branch "), (
        "the branch holds the commit, so it reports it"
    )


# ---------------------------------------------------------------------------
# 6. repos/*
# ---------------------------------------------------------------------------


def test_a_repository_under_repos_is_walked(tmp_path: Path) -> None:
    world = seeded(tmp_path)
    commit_text(world.clone, ".gitignore", "repos/\n", "ignore the clones")
    git(world.clone, "push")
    other = clone_of(world.origin, world.clone / "repos" / "other")
    commit_text(other, "work.txt", "work\n", "work in a nested clone")

    report = scan(world.workspace)

    assert report.repositories == (str(world.clone), str(other))
    assert pairs(report) == [("other", guard().UNPUSHED)], (
        "the folder is ignored by the repository around it, and is still walked"
    )
    (finding,) = report.findings
    assert finding.repository == str(other)


# ---------------------------------------------------------------------------
# 7. a gitfile: a worktree and a submodule
# ---------------------------------------------------------------------------


def test_a_gitfile_worktree_is_walked(tmp_path: Path) -> None:
    world = seeded(tmp_path)
    linked = world.workspace / "linked"
    git(world.clone, "worktree", "add", "-b", "linked-branch", str(linked))
    git(
        world.clone,
        "branch",
        "--set-upstream-to",
        f"origin/{branch_of(world.clone)}",
        "linked-branch",
    )
    assert (linked / ".git").is_file(), "a worktree holds a gitfile, not a directory"
    (linked / "scratch.txt").write_text("not committed\n", encoding="utf-8")

    report = scan(world.workspace)

    assert report.repositories == (str(world.clone), str(linked))
    assert pairs(report) == [("linked", guard().UNCOMMITTED)]


def test_branches_that_worktrees_share_are_reported_once(tmp_path: Path) -> None:
    world = seeded(tmp_path)
    git(
        world.clone,
        "worktree",
        "add",
        "-b",
        "linked-branch",
        str(world.workspace / "linked"),
    )

    report = scan(world.workspace)

    assert len(report.repositories) == 2
    assert pairs(report) == [("general-dev", guard().NO_UPSTREAM)], (
        "one branch with no upstream is one finding, however many worktrees see it"
    )


def test_a_submodule_is_walked(tmp_path: Path) -> None:
    world = seeded(tmp_path)
    library = bare_origin(tmp_path)
    git(
        world.clone,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        str(library),
        "vendor/lib",
    )
    git(world.clone, "commit", "-m", "add the library")
    git(world.clone, "push")
    inside = world.clone / "vendor" / "lib"
    assert (inside / ".git").is_file(), "a submodule holds a gitfile, not a directory"
    init_repo(inside)
    commit_text(inside, "patch.txt", "patch\n", "patch in the library")

    report = scan(world.workspace)

    assert ("lib", guard().UNPUSHED) in pairs(report)
    assert report.repositories == (str(world.clone), str(inside))


# ---------------------------------------------------------------------------
# 8. what a finding says
# ---------------------------------------------------------------------------


def dirty_workspace(tmp_path: Path, *, contents: str = "plain\n") -> Seeded:
    """A workspace with every kind of finding, in two repositories."""
    world = seeded(tmp_path)
    commit_text(world.clone, ".gitignore", "repos/\n", "ignore the clones")
    git(world.clone, "push")
    (world.clone / "README.md").write_text(contents, encoding="utf-8")
    (world.clone / "untracked.txt").write_text(contents, encoding="utf-8")
    git(world.clone, "checkout", "-b", "feature")
    commit_text(
        world.clone, "committed.txt", contents, "a commit on a branch with no upstream"
    )
    other = clone_of(world.origin, world.clone / "repos" / "other")
    commit_text(other, "work.txt", contents, "a commit in the other repository")
    return world


def test_every_finding_names_the_repository_path(tmp_path: Path) -> None:
    world = dirty_workspace(tmp_path)

    report = scan(world.workspace)
    text = render(report)

    findings = report.findings
    assert {finding.kind for finding in findings} == {
        guard().UNCOMMITTED,
        guard().NO_UPSTREAM,
        guard().UNPUSHED,
    }
    assert {finding.repository for finding in findings} == {
        str(world.clone),
        str(world.clone / "repos" / "other"),
    }
    headers = [line for line in text.splitlines() if not line.startswith(" ")]
    assert len(headers) == len(findings)
    for finding in findings:
        assert any(
            header.startswith(f"{finding.repository}: ") for header in headers
        ), f"no line of the report starts with the path of {finding.kind}"


def test_no_finding_prints_file_contents(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = sentinel("contents")
    world = dirty_workspace(tmp_path, contents=f"{secret}\n")

    report = scan(world.workspace)
    text = render(report)
    code = guard().main([str(world.workspace)])
    shown = capsys.readouterr()

    assert code == 1, (
        "the findings were reported, so the sentinel was in the repositories checked"
    )
    assert secret not in text
    assert secret not in shown.out + shown.err
    for finding in report.findings:
        assert secret not in finding.summary + "".join(finding.details)


def test_what_is_printed_carries_no_control_character(tmp_path: Path) -> None:
    world = seeded(tmp_path)
    commit_text(world.clone, "work.txt", "work\n", "work \x1b[31mred\x1b[0m")

    text = render(scan(world.workspace))

    assert "\x1b" not in text, "a commit subject is not allowed to drive the terminal"
    assert "work ?[31mred?[0m" in text


# ---------------------------------------------------------------------------
# the command line of the module: the exit code says which
# ---------------------------------------------------------------------------


def test_main_exits_0_and_names_what_it_checked_when_everything_is_pushed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = seeded(tmp_path)

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 0
    assert str(world.clone) in shown.out
    assert shown.err == ""


def test_main_exits_1_and_prints_every_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = dirty_workspace(tmp_path)

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 1
    assert shown.out.count(f"{world.clone}: ") == 3
    assert shown.out.count(f"{world.clone / 'repos' / 'other'}: ") == 1
    assert shown.err == ""


def test_a_workspace_with_no_repository_is_an_error_not_a_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = generated_root(tmp_path)

    code = guard().main([str(empty)])

    shown = capsys.readouterr()
    assert code == 2, "nothing was checked, so nothing can be called safe"
    assert str(empty) in shown.err
    assert shown.out == ""


def test_a_workspace_that_does_not_exist_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing"

    code = guard().main([str(missing)])

    shown = capsys.readouterr()
    assert code == 2
    assert str(missing) in shown.err


@pytest.mark.parametrize("arguments", [[], ["one", "two"]])
def test_main_wants_exactly_one_workspace(
    arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    code = guard().main(arguments)

    shown = capsys.readouterr()
    assert code == 2
    assert "workspace" in shown.err
    assert shown.out == ""


def test_a_repository_git_cannot_read_is_an_error_naming_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = seeded(tmp_path)
    broken = world.workspace / "broken"
    (broken / ".git").mkdir(parents=True)

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2, (
        "a repository that could not be inspected is not one that is clean"
    )
    assert str(broken) in shown.err
    assert shown.out == ""


def test_a_dot_git_that_is_no_repo_is_not_answered_for_by_the_repository_around_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = seeded(tmp_path)
    broken = world.clone / "repos" / "broken"
    (broken / ".git").mkdir(parents=True)

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2, (
        "git would have looked upward and described the clone in its place"
    )
    assert str(broken) in shown.err
    assert shown.out == ""


def test_a_container_without_git_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = seeded(tmp_path)
    empty_path = generated_root(tmp_path)
    monkeypatch.setenv("PATH", str(empty_path))

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2
    assert "git could not be run" in shown.err
    assert shown.out == ""


def test_a_folder_that_cannot_be_listed_is_an_error_and_not_a_repository_left_unchecked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = seeded(tmp_path)
    denied = world.workspace / "denied"

    def walk(top: str, onerror: Callable[[OSError], None]) -> Iterator[object]:
        onerror(PermissionError(13, "Permission denied", str(denied)))
        return iter(())

    monkeypatch.setattr(guard().os, "walk", walk)

    with pytest.raises(guard().GuardError) as caught:
        guard().survey(str(world.workspace))

    assert str(denied) in str(caught.value)
    assert "Permission denied" in str(caught.value)


def test_a_repository_that_has_no_commit_yet_is_checked(tmp_path: Path) -> None:
    root = generated_root(tmp_path)
    init_repo(root)
    (root / "idea.txt").write_text("not committed\n", encoding="utf-8")

    report = scan(root)

    assert pairs(report) == [(root.name, guard().UNCOMMITTED)]


# ---------------------------------------------------------------------------
# 9. what a repository's own configuration is told to hide
# ---------------------------------------------------------------------------


def test_an_untracked_file_is_a_finding_whatever_the_repository_says_to_show(
    tmp_path: Path,
) -> None:
    """`status.showUntrackedFiles no` is a common setting, and the only copy of a file
    that git was told not to show is on the volume that is about to be removed."""
    world = seeded(tmp_path)
    (world.clone / "precious.txt").write_text("the only copy\n", encoding="utf-8")
    git(world.clone, "config", "status.showUntrackedFiles", "no")
    assert git(world.clone, "status", "--porcelain") == "", (
        "the setting hides the file from git"
    )

    report = scan(world.workspace)

    assert pairs(report) == [("general-dev", guard().UNCOMMITTED)]
    (finding,) = report.findings
    assert any("precious.txt" in line for line in finding.details)


def _add_submodule_with_a_new_commit(world: Seeded, tmp_path: Path) -> Path:
    """A clone whose submodule holds a commit that is pushed but not recorded by the
    clone.

    The submodule is clean and pushed, so only the clone's own status can say that its
    recorded commit is out of date: ` M vendor/lib`.
    """
    library = bare_origin(tmp_path)
    git(
        world.clone,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        str(library),
        "vendor/lib",
    )
    git(world.clone, "commit", "-m", "add the library")
    git(world.clone, "push")
    inside = world.clone / "vendor" / "lib"
    init_repo(inside)
    commit_text(inside, "patch.txt", "patch\n", "patch in the library")
    git(inside, "push", "origin", "HEAD:refs/heads/library-work")
    return inside


def test_a_submodule_that_moved_is_a_finding_whatever_the_repository_says_to_ignore(
    tmp_path: Path,
) -> None:
    """`diff.ignoreSubmodules` is the setting `git status` reads for what to ignore in a
    submodule; `status.ignoreSubmodules` is not a git setting, and has no effect."""
    world = seeded(tmp_path)
    inside = _add_submodule_with_a_new_commit(world, tmp_path)
    assert " M vendor/lib" in git(world.clone, "status", "--porcelain")
    git(world.clone, "config", "diff.ignoreSubmodules", "all")
    assert git(world.clone, "status", "--porcelain") == "", (
        "the setting hides the submodule"
    )

    report = scan(world.workspace)

    assert report.repositories == (str(world.clone), str(inside))
    assert pairs(report) == [("general-dev", guard().UNCOMMITTED)]
    (finding,) = report.findings
    assert any("vendor/lib" in line for line in finding.details)


def test_a_submodule_that_moved_is_a_finding_when_gitmodules_says_to_ignore_it(
    tmp_path: Path,
) -> None:
    world = seeded(tmp_path)
    _add_submodule_with_a_new_commit(world, tmp_path)
    git(
        world.clone, "config", "-f", ".gitmodules", "submodule.vendor/lib.ignore", "all"
    )
    git(world.clone, "add", ".gitmodules")
    git(world.clone, "commit", "-m", "ignore the library")
    git(world.clone, "push")
    assert git(world.clone, "status", "--porcelain") == "", (
        "the committed file hides the submodule"
    )

    report = scan(world.workspace)

    assert pairs(report) == [("general-dev", guard().UNCOMMITTED)]
    (finding,) = report.findings
    assert any("vendor/lib" in line for line in finding.details)


# ---------------------------------------------------------------------------
# 10. a bare repository holds commits no remote has, and cannot be checked
# ---------------------------------------------------------------------------


def _bare_store(world: Seeded, tmp_path: Path) -> Path:
    """`repos/store.git` under the workspace: a bare repository holding one commit that
    no other repository, and no remote, holds."""
    store = world.workspace / "repos" / "store.git"
    store.parent.mkdir(parents=True)
    subprocess.run(
        [resolve_executable("git"), "init", "--bare", str(store)],
        check=True,
        capture_output=True,
        timeout=_timeout(),
    )
    source = generated_root(tmp_path)
    init_repo(source)
    commit_text(
        source,
        "only-here.txt",
        "only here\n",
        "a commit that only the bare store holds",
    )
    git(source, "push", str(store), "HEAD:refs/heads/only-here")
    return store


def test_a_bare_repository_is_never_called_clean_and_pushed(tmp_path: Path) -> None:
    world = seeded(tmp_path)
    store = _bare_store(world, tmp_path)

    report = scan(world.workspace)

    mentioning_store = [
        finding for finding in report.findings if finding.repository == str(store)
    ]
    assert len(mentioning_store) == 1, (
        "the bare repository is reported, and by its own path"
    )
    assert "bare repository" in mentioning_store[0].summary
    assert "cannot be checked" in mentioning_store[0].summary


def test_main_exits_1_and_names_the_bare_repository(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = seeded(tmp_path)
    store = _bare_store(world, tmp_path)

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 1, shown.out
    assert f"{store}: " in shown.out
    assert "is clean and pushed" not in shown.out
    assert shown.err == ""


def _bare_only_workspace(tmp_path: Path) -> tuple[Path, Path]:
    """A workspace that holds `repos/store.git`, a bare repository, and nothing else."""
    workspace = generated_root(tmp_path)
    store = workspace / "repos" / "store.git"
    store.parent.mkdir(parents=True)
    subprocess.run(
        [resolve_executable("git"), "init", "--bare", str(store)],
        check=True,
        capture_output=True,
        timeout=_timeout(),
    )
    return workspace, store


def test_a_workspace_that_holds_only_a_bare_repository_reports_it_and_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The workspace has a repository the guard cannot check, which is a finding and not
    the error of a workspace with no repository in it, so the exit status says work may
    be lost."""
    workspace, store = _bare_only_workspace(tmp_path)

    code = guard().main([str(workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert f"{store}: bare repository that cannot be checked" in shown.out
    assert "is clean and pushed" not in shown.out
    assert shown.err == "", "it is not the error of a workspace with no git repository"


def test_the_report_of_a_workspace_with_only_a_bare_repository_is_one_unchecked_finding(
    tmp_path: Path,
) -> None:
    workspace, store = _bare_only_workspace(tmp_path)

    report = scan(workspace)

    assert report.repositories == ()
    assert [(finding.repository, finding.kind) for finding in report.findings] == [
        (str(store), guard().UNCHECKED)
    ]


_NOT_A_BARE_REPOSITORY = [
    pytest.param(("HEAD",), ("objects",), id="head-and-objects"),
    pytest.param(("HEAD",), ("refs",), id="head-and-refs"),
    pytest.param(("HEAD",), (), id="head-alone"),
    pytest.param((), ("objects", "refs"), id="objects-and-refs"),
]


@pytest.mark.parametrize(("files", "folders"), _NOT_A_BARE_REPOSITORY)
def test_a_folder_with_only_part_of_what_a_bare_repository_holds_is_not_one(
    tmp_path: Path, files: tuple[str, ...], folders: tuple[str, ...]
) -> None:
    world = seeded(tmp_path)
    lookalike = world.workspace / "repos" / "lookalike"
    lookalike.mkdir(parents=True)
    for name in files:
        (lookalike / name).write_text("ref: refs/heads/main\n", encoding="utf-8")
    for name in folders:
        (lookalike / name).mkdir()

    report = scan(world.workspace)

    assert report.findings == (), (
        "a folder that is not a repository is not reported as one"
    )
    assert report.repositories == (str(world.clone),)


def test_the_advice_for_a_bare_repository_does_not_say_to_remove_it(
    tmp_path: Path,
) -> None:
    """A bare repository may be the git directory of a clone that is pushed (`git clone
    --separate-git-dir`), so the guard, which cannot look inside it, says so and sends
    the person to look, and does not say to remove it."""
    world = seeded(tmp_path)
    store = _bare_store(world, tmp_path)

    report = scan(world.workspace)

    (finding,) = [found for found in report.findings if found.repository == str(store)]
    assert finding.kind == guard().UNCHECKED
    advice = " ".join(finding.details).lower()
    assert advice, "the finding says what to do"
    assert re.search(r"\b(remove|delete|rm)\b", advice) is None, (
        f"the advice tells the person to take it away: {advice}"
    )
    assert "by hand" in advice
    assert "allow_unpushed=1" in advice, "it says how the guard is skipped"
    assert "ALLOW_UNPUSHED=1" in render(report), (
        "the report a person reads carries the same text"
    )


# ---------------------------------------------------------------------------
# 10a. a bare clone behind a gitfile, and the git directory of a clone, are read
#      through the repository whose `.git` names them
# ---------------------------------------------------------------------------


def run_git(*arguments: str) -> None:
    """`git <arguments>` in no repository in particular, which must succeed."""
    subprocess.run(
        [resolve_executable("git"), *arguments],
        check=True,
        capture_output=True,
        timeout=_timeout(),
    )


def finding_lines(output: str) -> list[str]:
    """The lines of a printed report that start a finding, which is every line that is
    not one of the indented details under it."""
    return [line for line in output.splitlines() if not line.startswith(" ")]


def can_commit(root: Path) -> None:
    """Give the repository at `root` an identity and no signing, as `init_repo` does,
    without the `git init` that would turn a bare repository into a work tree."""
    settings = {
        "user.email": f"{uuid.uuid4().hex}@example.com",
        "user.name": "guard-test",
        "commit.gpgsign": "false",
    }
    for key, value in settings.items():
        git(root, "config", key, value)


@dataclass(frozen=True)
class BareClone:
    """`repos/project` of a workspace: a bare clone of an origin in `.bare` and, unless
    the case says otherwise, a `.git` gitfile that names it."""

    workspace: Path
    origin: Path
    project: Path
    bare: Path
    branch: str


def bare_clone(origin: Path, bare: Path, *, fetched: bool) -> str:
    """`bare`, a clone of `origin` made with `git clone --bare`, and the branch it is
    on.

    Made so, a clone has no remote-tracking ref. With `fetched` it is given what a bare
    clone that carries linked worktrees is set up with, the refs and the upstream of its
    branch, so everything in it is pushed.
    """
    run_git("clone", "--bare", str(origin), str(bare))
    branch = branch_of(bare)
    if fetched:
        can_commit(bare)
        git(
            bare, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"
        )
        git(bare, "fetch", "origin")
        git(bare, "branch", "--set-upstream-to", f"origin/{branch}", branch)
    return branch


def bare_clone_layout(
    tmp_path: Path,
    *,
    fetched: bool,
    absolute: bool = False,
    gitfile: bool = True,
    origin: Path | None = None,
) -> BareClone:
    """The layout `repos/project/.bare`, with `repos/project/.git` holding `gitdir:
    ./.bare` (or the absolute path of `.bare`) unless `gitfile` is false."""
    origin = bare_origin(tmp_path) if origin is None else origin
    workspace = generated_root(tmp_path)
    project = workspace / "repos" / "project"
    project.mkdir(parents=True)
    bare = project / ".bare"
    branch = bare_clone(origin, bare, fetched=fetched)
    if gitfile:
        (project / ".git").write_text(
            f"gitdir: {bare if absolute else './.bare'}\n", encoding="utf-8"
        )
    return BareClone(workspace, origin, project, bare, branch)


def unfetched_bare_clone(tmp_path: Path) -> BareClone:
    """The layout as `git clone --bare` leaves it: with no remote-tracking ref."""
    return bare_clone_layout(tmp_path, fetched=False)


def bare_clone_behind_a_gitfile(
    tmp_path: Path,
    *,
    absolute: bool = False,
    gitfile: bool = True,
    origin: Path | None = None,
) -> BareClone:
    """The layout with the refs and the upstream a bare clone carrying linked worktrees
    is set up with, so everything in it is pushed."""
    return bare_clone_layout(
        tmp_path, fetched=True, absolute=absolute, gitfile=gitfile, origin=origin
    )


def add_worktree(layout: BareClone, name: str) -> Path:
    """`name` beside `.bare`: a linked worktree on the branch the clone is on."""
    worktree = layout.project / name
    git(layout.bare, "worktree", "add", str(worktree), layout.branch)
    return worktree


def detach_head_on_an_unheld_commit(git_dir: Path, branch: str, subject: str) -> None:
    """Point HEAD of the repository at `git_dir` at a new commit on top of `branch` that
    no branch and no remote ref holds."""
    tree = git(git_dir, "rev-parse", f"{branch}^{{tree}}").strip()
    commit = git(git_dir, "commit-tree", tree, "-p", branch, "-m", subject).strip()
    git(git_dir, "update-ref", "--no-deref", "HEAD", commit)


def separate_git_dir_clone(origin: Path, workspace: Path, name: str) -> Path:
    """`workspace/<name>`, a clone whose git directory is `workspace/<name>.git`, which
    its `.git` gitfile names."""
    clone = workspace / name
    run_git(
        "clone",
        "--separate-git-dir",
        str(workspace / f"{name}.git"),
        str(origin),
        str(clone),
    )
    can_commit(clone)
    return clone


@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_a_pushed_bare_clone_behind_a_gitfile_with_a_worktree_exits_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], absolute: bool
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path, absolute=absolute)
    worktree = add_worktree(layout, "work")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 0, (shown.out, shown.err)
    assert "is clean and pushed" in shown.out
    assert str(layout.project) in shown.out
    assert str(worktree) in shown.out
    assert shown.err == ""


def test_a_pushed_bare_clone_behind_a_gitfile_with_no_worktree_exits_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 0, (shown.out, shown.err)
    assert scan(layout.workspace).repositories == (str(layout.project),), (
        "the bare folder is the git directory of the clone, not a repository of its own"
    )


def test_a_bare_clone_with_no_remote_tracking_ref_reports_its_branch_unpushed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A clone made with `git clone --bare` has no remote-tracking ref until it is told
    to fetch into one, so nothing says its commits are on a remote."""
    layout = unfetched_bare_clone(tmp_path)

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert (
        f"{layout.project}: branch {layout.branch} holds 1 commit(s) that no remote "
        "ref contains"
    ) in finding_lines(shown.out)
    assert shown.err == ""


def test_an_unpushed_commit_on_the_branch_a_worktree_holds_names_the_branch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    worktree = add_worktree(layout, "work")
    commit_text(worktree, "work.txt", "work\n", "work that is not pushed")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert f"{layout.project}: branch {layout.branch} holds 1 commit(s)" in shown.out
    assert "work that is not pushed" in shown.out
    assert shown.err == ""


def test_an_unpushed_commit_on_a_branch_of_a_bare_clone_with_no_worktree_is_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    source = clone_of(layout.origin, tmp_path / "source")
    commit_text(source, "topic.txt", "topic\n", "work only the bare clone holds")
    git(source, "push", str(layout.project / ".bare"), "HEAD:refs/heads/topic")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert f"{layout.project}: branch topic holds 1 commit(s)" in shown.out
    assert "work only the bare clone holds" in shown.out
    assert shown.err == ""


def test_an_uncommitted_change_in_the_worktree_of_a_bare_clone_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    worktree = add_worktree(layout, "work")
    (worktree / "notes.txt").write_text("not committed\n", encoding="utf-8")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert finding_lines(shown.out) == [f"{worktree}: 1 uncommitted change(s)"]
    assert shown.err == ""


def test_the_branches_worktrees_of_a_bare_clone_share_are_reported_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    add_worktree(layout, "work")
    git(layout.project, "worktree", "add", "-b", "topic", str(layout.project / "other"))

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert finding_lines(shown.out) == [
        f"{layout.project}: branch topic has no upstream"
    ], "one branch with no upstream is one finding, however many worktrees see it"
    assert shown.err == ""


def test_a_detached_head_of_a_bare_clone_that_nothing_else_holds_is_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    detach_head_on_an_unheld_commit(layout.bare, layout.branch, "work only HEAD holds")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    (line,) = finding_lines(shown.out)
    assert line.startswith(f"{layout.project}: HEAD is detached and holds 1 commit(s)")
    assert "work only HEAD holds" in shown.out
    assert shown.err == ""


_BROKEN_DOT_GIT = [
    pytest.param(None, id="empty-folder"),
    pytest.param("gitdir: ./nowhere\n", id="gitfile-that-points-nowhere"),
]


@pytest.mark.parametrize("gitfile", _BROKEN_DOT_GIT)
def test_a_broken_dot_git_inside_a_bare_clone_is_not_answered_for_by_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], gitfile: str | None
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    broken = layout.project / "broken"
    broken.mkdir()
    if gitfile is None:
        (broken / ".git").mkdir()
    else:
        (broken / ".git").write_text(gitfile, encoding="utf-8")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 2, "git would have looked upward and described the bare clone"
    assert str(broken) in shown.err
    assert shown.out == ""


def test_a_pushed_clone_with_a_separate_git_dir_is_clean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = generated_root(tmp_path)
    clone = separate_git_dir_clone(bare_origin(tmp_path), workspace, "clone")

    code = guard().main([str(workspace)])

    shown = capsys.readouterr()
    assert code == 0, (shown.out, shown.err)
    assert scan(workspace).repositories == (str(clone),), (
        "its git directory is the clone's, not a bare repository of its own"
    )
    assert shown.err == ""


def test_an_unpushed_commit_in_a_clone_with_a_separate_git_dir_names_the_clone(
    tmp_path: Path,
) -> None:
    workspace = generated_root(tmp_path)
    clone = separate_git_dir_clone(bare_origin(tmp_path), workspace, "clone")
    commit_text(clone, "work.txt", "work\n", "work that is not pushed")

    report = scan(workspace)

    assert pairs(report) == [("clone", guard().UNPUSHED)]
    (finding,) = report.findings
    assert finding.repository == str(clone)


def test_a_git_directory_whose_work_tree_is_outside_the_workspace_is_unchecked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = seeded(tmp_path)
    git_dir = world.workspace / "repos" / "outside.git"
    git_dir.parent.mkdir()
    run_git(
        "clone",
        "--separate-git-dir",
        str(git_dir),
        str(world.origin),
        str(generated_root(tmp_path) / "outside"),
    )

    report = scan(world.workspace)

    assert [(found.repository, found.kind) for found in report.findings] == [
        (str(git_dir), guard().UNCHECKED)
    ], "no work tree under the workspace reads it, so it is not called pushed"
    assert guard().main([str(world.workspace)]) == 1
    assert "ALLOW_UNPUSHED=1" in capsys.readouterr().out


def test_only_the_git_directory_that_nothing_points_at_is_unchecked(
    tmp_path: Path,
) -> None:
    workspace = generated_root(tmp_path)
    origin = bare_origin(tmp_path)
    separate_git_dir_clone(origin, workspace, "clone")
    store = workspace / "store.git"
    run_git("clone", "--bare", str(origin), str(store))

    report = scan(workspace)

    assert [(found.repository, found.kind) for found in report.findings] == [
        (str(store), guard().UNCHECKED)
    ], "the clone's git directory is read through the clone, the store's is not"


# ---------------------------------------------------------------------------
# 10b. what a bare repository's folder holds that no repository tracks is lost with
#      the volume, so it is reported, and a `.git` folder that says it is bare is not
#      read at all
# ---------------------------------------------------------------------------

BESIDE_A_BARE_REPOSITORY = "beside a bare repository that no repository tracks"


@pytest.mark.parametrize("worktree", [False, True], ids=["plain", "with-a-worktree"])
def test_a_clone_whose_git_folder_says_it_is_bare_is_not_called_clean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], worktree: bool
) -> None:
    """`core.bare = true` in the `.git` folder of a clone makes git refuse a status, and
    the files of the clone are on disk: the guard cannot look at them, so it says so."""
    world = seeded(tmp_path)
    if worktree:
        git(world.clone, "worktree", "add", "-b", "side", str(world.workspace / "side"))
    git(world.clone, "config", "core.bare", "true")
    (world.clone / "README.md").write_text(
        "edited, never committed\n", encoding="utf-8"
    )
    (world.clone / "notes.txt").write_text("new, never committed\n", encoding="utf-8")

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2, (shown.out, shown.err)
    assert str(world.clone) in shown.err
    assert shown.out == "", "no line says the workspace is clean and pushed"


def test_a_dot_git_that_is_a_link_to_a_bare_folder_is_not_called_clean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only a gitfile makes the folder around it that of a bare repository: git reads a
    link to a bare folder as that folder, which has no work tree for a status."""
    layout = bare_clone_behind_a_gitfile(tmp_path, gitfile=False)
    (layout.project / ".git").symlink_to(".bare")
    (layout.project / "notes.txt").write_text(
        "new, never committed\n", encoding="utf-8"
    )

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 2, (shown.out, shown.err)
    assert str(layout.project) in shown.err
    assert shown.out == "", "no line says the workspace is clean and pushed"


def test_files_left_beside_a_bare_clone_converted_by_hand_are_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`mv .git .bare`, a gitfile and `core.bare true` make the layout of the issue out
    of a clone, and leave every file of the old checkout where it was."""
    world = seeded(tmp_path)
    clone = world.clone
    (clone / "README.md").write_text("edited, never committed\n", encoding="utf-8")
    (clone / "notes.txt").write_text("new, never committed\n", encoding="utf-8")
    (clone / ".git").rename(clone / ".bare")
    (clone / ".git").write_text("gitdir: ./.bare\n", encoding="utf-8")
    git(clone, "config", "core.bare", "true")

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert finding_lines(shown.out) == [
        f"{clone}: 2 entry(ies) {BESIDE_A_BARE_REPOSITORY}"
    ]
    assert shown.out.splitlines()[1:] == ["    README.md", "    notes.txt"]
    assert shown.err == ""


def test_a_stray_file_beside_a_bare_clone_and_its_worktree_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    add_worktree(layout, "work")
    (layout.project / "stray.txt").write_text("kept nowhere\n", encoding="utf-8")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert finding_lines(shown.out) == [
        f"{layout.project}: 1 entry(ies) {BESIDE_A_BARE_REPOSITORY}"
    ]
    assert "    stray.txt" in shown.out.splitlines()
    assert shown.err == ""


def test_a_stray_entry_is_named_without_a_control_character(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    (layout.project / "odd\nname.txt").write_text("kept nowhere\n", encoding="utf-8")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert "    odd?name.txt" in shown.out.splitlines()


@pytest.mark.parametrize("nested", ["nested", "group/inner", "deep/er/inner"])
def test_a_repository_beside_a_bare_clone_is_not_a_stray_entry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], nested: str
) -> None:
    """A folder that is, or holds, a repository the walk found is read as that
    repository."""
    layout = bare_clone_behind_a_gitfile(tmp_path)
    (layout.project / nested).parent.mkdir(parents=True, exist_ok=True)
    clone_of(layout.origin, layout.project / nested)

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 0, (shown.out, shown.err)
    assert str(layout.project / nested) in shown.out


def a_nested_clone(layout: BareClone, folder: Path) -> None:
    """`folder/clone`, a pushed clone of the origin of the layout."""
    clone_of(layout.origin, folder / "clone")


def a_linked_worktree(layout: BareClone, folder: Path) -> None:
    """`folder/foo`, a linked worktree of the bare clone, on the branch it is on."""
    git(layout.bare, "worktree", "add", str(folder / "foo"), layout.branch)


@pytest.mark.parametrize(
    ("folder", "repository", "name"),
    [
        pytest.param("misc", a_nested_clone, "stray.txt", id="nested-clone"),
        pytest.param("feature", a_linked_worktree, "notes.txt", id="linked-worktree"),
        pytest.param("a/b", a_nested_clone, "stray.txt", id="two-folders-down"),
    ],
)
def test_a_file_beside_a_repository_in_a_folder_of_a_bare_clone_is_reported(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    folder: str,
    repository: Callable[[BareClone, Path], None],
    name: str,
) -> None:
    """A folder that holds a repository is read entry by entry: the repository is
    checked on its own, and a file beside it is in no repository."""
    layout = bare_clone_behind_a_gitfile(tmp_path)
    inside = layout.project / folder
    inside.mkdir(parents=True)
    repository(layout, inside)
    (inside / name).write_text("kept nowhere\n", encoding="utf-8")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert finding_lines(shown.out) == [
        f"{layout.project}: 1 entry(ies) {BESIDE_A_BARE_REPOSITORY}"
    ]
    assert shown.out.splitlines()[1:] == [f"    {folder}/{name}"]
    assert shown.err == ""


def test_every_stray_entry_is_named_by_its_path_from_the_folder_of_the_bare_clone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    for folder, repository in (
        ("misc", a_nested_clone),
        ("feature", a_linked_worktree),
    ):
        (layout.project / folder).mkdir()
        repository(layout, layout.project / folder)
    names = ["top.txt", "misc/b.txt", "misc/a.txt", "feature/notes.txt"]
    for name in names:
        (layout.project / name).write_text("kept nowhere\n", encoding="utf-8")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert finding_lines(shown.out) == [
        f"{layout.project}: {len(names)} entry(ies) {BESIDE_A_BARE_REPOSITORY}"
    ]
    assert shown.out.splitlines()[1:] == [f"    {name}" for name in sorted(names)]


def test_a_nested_stray_entry_is_named_without_a_control_character(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    (layout.project / "misc").mkdir()
    a_nested_clone(layout, layout.project / "misc")
    (layout.project / "misc" / "odd\nname.txt").write_text(
        "kept nowhere\n", encoding="utf-8"
    )

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert shown.out.splitlines()[1:] == ["    misc/odd?name.txt"]


def test_an_edited_file_beside_a_nested_clone_of_a_converted_clone_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The old checkout had a `vendor` folder that holds a clone of a library, with a
    file of its own edited beside it."""
    world = seeded(tmp_path)
    clone = world.clone
    (clone / "vendor").mkdir()
    clone_of(world.origin, clone / "vendor" / "lib")
    (clone / "vendor" / "patched.c").write_text(
        "edited, never committed\n", encoding="utf-8"
    )
    (clone / ".git").rename(clone / ".bare")
    (clone / ".git").write_text("gitdir: ./.bare\n", encoding="utf-8")
    git(clone, "config", "core.bare", "true")

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert finding_lines(shown.out) == [
        f"{clone}: 2 entry(ies) {BESIDE_A_BARE_REPOSITORY}"
    ]
    assert shown.out.splitlines()[1:] == ["    README.md", "    vendor/patched.c"]
    assert shown.err == ""


def test_a_link_to_a_folder_that_holds_a_repository_is_not_followed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A link is one entry, and what it points at is read where it is: through the link
    the folder above the layout would be listed as the layout's own, and a folder inside
    it a second time."""
    layout = bare_clone_behind_a_gitfile(tmp_path)
    (layout.project / "misc").mkdir()
    a_nested_clone(layout, layout.project / "misc")
    (layout.project / "misc" / "stray.txt").write_text(
        "kept nowhere\n", encoding="utf-8"
    )
    (layout.project.parent / "loose.txt").write_text(
        "beside the layout\n", encoding="utf-8"
    )
    (layout.project / "up").symlink_to(layout.project.parent)
    (layout.project / "alias").symlink_to("misc")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert finding_lines(shown.out) == [
        f"{layout.project}: 1 entry(ies) {BESIDE_A_BARE_REPOSITORY}"
    ]
    assert shown.out.splitlines()[1:] == ["    misc/stray.txt"]


def test_a_folder_beside_a_repository_that_cannot_be_listed_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    folder = layout.project / "misc"
    folder.mkdir()
    a_nested_clone(layout, folder)
    real: Callable[[str], list[str]] = guard().os.listdir

    def listdir(path: str) -> list[str]:
        if path == str(folder):
            raise PermissionError(13, "Permission denied", path)
        return real(path)

    monkeypatch.setattr(guard().os, "listdir", listdir)

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 2, (shown.out, shown.err)
    assert str(folder) in shown.err
    assert "Permission denied" in shown.err
    assert shown.out == ""


@pytest.mark.parametrize(
    "folders",
    [("empty",), ("a/b/c",), ("x/y", "x/z", "w")],
    ids=["empty", "nested-empty", "only-empty-folders"],
)
def test_a_folder_that_holds_no_file_and_no_link_is_not_a_stray_entry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], folders: tuple[str, ...]
) -> None:
    """Nothing in such a folder is lost with the volume."""
    layout = bare_clone_behind_a_gitfile(tmp_path)
    for folder in folders:
        (layout.project / folder).mkdir(parents=True)

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 0, (shown.out, shown.err)
    assert shown.err == ""


def test_the_folder_a_removed_worktree_leaves_behind_is_not_a_stray_entry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    grouping = layout.project / "feature"
    a_linked_worktree(layout, grouping)
    git(layout.bare, "worktree", "remove", str(grouping / "foo"))
    assert list(grouping.iterdir()) == [], "git leaves the grouping folder behind"

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 0, (shown.out, shown.err)


def test_an_empty_folder_beside_a_repository_in_a_folder_of_a_bare_clone_is_not_a_stray(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    (layout.project / "misc").mkdir()
    a_nested_clone(layout, layout.project / "misc")
    (layout.project / "misc" / "old" / "gone").mkdir(parents=True)

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 0, (shown.out, shown.err)


def test_an_empty_folder_beside_a_stray_file_is_not_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    (layout.project / "empty").mkdir()
    (layout.project / "stray.txt").write_text("kept nowhere\n", encoding="utf-8")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert finding_lines(shown.out) == [
        f"{layout.project}: 1 entry(ies) {BESIDE_A_BARE_REPOSITORY}"
    ]
    assert shown.out.splitlines()[1:] == ["    stray.txt"]


@pytest.mark.parametrize("kind", ["file", "link-to-a-folder", "broken-link"])
def test_a_folder_that_holds_a_file_or_a_link_at_any_depth_is_one_stray_entry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    """A folder that looks empty is named, by its path, when a file or a link is in it
    at any depth; a link counts whatever it points at, an empty folder included."""
    layout = bare_clone_behind_a_gitfile(tmp_path)
    deepest = layout.project / "a" / "b" / "c"
    deepest.mkdir(parents=True)
    if kind == "file":
        (deepest / "notes.txt").write_text("kept nowhere\n", encoding="utf-8")
    elif kind == "link-to-a-folder":
        (layout.project / "target").mkdir()
        (deepest / "notes").symlink_to(layout.project / "target")
    else:
        (deepest / "notes").symlink_to("missing")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert finding_lines(shown.out) == [
        f"{layout.project}: 1 entry(ies) {BESIDE_A_BARE_REPOSITORY}"
    ]
    assert shown.out.splitlines()[1:] == ["    a"]


def test_a_folder_beside_a_bare_clone_that_cannot_be_listed_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A folder is read for a file or a link before it is called empty, and one that
    cannot be read is not called empty."""
    layout = bare_clone_behind_a_gitfile(tmp_path)
    folder = layout.project / "misc"
    folder.mkdir()
    real: Callable[[str], list[str]] = guard().os.listdir

    def listdir(path: str) -> list[str]:
        if path == str(folder):
            raise PermissionError(13, "Permission denied", path)
        return real(path)

    monkeypatch.setattr(guard().os, "listdir", listdir)

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 2, (shown.out, shown.err)
    assert str(folder) in shown.err
    assert "Permission denied" in shown.err
    assert shown.out == ""


def test_a_folder_tree_deeper_than_the_recursion_limit_is_read(tmp_path: Path) -> None:
    """The guard has no limit on how deep a folder tree is: one a few times deeper than
    the limit of the interpreter that runs it is read, and a stray file at its bottom
    is named by its whole path, where an error that is no answer would end the run with
    a status that says work was found."""
    limit = sys.getrecursionlimit() // 10
    layout = bare_clone_behind_a_gitfile(tmp_path)
    names = ["d"] * (2 * limit)
    bottom = layout.project.joinpath(*names)
    bottom.mkdir(parents=True)
    a_nested_clone(layout, bottom)
    (bottom / "stray.txt").write_text("kept nowhere\n", encoding="utf-8")

    done = _run_source(layout.workspace, recursion_limit=limit)

    assert (done.returncode, done.stderr) == (1, "")
    assert done.stdout.splitlines()[1:] == ["    " + "/".join([*names, "stray.txt"])]


def test_a_bare_repository_folder_that_cannot_be_listed_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    real: Callable[[str], list[str]] = guard().os.listdir

    def listdir(path: str) -> list[str]:
        if path == str(layout.project):
            raise PermissionError(13, "Permission denied", path)
        return real(path)

    monkeypatch.setattr(guard().os, "listdir", listdir)

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 2, (shown.out, shown.err)
    assert str(layout.project) in shown.err
    assert "Permission denied" in shown.err
    assert shown.out == ""


@pytest.mark.parametrize("detached", [True, False], ids=["head-detached", "pushed"])
def test_a_bare_directory_that_only_linked_worktrees_name_is_unchecked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], detached: bool
) -> None:
    """The `.git` of a linked worktree names a folder inside the bare directory, not the
    directory, so nothing reads the directory's own HEAD."""
    layout = bare_clone_behind_a_gitfile(tmp_path, gitfile=False)
    add_worktree(layout, "wt1")
    if detached:
        detach_head_on_an_unheld_commit(
            layout.bare, layout.branch, "work only HEAD holds"
        )

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    (line,) = finding_lines(shown.out)
    assert line.startswith(f"{layout.bare}: bare repository that cannot be checked")
    assert shown.err == ""


# ---------------------------------------------------------------------------
# 10c. layouts the rules above touch and must go on reading
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("pushed", [True, False], ids=["pushed", "unpushed"])
def test_a_gitfile_that_names_a_bare_clone_outside_the_workspace_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], pushed: bool
) -> None:
    origin = bare_origin(tmp_path)
    outside = generated_root(tmp_path) / "outside.git"
    bare_clone(origin, outside, fetched=True)
    if not pushed:
        source = clone_of(origin, tmp_path / "source")
        commit_text(source, "feat.txt", "feat\n", "work only the bare clone holds")
        git(source, "push", str(outside), "HEAD:refs/heads/feat")
    workspace = generated_root(tmp_path)
    project = workspace / "repos" / "project"
    project.mkdir(parents=True)
    (project / ".git").write_text(f"gitdir: {outside}\n", encoding="utf-8")

    code = guard().main([str(workspace)])

    shown = capsys.readouterr()
    assert code == (0 if pushed else 1), (shown.out, shown.err)
    assert (f"{project}: branch feat holds 1 commit(s)" in shown.out) is not pushed
    assert shown.err == ""


def test_a_gitfile_that_names_a_symlink_to_the_bare_clone_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    (layout.project / "link").symlink_to(".bare")
    (layout.project / ".git").write_text("gitdir: ./link\n", encoding="utf-8")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 0, (shown.out, shown.err)
    assert shown.err == ""


def test_a_workspace_named_through_a_symlink_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    add_worktree(layout, "work")
    alias = tmp_path / "alias"
    alias.symlink_to(layout.workspace)

    code = guard().main([str(alias)])

    shown = capsys.readouterr()
    assert code == 0, (shown.out, shown.err)
    assert str(alias / "repos" / "project" / "work") in shown.out


def test_a_submodule_inside_a_bare_clone_layout_is_read_through_its_own_git_dir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The git directory of the submodule is inside `.bare/worktrees`, holds HEAD,
    objects and refs, and is the one that the submodule's gitfile names."""
    origin = bare_origin(tmp_path)
    source = clone_of(origin, tmp_path / "source")
    git(
        source,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        str(bare_origin(tmp_path)),
        "vendor/lib",
    )
    git(source, "commit", "-m", "add the library")
    git(source, "push")
    layout = bare_clone_behind_a_gitfile(tmp_path, origin=origin)
    worktree = add_worktree(layout, "work")
    git(worktree, "-c", "protocol.file.allow=always", "submodule", "update", "--init")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 0, (shown.out, shown.err)
    assert str(worktree / "vendor" / "lib") in shown.out


def test_a_git_directory_whose_name_ends_in_a_space_is_the_one_that_is_read(
    tmp_path: Path,
) -> None:
    """Git prints a path with the space that ends it, and the guard reads it as printed:
    `.bare ` is the directory the gitfile names, and `.bare` is another one."""
    origin = bare_origin(tmp_path)
    workspace = generated_root(tmp_path)
    project = workspace / "repos" / "project"
    project.mkdir(parents=True)
    named = project / ".bare "
    bare_clone(origin, named, fetched=True)
    other = project / ".bare"
    bare_clone(origin, other, fetched=True)
    (project / ".git").write_text("gitdir: ./.bare \n", encoding="utf-8")

    report = scan(workspace)

    assert [(found.repository, found.kind) for found in report.findings] == [
        (str(other), guard().UNCHECKED)
    ], "the one nothing names is reported, the one the gitfile names is read"


def test_a_repository_folder_whose_name_ends_in_a_space_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = generated_root(tmp_path)
    clone = clone_of(bare_origin(tmp_path), workspace / "repos" / "spaced ")

    code = guard().main([str(workspace)])

    shown = capsys.readouterr()
    assert code == 0, (shown.out, shown.err)
    assert str(clone) in shown.out


def a_bare_repository(world: Seeded, tmp_path: Path) -> str:
    """The origin of the clone, which has no work tree."""
    return str(world.origin)


def another_work_tree(world: Seeded, tmp_path: Path) -> str:
    return str(generated_root(tmp_path))


def a_namespace(world: Seeded, tmp_path: Path) -> str:
    return f"hidden-{uuid.uuid4().hex}"


def no_index(world: Seeded, tmp_path: Path) -> str:
    """A file that is no index, so every status that reads it fails."""
    return os.devnull


def an_index_that_hides_the_edit(world: Seeded, tmp_path: Path) -> str:
    """A copy of the index of the clone's last commit in which `README.md` is marked
    unchanged, so a status that reads it never compares the file."""
    index = tmp_path / f"hiding-{uuid.uuid4().hex}.index"
    environment = {**os.environ, "GIT_INDEX_FILE": str(index)}
    for arguments in (
        ("read-tree", "HEAD"),
        ("update-index", "--assume-unchanged", "README.md"),
    ):
        subprocess.run(
            [resolve_executable("git"), "-C", str(world.clone), *arguments],
            check=True,
            capture_output=True,
            env=environment,
            timeout=_timeout(),
        )
    return str(index)


@pytest.mark.parametrize(
    ("variable", "value_for"),
    [
        pytest.param("GIT_DIR", a_bare_repository, id="GIT_DIR"),
        pytest.param("GIT_WORK_TREE", another_work_tree, id="GIT_WORK_TREE"),
        pytest.param("GIT_COMMON_DIR", a_bare_repository, id="GIT_COMMON_DIR"),
        pytest.param("GIT_NAMESPACE", a_namespace, id="GIT_NAMESPACE"),
        pytest.param("GIT_INDEX_FILE", no_index, id="GIT_INDEX_FILE-no-index"),
        pytest.param(
            "GIT_INDEX_FILE", an_index_that_hides_the_edit, id="GIT_INDEX_FILE-hiding"
        ),
    ],
)
def test_a_variable_that_names_a_repository_does_not_steer_the_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    variable: str,
    value_for: Callable[[Seeded, Path], str],
) -> None:
    """A process that has `GIT_DIR` set to a bare repository would otherwise have every
    folder read as bare, and its status never asked; one that has `GIT_INDEX_FILE` set
    would have every status read the same index."""
    world = seeded(tmp_path)
    (world.clone / "README.md").write_text(
        "edited, never committed\n", encoding="utf-8"
    )
    (world.clone / "notes.txt").write_text("new, never committed\n", encoding="utf-8")
    commit_text(world.clone, "work.txt", "work\n", "work that is not pushed")
    before_code = guard().main([str(world.workspace)])
    before = capsys.readouterr()
    assert before_code == 1, (before.out, before.err)
    monkeypatch.setenv(variable, value_for(world, tmp_path))

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert (code, shown.out, shown.err) == (before_code, before.out, before.err)


# ---------------------------------------------------------------------------
# 11. a git command that fails once the repository is read is an error, never a clean
#     workspace
# ---------------------------------------------------------------------------

_FAILING_COMMANDS = ["status", "log", "for-each-ref"]

_RunGit = Callable[..., subprocess.CompletedProcess[str]]


def _git_failing_on(subcommand: str, real: _RunGit) -> _RunGit:
    """A `run_in_own_group` that answers `git -C <repository> <subcommand>` with an exit
    of 128 and runs every other command as it is."""

    def run(argv: Sequence[str], **options: object) -> subprocess.CompletedProcess[str]:
        words = list(argv)
        if words[:1] == ["git"] and words[3:4] == [subcommand]:
            return completed(
                "", 128, f"fatal: {subcommand} was made to fail by the case"
            )
        return real(argv, **options)

    return run


@pytest.mark.parametrize("subcommand", _FAILING_COMMANDS)
def test_a_git_command_that_fails_after_the_repo_was_read_is_an_error_not_a_clean_pass(
    subcommand: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`rev-parse --show-toplevel` succeeds, so `_require_repository` does not stop the
    run, and each command after it has to be checked for itself. A clone with one local
    branch and a commit that is not pushed asks every one of them."""
    world = seeded(tmp_path)
    commit_text(world.clone, "work.txt", "work\n", "work that is not pushed")
    monkeypatch.setattr(
        guard(),
        "run_in_own_group",
        _git_failing_on(subcommand, guard().run_in_own_group),
    )

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2, (
        "a workspace that could not be looked at is never reported as clean"
    )
    assert f"git {subcommand} failed in {world.clone}" in shown.err
    assert "exit 128" in shown.err
    assert "was made to fail by the case" in shown.err
    assert shown.out == "", "no line says the workspace is clean and pushed"


def test_a_corrupt_index_is_an_error_not_a_clean_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The real failure J4 found: git reads the repository and then cannot read its
    index, with an uncommitted edit in the work tree that a clean answer would lose."""
    world = seeded(tmp_path)
    (world.clone / "README.md").write_text(
        "an edit that exists nowhere else\n", encoding="utf-8"
    )
    (world.clone / ".git" / "index").write_bytes(b"not an index")

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2
    assert f"git status failed in {world.clone}" in shown.err
    assert "clean and pushed" not in shown.out
    assert shown.out == ""


# ---------------------------------------------------------------------------
# 12. a commit that a remote of any name holds is not missing from the remote
# ---------------------------------------------------------------------------


def test_a_clone_whose_only_remote_is_not_called_origin_is_clean_when_it_is_pushed(
    tmp_path: Path,
) -> None:
    world = seeded(tmp_path)
    git(world.clone, "remote", "rename", "origin", "upstream")
    commit_text(world.clone, "work.txt", "work\n", "work pushed to the renamed remote")
    git(world.clone, "push")
    assert git(world.clone, "remote").split() == ["upstream"]

    report = scan(world.workspace)

    assert report.findings == (), (
        "the remote is called upstream, and holds every commit"
    )


def test_a_commit_that_a_second_remote_holds_is_not_missing_from_the_remote(
    tmp_path: Path,
) -> None:
    world = seeded(tmp_path)
    mirror = bare_origin(tmp_path)
    git(world.clone, "remote", "add", "mirror", str(mirror))
    commit_text(world.clone, "work.txt", "work\n", "work that only the mirror holds")
    git(world.clone, "push", "mirror", "HEAD:refs/heads/mirrored")

    report = scan(world.workspace)

    assert report.findings == (), (
        "the branch's own upstream has not got the commit, but a ref of the mirror "
        "has, so no commit is missing from the remote"
    )


def test_a_commit_that_no_remote_of_any_name_holds_is_unpushed(tmp_path: Path) -> None:
    world = seeded(tmp_path)
    git(world.clone, "remote", "add", "mirror", str(bare_origin(tmp_path)))
    commit_text(world.clone, "work.txt", "work\n", "work that no remote holds")

    report = scan(world.workspace)

    assert (world.clone.name, guard().UNPUSHED) in pairs(report)


# ---------------------------------------------------------------------------
# 13. a setting that makes git print more around a commit does not change what is
#     counted
# ---------------------------------------------------------------------------


def _unpushed_signed_commit(world: Seeded, tmp_path: Path, *, detached: bool) -> None:
    """A signed commit on the clone that no remote holds, with `log.showSignature` set,
    as a container has it when VS Code copies the host's git configuration into it."""
    key = signing_key(tmp_path / "keys")
    verify_with(world.clone, key)
    if detached:
        git(world.clone, "checkout", "--detach")
    commit_signed(world.clone, "work.txt", "work\n", "signed work not pushed", key)
    show_signatures(world.clone)
    shown = git(world.clone, "log", "-1", "--format=%h %s").splitlines()
    assert len(shown) > 1, (
        "the setting is not in effect, so this case would pass for any code"
    )


@pytest.mark.parametrize("detached", [False, True], ids=["branch", "detached-head"])
def test_a_signed_commit_is_counted_once_when_git_prints_its_signature(
    tmp_path: Path, detached: bool
) -> None:
    world = seeded(tmp_path)
    _unpushed_signed_commit(world, tmp_path, detached=detached)

    report = scan(world.workspace)

    assert pairs(report) == [("general-dev", guard().UNPUSHED)]
    (finding,) = report.findings
    assert " holds 1 commit(s) " in finding.summary, finding.summary
    assert len(finding.details) == 1, finding.details
    assert finding.details[0].endswith(" signed work not pushed"), finding.details


# ---------------------------------------------------------------------------
# 14. a stash lives only in its repository, so it is lost with the volume
# ---------------------------------------------------------------------------


def stash(root: Path, message: str) -> None:
    """Set an edit to a tracked file of the work tree at `root` aside, as `git stash
    push -m <message>` does, which leaves the work tree clean."""
    (root / "README.md").write_text(f"{message}\n", encoding="utf-8")
    git(root, "stash", "push", "-m", message)


def test_a_stash_is_a_finding_and_ends_the_run_with_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = seeded(tmp_path)
    stash(world.clone, "set aside before lunch")

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    (line,) = finding_lines(shown.out)
    assert line.startswith(f"{world.clone}: "), line
    assert "stash" in line.removeprefix(f"{world.clone}: "), line
    assert "set aside before lunch" in shown.out
    assert shown.err == ""
    assert pairs(scan(world.workspace)) == [("general-dev", guard().STASHED)]


def test_every_entry_of_a_stash_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = seeded(tmp_path)
    stash(world.clone, "the first thing set aside")
    stash(world.clone, "the second thing set aside")

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    (finding,) = scan(world.workspace).findings
    assert len(finding.details) == 2, finding.details
    assert "the second thing set aside" in finding.details[0]
    assert "the first thing set aside" in finding.details[1]


def test_the_summary_of_a_stash_holds_the_number_of_its_entries(
    tmp_path: Path,
) -> None:
    """A report that is cut leaves detail lines out, and the summary is where the true
    number stays."""
    world = seeded(tmp_path)
    stash(world.clone, "the first thing set aside")
    stash(world.clone, "the second thing set aside")

    (finding,) = scan(world.workspace).findings

    assert finding.summary.startswith("2 stash entr"), finding.summary


def test_a_stash_is_reported_with_everything_else_the_repository_holds(
    tmp_path: Path,
) -> None:
    world = seeded(tmp_path)
    stash(world.clone, "set aside before lunch")
    (world.clone / "notes.txt").write_text("new\n", encoding="utf-8")
    commit_text(world.clone, "work.txt", "work\n", "work that is not pushed")

    report = scan(world.workspace)

    assert len(report.findings) == 3, [finding.summary for finding in report.findings]
    kinds = {finding.kind for finding in report.findings}
    assert kinds == {guard().UNCOMMITTED, guard().UNPUSHED, guard().STASHED}


def test_a_stash_that_was_dropped_is_not_a_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = seeded(tmp_path)
    stash(world.clone, "set aside before lunch")
    git(world.clone, "stash", "drop")

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 0, (shown.out, shown.err)
    assert "is clean and pushed" in shown.out


def test_a_stash_whose_log_has_expired_is_still_a_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`git stash list` reads the log of `refs/stash` and shows nothing once it has
    expired, but the ref still holds the work, so the ref is what the guard asks."""
    world = seeded(tmp_path)
    stash(world.clone, "set aside before lunch")
    git(world.clone, "reflog", "expire", "--expire=all", "refs/stash")
    assert git(world.clone, "stash", "list") == "", "the case has no log to read"

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert pairs(scan(world.workspace)) == [("general-dev", guard().STASHED)]


@pytest.mark.parametrize("made_in", ["the clone", "the linked worktree"])
def test_a_stash_that_worktrees_share_is_reported_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], made_in: str
) -> None:
    """A stash belongs to the repository, not to a work tree: `git stash list` shows the
    same entries in every worktree, so the first worktree that is walked reports them
    and the others do not."""
    world = seeded(tmp_path)
    linked = world.workspace / "linked"
    git(world.clone, "worktree", "add", "--detach", str(linked))
    stash(world.clone if made_in == "the clone" else linked, "set aside before lunch")
    assert git(linked, "stash", "list") == git(world.clone, "stash", "list"), (
        "the two work trees read one stash"
    )

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    (line,) = finding_lines(shown.out)
    assert line.startswith(f"{world.clone}: "), "the first work tree that is walked"
    assert "stash" in line.removeprefix(f"{world.clone}: "), line
    assert shown.out.count("set aside before lunch") == 1


def test_a_stash_in_a_bare_clone_behind_a_gitfile_is_a_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`git stash list` refuses to run in a bare repository, so the guard cannot ask it:
    the stash of a bare clone is made in one of its linked worktrees."""
    layout = bare_clone_behind_a_gitfile(tmp_path)
    worktree = add_worktree(layout, "work")
    stash(worktree, "set aside in a worktree of the bare clone")

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    (line,) = finding_lines(shown.out)
    assert line.startswith(f"{layout.project}: "), line
    assert "stash" in line.removeprefix(f"{layout.project}: "), line
    assert "set aside in a worktree of the bare clone" in shown.out
    assert shown.err == ""


def test_a_stash_of_a_bare_clone_whose_worktree_is_gone_is_a_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    worktree = add_worktree(layout, "work")
    stash(worktree, "set aside in a worktree that is gone")
    git(layout.bare, "worktree", "remove", str(worktree))

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    (line,) = finding_lines(shown.out)
    assert line.startswith(f"{layout.project}: "), line
    assert "stash" in line.removeprefix(f"{layout.project}: "), line
    assert "set aside in a worktree that is gone" in shown.out


def test_a_failing_reflog_is_an_error_not_a_clean_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = seeded(tmp_path)
    stash(world.clone, "set aside before lunch")
    monkeypatch.setattr(
        guard(), "run_in_own_group", _git_failing_on("reflog", guard().run_in_own_group)
    )

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2, "a stash that could not be read is never reported as absent"
    assert f"git reflog failed in {world.clone}" in shown.err
    assert shown.out == ""


# ---------------------------------------------------------------------------
# 15. a tag whose commit no remote-tracking ref contains is lost with the volume
#
# The guard reads no network, so it cannot ask a remote which tags it holds. A tag is
# unpushed when the commit it names, the peeled one for an annotated tag, is contained
# by no remote-tracking ref.
# ---------------------------------------------------------------------------


def tag(
    root: Path, name: str, target: str = "HEAD", *, annotated: bool = False
) -> None:
    """A lightweight tag, or with `annotated` an annotated one, on `target`."""
    arguments = ["tag", "-a", "-m", f"annotated {name}"] if annotated else ["tag"]
    git(root, *arguments, name, target)


def a_commit_no_branch_holds(
    root: Path, subject: str, *names: str, annotated: bool = False
) -> str:
    """A commit on top of HEAD that no branch holds, tagged with each of `names`, and
    HEAD put back on the branch it was on: the tags are the only refs that reach it."""
    branch = branch_of(root)
    git(root, "checkout", "--quiet", "--detach")
    commit = commit_text(root, f"{uuid.uuid4().hex}.txt", "x\n", subject)
    for name in names:
        tag(root, name, annotated=annotated)
    git(root, "checkout", "--quiet", branch)
    return commit


def many_tags_on_one_commit(root: Path, count: int, scratch: Path) -> list[str]:
    """`count` lightweight tags on one commit that no branch holds, made with one
    `git update-ref --stdin` whose instructions are read from a file in `scratch`; the
    names, in the order git lists them."""
    commit = a_commit_no_branch_holds(root, "work that only the tags hold")
    names = sorted(f"tag-{number:05d}" for number in range(count))
    instructions = scratch / f"instructions-{uuid.uuid4().hex}.txt"
    instructions.write_text(
        "".join(f"create refs/tags/{name} {commit}\n" for name in names),
        encoding="utf-8",
    )
    with instructions.open(encoding="utf-8") as handle:
        subprocess.run(
            [resolve_executable("git"), "-C", str(root), "update-ref", "--stdin"],
            stdin=handle,
            check=True,
            capture_output=True,
            timeout=_timeout(),
        )
    return names


class _RecordedRun:
    """`run_in_own_group`, recording every call it is given before it makes it."""

    def __init__(self, real: _RunGit) -> None:
        self._real = real
        self.calls: list[tuple[list[str], dict[str, object]]] = []

    def __call__(
        self, argv: Sequence[str], **options: object
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), dict(options)))
        return self._real(argv, **options)


@pytest.mark.parametrize("annotated", [False, True], ids=["lightweight", "annotated"])
def test_a_tag_whose_commit_no_remote_ref_contains_is_a_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], annotated: bool
) -> None:
    world = seeded(tmp_path)
    a_commit_no_branch_holds(world.clone, "release work", "v1.0", annotated=annotated)

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    (line,) = finding_lines(shown.out)
    assert line.startswith(f"{world.clone}: "), line
    assert "tag" in line.removeprefix(f"{world.clone}: "), line
    assert "v1.0" in shown.out
    assert shown.err == ""
    report = scan(world.workspace)
    assert pairs(report) == [("general-dev", guard().UNPUSHED_TAG)]
    (finding,) = report.findings
    assert finding.details == ("v1.0",)


def test_every_tag_no_remote_ref_contains_is_named_and_no_other(
    tmp_path: Path,
) -> None:
    world = seeded(tmp_path)
    tag(world.clone, "z-on-a-pushed-commit")
    a_commit_no_branch_holds(
        world.clone, "first release", "a-annotated", annotated=True
    )
    tag(world.clone, "c-nested", "a-annotated", annotated=True)
    a_commit_no_branch_holds(world.clone, "second release", "b-lightweight")

    report = scan(world.workspace)

    assert len(report.findings) == 1, [item.summary for item in report.findings]
    (finding,) = report.findings
    assert finding.details == ("a-annotated", "b-lightweight", "c-nested")
    assert finding.summary.startswith("3 tag(s)"), finding.summary


@pytest.mark.parametrize("annotated", [False, True], ids=["lightweight", "annotated"])
@pytest.mark.parametrize("target", ["HEAD", "HEAD~1"], ids=["tip", "ancestor-of-tip"])
def test_a_tag_on_a_commit_a_remote_tracking_ref_contains_is_not_a_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], annotated: bool, target: str
) -> None:
    world = seeded(tmp_path)
    commit_text(world.clone, "second.txt", "second\n", "second")
    git(world.clone, "push", "origin", "HEAD")
    tag(world.clone, "v1.0", target, annotated=annotated)
    assert "v1.0" in git(world.clone, "tag", "--list").split()

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 0, (shown.out, shown.err)
    assert "v1.0" not in shown.out


def test_a_tag_on_a_commit_only_a_second_remote_holds_is_not_a_finding(
    tmp_path: Path,
) -> None:
    world = seeded(tmp_path)
    mirror = bare_origin(tmp_path)
    git(world.clone, "remote", "add", "mirror", str(mirror))
    commit_text(world.clone, "work.txt", "work\n", "work that only the mirror holds")
    git(world.clone, "push", "mirror", "HEAD:refs/heads/mirrored")
    tag(world.clone, "v1.0")

    report = scan(world.workspace)

    assert report.findings == (), (
        "a remote-tracking ref of the mirror contains the commit, whatever the remote "
        "is called"
    )


def test_a_tag_on_a_commit_a_local_branch_holds_is_a_finding_besides_the_branchs(
    tmp_path: Path,
) -> None:
    world = seeded(tmp_path)
    commit_text(world.clone, "work.txt", "work\n", "work that is not pushed")
    tag(world.clone, "v1.0")

    report = scan(world.workspace)

    assert len(report.findings) == 2, [item.summary for item in report.findings]
    assert {finding.kind for finding in report.findings} == {
        guard().UNPUSHED,
        guard().UNPUSHED_TAG,
    }


def test_a_tag_in_a_repository_with_no_remote_is_a_finding_as_its_commits_are(
    tmp_path: Path,
) -> None:
    """A repository with no remote has no remote-tracking ref, so the branch checks
    already call every commit of it unpushed; the tag is held to the same measure."""
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "a.txt", "a\n", "the only commit")
    tag(root, "v1.0")

    report = scan(root)

    assert len(report.findings) == 3, [item.summary for item in report.findings]
    assert {finding.kind for finding in report.findings} == {
        guard().NO_UPSTREAM,
        guard().UNPUSHED,
        guard().UNPUSHED_TAG,
    }


def test_a_tag_that_names_no_commit_is_not_judged(tmp_path: Path) -> None:
    """A tree has no commit for a remote-tracking ref to contain, so a tag on one says
    nothing about whether work is held; the commit tag beside it is still found."""
    world = seeded(tmp_path)
    tree = git(world.clone, "rev-parse", "HEAD^{tree}").strip()
    git(world.clone, "tag", "-a", "-m", "a tree", "a-tree", tree)
    a_commit_no_branch_holds(world.clone, "release work", "v1.0")

    report = scan(world.workspace)

    assert len(report.findings) == 1, [item.summary for item in report.findings]
    (finding,) = report.findings
    assert finding.details == ("v1.0",)


def test_the_number_of_git_calls_does_not_grow_with_the_number_of_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def scanned(count: int) -> tuple[int, tuple[str, ...]]:
        world = seeded(tmp_path)
        names = many_tags_on_one_commit(world.clone, count, tmp_path)
        with monkeypatch.context() as patch:
            recorded = _RecordedRun(guard().run_in_own_group)
            patch.setattr(guard(), "run_in_own_group", recorded)
            report = scan(world.workspace)
        assert len(report.findings) == 1, [item.summary for item in report.findings]
        (finding,) = report.findings
        assert finding.details == tuple(names), "every tag is named, in git's order"
        return len(recorded.calls), finding.details

    few_calls, few = scanned(3)
    many_calls, many = scanned(300)

    assert (len(few), len(many)) == (3, 300)
    assert many_calls == few_calls, "the tags are asked for together, not one by one"


def test_tags_that_worktrees_share_are_reported_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = seeded(tmp_path)
    a_commit_no_branch_holds(world.clone, "release work", "v1.0")
    linked = world.workspace / "linked"
    git(world.clone, "worktree", "add", "--detach", str(linked))
    assert git(linked, "tag", "--list") == git(world.clone, "tag", "--list")

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    (line,) = finding_lines(shown.out)
    assert line.startswith(f"{world.clone}: "), "the first work tree that is walked"
    assert shown.out.count("v1.0") == 1


def test_a_tag_in_a_bare_clone_behind_a_gitfile_is_a_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = bare_clone_behind_a_gitfile(tmp_path)
    add_worktree(layout, "work")
    tree = git(layout.bare, "rev-parse", f"{layout.branch}^{{tree}}").strip()
    commit = git(
        layout.bare, "commit-tree", tree, "-p", layout.branch, "-m", "release"
    ).strip()
    git(layout.bare, "tag", "v1.0", commit)

    code = guard().main([str(layout.workspace)])

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    (line,) = finding_lines(shown.out)
    assert line.startswith(f"{layout.project}: "), line
    assert "v1.0" in shown.out
    assert shown.err == ""


def test_a_tag_of_a_bare_clone_that_has_no_remote_tracking_ref_is_a_finding(
    tmp_path: Path,
) -> None:
    """The clone `git clone --bare` makes has no remote-tracking ref, so its branch
    commits are unpushed in the guard's eyes, and so is a tag on one."""
    layout = unfetched_bare_clone(tmp_path)
    git(layout.bare, "tag", "v1.0", layout.branch)

    report = scan(layout.workspace)

    tags = [finding for finding in report.findings if finding.details == ("v1.0",)]
    assert len(tags) == 1, [item.summary for item in report.findings]
    assert tags[0].kind == guard().UNPUSHED_TAG


@pytest.mark.parametrize("word", ["refs/tags", "rev-list"])
def test_a_failing_tag_query_is_an_error_not_a_clean_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    word: str,
) -> None:
    world = seeded(tmp_path)
    a_commit_no_branch_holds(world.clone, "release work", "v1.0")
    real: _RunGit = guard().run_in_own_group

    def fail_on_word(
        argv: Sequence[str], **options: object
    ) -> subprocess.CompletedProcess[str]:
        if argv[:1] == ["git"] and word in argv:
            return completed("", 128, "fatal: made to fail by the case")
        return real(argv, **options)

    monkeypatch.setattr(guard(), "run_in_own_group", fail_on_word)

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2, "a tag that could not be read is never reported as absent"
    assert f"failed in {world.clone}" in shown.err
    assert shown.out == ""


def test_a_failing_call_that_has_an_option_before_its_subcommand_names_the_subcommand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The guard asks `git --git-dir=.git rev-parse --absolute-git-dir` of each
    repository, so the first word after the repository is an option, and the message
    names the subcommand, which is the first word that is not one."""
    world = seeded(tmp_path)
    real: _RunGit = guard().run_in_own_group

    def fail_on_the_option(
        argv: Sequence[str], **options: object
    ) -> subprocess.CompletedProcess[str]:
        if "--absolute-git-dir" in argv:
            return completed("", 128, "fatal: made to fail by the case")
        return real(argv, **options)

    monkeypatch.setattr(guard(), "run_in_own_group", fail_on_the_option)

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2, (shown.out, shown.err)
    assert f"git rev-parse failed in {world.clone}" in shown.err, shown.err
    assert "--git-dir" not in shown.err, "an option is not the name of the call"


# ---------------------------------------------------------------------------
# 16. a git call that does not answer ends the guard, and does not hang the target
# ---------------------------------------------------------------------------

# The variable the guard reads its deadline from, as `docs/devcontainer.md` names it.
GIT_TIMEOUT_VARIABLE = "WORKSPACE_GUARD_GIT_TIMEOUT_SECONDS"

# The variable the guard reads the most lines of its report from, as the same page
# names it.
REPORT_LIMIT_VARIABLE = "WORKSPACE_GUARD_REPORT_LIMIT"


@pytest.fixture(autouse=True)
def _no_setting_from_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """A case starts with no setting in its environment, whatever the person who runs
    the suite has exported, and sets the ones it is about."""
    monkeypatch.delenv(GIT_TIMEOUT_VARIABLE, raising=False)
    monkeypatch.delenv(REPORT_LIMIT_VARIABLE, raising=False)


# A `git` that runs the real one, except for one subcommand, which it answers by
# printing a marker on both streams and then waiting. It ends itself after the lifetime
# the suites give a stand-in that never answers, so a guard that sets no deadline gets
# an answer from it and the case fails on its assertion in place of never ending. It
# records its process id, so that a case can say the guard ended it. When it is given a
# fifo it also starts a child, which stays in its process group and waits longer than it
# does, so that a guard that ends only the `git` it started, and waits for it to end,
# still finds the child running. The child holds the write end of the fifo, so that the
# read end says when the child is gone, and records its own process id after it has
# opened it.
_HANGING_GIT = """#!__INTERPRETER__
import os
import sys
import threading

REAL = __REAL__
HANGS_ON = __HANGS_ON__
MARKER = __MARKER__
PID_FILE = __PID_FILE__
LIFETIME = __LIFETIME__
EXIT_AFTER_THE_LIFETIME = __EXIT__
CHILD_FIFO = __CHILD_FIFO__
CHILD_PID_FILE = __CHILD_PID_FILE__
CHILD_LIFETIME = __CHILD_LIFETIME__

words = sys.argv[1:]
after_the_repository = words[2:] if words[:1] == ["-C"] else words
subcommand = next((w for w in after_the_repository if not w.startswith("-")), "")
if subcommand == HANGS_ON:
    if CHILD_FIFO and os.fork() == 0:
        writer = os.open(CHILD_FIFO, os.O_WRONLY)
        with open(CHILD_PID_FILE, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
        threading.Event().wait(CHILD_LIFETIME)
        os._exit(0)
    with open(PID_FILE, "w", encoding="utf-8") as handle:
        handle.write(str(os.getpid()))
    for stream in (sys.stdout, sys.stderr):
        stream.write(MARKER)
        stream.flush()
    threading.Event().wait(LIFETIME)
    sys.exit(EXIT_AFTER_THE_LIFETIME)
os.execv(REAL, [REAL, *words])
"""


# What the stand-in exits with when it waited its whole lifetime, which no git does.
_EXIT_OF_A_GIT_THAT_WAITED_IT_OUT = 97

# How many times the lifetime of the stand-in its child waits, which is more than once.
_CHILD_LIFETIME_FACTOR = 2


@dataclass(frozen=True)
class HangingGit:
    """The `git` that never answers one subcommand: what it prints before it waits, the
    file that holds its process id, and, when it starts a child, the fifo whose write
    end the child holds and the file that holds the child's process id."""

    marker: str
    pid_file: Path
    child_fifo: Path | None = None
    child_pid_file: Path | None = None


def a_git_that_hangs_on(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    subcommand: str,
    *,
    with_a_child: bool = False,
) -> HangingGit:
    """Put a `git` first on PATH that never answers `subcommand`, and runs every other
    call as the real one does. Whatever a case runs git for goes through it from here
    on, so a case makes its repositories first. With `with_a_child` the call also
    starts a child that waits as long as it does. The guard's calls other than
    `subcommand` are given a deadline of their own, so that only the one meant to hang
    has the short one."""
    real = shutil.which("git")
    assert real is not None, "git must be installed to run this suite"
    folder = tmp_path / f"hanging-git-{uuid.uuid4().hex}"
    folder.mkdir()
    marker = f"printed-by-git-{uuid.uuid4().hex}"
    pid_file = folder / "pid"
    child_fifo = folder / "child-is-running" if with_a_child else None
    child_pid_file = folder / "child-pid" if with_a_child else None
    if child_fifo is not None:
        os.mkfifo(child_fifo)
    script = (
        _HANGING_GIT.replace("__INTERPRETER__", sys.executable)
        .replace("__REAL__", repr(real))
        .replace("__HANGS_ON__", repr(subcommand))
        .replace("__MARKER__", repr(marker))
        .replace("__PID_FILE__", repr(str(pid_file)))
        .replace("__LIFETIME__", repr(stand_in_lifetime_seconds()))
        .replace("__EXIT__", repr(_EXIT_OF_A_GIT_THAT_WAITED_IT_OUT))
        .replace("__CHILD_FIFO__", repr(str(child_fifo or "")))
        .replace("__CHILD_PID_FILE__", repr(str(child_pid_file or "")))
        .replace(
            "__CHILD_LIFETIME__",
            repr(stand_in_lifetime_seconds() * _CHILD_LIFETIME_FACTOR),
        )
    )
    executable = folder / "git"
    executable.write_text(script, encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(
        guard(),
        "run_in_own_group",
        _answering_calls_given_their_own_deadline(guard().run_in_own_group, subcommand),
    )
    return HangingGit(marker, pid_file, child_fifo, child_pid_file)


# The deadline of a git call that a case that hangs another one means to have answered,
# read through `read_positive_seconds` as `command_wait_support` reads the others. The
# guard has one deadline for every call, and a case sets it short for the call that is
# meant to hang, so a real call that is slow on a loaded machine would be ended by it
# too. The default is well above what a real git call needs on such a machine.
_ANSWER_DEADLINE_ENV_VAR = "WORKSPACE_GUARD_TEST_ANSWER_DEADLINE_SECONDS"
_ANSWER_DEADLINE_DEFAULT_SECONDS = 60.0


def _answer_deadline() -> int:
    """The whole seconds a git call that is meant to answer is given in a case that
    hangs another one, rounded up."""
    return math.ceil(
        read_positive_seconds(
            _ANSWER_DEADLINE_ENV_VAR, _ANSWER_DEADLINE_DEFAULT_SECONDS
        )
    )


def _answering_calls_given_their_own_deadline(
    real: _RunGit, hanging_subcommand: str
) -> _RunGit:
    """A `run_in_own_group` that gives the call to `hanging_subcommand` the deadline it
    is asked for, and every other call at least `_answer_deadline()` seconds."""

    def run(
        argv: Sequence[str], *, env: Mapping[str, str], timeout: int
    ) -> subprocess.CompletedProcess[str]:
        if _subcommand_of(argv) == hanging_subcommand:
            return real(argv, env=env, timeout=timeout)
        return real(argv, env=env, timeout=max(timeout, _answer_deadline()))

    return run


def _deadline() -> int:
    """The whole seconds a case gives the guard for one git call: the deadline the
    suites give a command that never answers, rounded up."""
    return math.ceil(deadline_seconds())


def _subcommand_of(argv: Sequence[str]) -> str:
    """The git subcommand of `git -C <repository> <words>`: the first word that is not
    an option."""
    return next(word for word in argv[3:] if not word.startswith("-"))


def test_the_module_names_the_variable_the_docs_name() -> None:
    assert getattr(guard(), "GIT_TIMEOUT_ENV_VAR", None) == GIT_TIMEOUT_VARIABLE


@pytest.mark.parametrize("subcommand", ["rev-parse", "status", "for-each-ref", "log"])
def test_a_git_call_that_does_not_answer_ends_the_guard_with_2_and_names_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    subcommand: str,
) -> None:
    world = seeded(tmp_path)
    commit_text(world.clone, "work.txt", "work\n", "work that is not pushed")
    hung = a_git_that_hangs_on(monkeypatch, tmp_path, subcommand)
    monkeypatch.setenv(GIT_TIMEOUT_VARIABLE, str(_deadline()))

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2, (shown.out, shown.err)
    assert shown.out == "", "a workspace that was not looked at is reported as nothing"
    assert f"git {subcommand} " in shown.err, shown.err
    assert str(world.clone) in shown.err, "the repository it was asked in"
    assert f"{_deadline()} second" in shown.err, "how long it was given"
    assert GIT_TIMEOUT_VARIABLE in shown.err, "how to give it longer"
    assert hung.marker not in shown.out + shown.err, "nothing git printed is repeated"


def test_a_git_call_that_timed_out_is_ended_and_not_left_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = seeded(tmp_path)
    hung = a_git_that_hangs_on(monkeypatch, tmp_path, "status")
    monkeypatch.setenv(GIT_TIMEOUT_VARIABLE, str(_deadline()))

    code = guard().main([str(world.workspace)])

    capsys.readouterr()
    assert code == 2
    pid = int(hung.pid_file.read_text(encoding="utf-8"))
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_a_case_that_hangs_one_git_call_gives_the_calls_that_answer_their_own_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = seeded(tmp_path)
    # What is recorded is what reaches the call that runs git, so it is set up first and
    # the stand-in is put around it.
    recorded = _RecordedRun(guard().run_in_own_group)
    monkeypatch.setattr(guard(), "run_in_own_group", recorded)
    a_git_that_hangs_on(monkeypatch, tmp_path, "status")
    monkeypatch.setenv(GIT_TIMEOUT_VARIABLE, str(_deadline()))

    code = guard().main([str(world.workspace)])

    capsys.readouterr()
    assert code == 2
    hanging = {
        options["timeout"]
        for argv, options in recorded.calls
        if _subcommand_of(argv) == "status"
    }
    answering = {
        options["timeout"]
        for argv, options in recorded.calls
        if _subcommand_of(argv) != "status"
    }
    assert hanging == {_deadline()}, "the call meant to hang keeps the short deadline"
    assert answering, "the guard made calls before the one that hangs"
    assert answering == {max(_deadline(), _answer_deadline())}


def test_a_git_call_that_timed_out_is_ended_with_what_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = seeded(tmp_path)
    hung = a_git_that_hangs_on(monkeypatch, tmp_path, "status", with_a_child=True)
    assert hung.child_fifo is not None and hung.child_pid_file is not None
    monkeypatch.setenv(GIT_TIMEOUT_VARIABLE, str(_deadline()))
    # The child holds the write end of the fifo for as long as it lives. The read end
    # is opened before the guard runs, so that the child can open the write end.
    reader = os.open(hung.child_fifo, os.O_RDONLY | os.O_NONBLOCK)
    try:
        code = guard().main([str(world.workspace)])

        capsys.readouterr()
        assert code == 2
        assert hung.child_pid_file.exists(), "git started its child before it was ended"
        child = hung.child_pid_file.read_text(encoding="utf-8")
        gone, _, _ = select.select([reader], [], [], deadline_seconds())
        assert gone, f"process {child}, started by the git that was ended, still runs"
        assert os.read(reader, 1) == b"", f"process {child} still holds the fifo"
    finally:
        os.close(reader)


_NOT_A_POSITIVE_WHOLE_NUMBER = [
    pytest.param("0", id="zero"),
    pytest.param("-1", id="negative"),
    pytest.param("1.5", id="fraction"),
    pytest.param("1e3", id="exponent"),
    pytest.param("soon", id="word"),
    pytest.param("", id="empty"),
    pytest.param(" 5", id="leading-space"),
    pytest.param("5 ", id="trailing-space"),
    pytest.param("+5", id="plus-sign"),
    pytest.param("5_0", id="underscore"),
    pytest.param("0x10", id="hexadecimal"),
    pytest.param(chr(0x663), id="arabic-indic-digit"),
    pytest.param("9" * 5000, id="more-digits-than-python-reads"),
]


@pytest.mark.parametrize("raw", _NOT_A_POSITIVE_WHOLE_NUMBER)
def test_a_deadline_that_is_not_a_positive_whole_number_is_refused_before_git_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    raw: str,
) -> None:
    world = seeded(tmp_path)
    monkeypatch.setenv(GIT_TIMEOUT_VARIABLE, raw)
    recorded = _RecordedRun(guard().run_in_own_group)
    monkeypatch.setattr(guard(), "run_in_own_group", recorded)

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2, (shown.out, shown.err)
    assert GIT_TIMEOUT_VARIABLE in shown.err
    assert shown.out == ""
    assert recorded.calls == [], "no git was run under a setting that was refused"


def test_a_deadline_too_large_to_wait_for_is_refused_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The interpreter cannot wait this long, and says so with an exception that is no
    verdict: a status of 1 would read as work that is not pushed."""
    world = seeded(tmp_path)
    monkeypatch.setenv(GIT_TIMEOUT_VARIABLE, "9" * 40)

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2, (shown.out, shown.err)
    assert GIT_TIMEOUT_VARIABLE in shown.err
    assert shown.out == ""


def an_ordinary_workspace_that_holds_everything(tmp_path: Path) -> Path:
    """A workspace in which the guard asks git every question it has: an uncommitted
    change, a stash, a tag, an unpushed commit and a linked worktree."""
    world = seeded(tmp_path)
    stash(world.clone, "set aside before lunch")
    a_commit_no_branch_holds(world.clone, "release work", "v1.0")
    commit_text(world.clone, "work.txt", "work\n", "work that is not pushed")
    (world.clone / "notes.txt").write_text("new\n", encoding="utf-8")
    git(world.clone, "worktree", "add", "--detach", str(world.workspace / "linked"))
    return world.workspace


def a_bare_clone_workspace(tmp_path: Path) -> Path:
    """A workspace with a bare clone behind a gitfile, which is read with the calls that
    an ordinary clone is not."""
    layout = bare_clone_behind_a_gitfile(tmp_path)
    add_worktree(layout, "work")
    return layout.workspace


_QUESTIONS_OF_AN_ORDINARY_WORKSPACE = {
    "rev-parse",
    "status",
    "for-each-ref",
    "log",
    "symbolic-ref",
    "reflog",
    "rev-list",
}


@pytest.mark.parametrize(
    ("workspace_of", "questions"),
    [
        pytest.param(
            an_ordinary_workspace_that_holds_everything,
            _QUESTIONS_OF_AN_ORDINARY_WORKSPACE,
            id="ordinary",
        ),
        pytest.param(a_bare_clone_workspace, {"rev-parse", "for-each-ref"}, id="bare"),
    ],
)
def test_every_git_call_is_given_the_deadline_the_variable_sets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workspace_of: Callable[[Path], Path],
    questions: set[str],
) -> None:
    workspace = workspace_of(tmp_path)
    seconds = _deadline() + 5
    monkeypatch.setenv(GIT_TIMEOUT_VARIABLE, str(seconds))
    recorded = _RecordedRun(guard().run_in_own_group)
    monkeypatch.setattr(guard(), "run_in_own_group", recorded)

    guard().main([str(workspace)])

    capsys.readouterr()
    asked = {_subcommand_of(argv) for argv, _ in recorded.calls}
    assert questions <= asked, sorted(asked)
    deadlines = [options.get("timeout") for _, options in recorded.calls]
    assert deadlines == [seconds] * len(recorded.calls), (
        "a call without the deadline can hang the make target"
    )


def test_every_git_call_is_given_the_default_deadline_when_the_variable_is_unset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    default = getattr(guard(), "DEFAULT_GIT_TIMEOUT_SECONDS", None)
    assert isinstance(default, int), "the default is a named whole number of seconds"
    assert default > 0
    workspace = an_ordinary_workspace_that_holds_everything(tmp_path)
    monkeypatch.delenv(GIT_TIMEOUT_VARIABLE, raising=False)
    recorded = _RecordedRun(guard().run_in_own_group)
    monkeypatch.setattr(guard(), "run_in_own_group", recorded)

    guard().main([str(workspace)])

    capsys.readouterr()
    assert recorded.calls, "the guard asked git something"
    assert {options.get("timeout") for _, options in recorded.calls} == {default}


# ---------------------------------------------------------------------------
# 17. a long report is cut at a limit, and the cut hides no verdict
# ---------------------------------------------------------------------------

# A limit that a case gives the command, which any positive whole number is.
_A_LIMIT = "25"

# What a cut report says it left out: how many findings, and how many detail lines.
_LEFT_OUT = re.compile(r"(\d+) finding\(s\) and (\d+) detail line\(s\) left out")


def a_report_of(*detail_counts: int, repositories: int = 0) -> Report:
    """A report with a finding for each count, holding that many detail lines, and
    `repositories` that were checked: how long a report is, without a repository for
    each line of it."""
    findings = tuple(
        guard().Finding(
            f"/workspace/repo-{number}",
            guard().UNCOMMITTED,
            f"finding {number}",
            tuple(f"detail {number}.{line}" for line in range(count)),
        )
        for number, count in enumerate(detail_counts)
    )
    checked = tuple(f"/workspace/repo-{number}" for number in range(repositories))
    report: Report = guard().Report("/workspace", checked, findings)
    return report


def written_in_full(report: Report) -> list[str]:
    """The lines of a report that holds findings, with nothing cut: a line for each
    finding, and the details under it, indented."""
    lines: list[str] = []
    for finding in report.findings:
        lines.append(f"{finding.repository}: {finding.summary}")
        lines.extend(f"    {detail}" for detail in finding.details)
    return lines


@dataclass(frozen=True)
class Printed:
    """What the guard ended a run with: its status and the lines it wrote."""

    code: int
    lines: list[str]


def printed_for(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    report: Report,
    limit: int | None,
) -> Printed:
    """Run the guard as the command does over `report`, which it is given in place of
    the report of a workspace, with `limit` as the setting, or with the setting unset
    when `limit` is None."""
    monkeypatch.setattr(guard(), "scan", lambda workspace, seconds: report)
    if limit is not None:
        monkeypatch.setenv(REPORT_LIMIT_VARIABLE, str(limit))
    code: int = guard().main([report.workspace])
    shown = capsys.readouterr()
    assert shown.err == "", "a cut report is still a report, and nothing goes to stderr"
    return Printed(code, shown.out.splitlines())


def left_out(lines: list[str]) -> tuple[int, int]:
    """The two counts in the note that ends a cut report: findings, then detail lines.
    The note is its last line, the only line with the counts, and names the setting that
    shows the rest."""
    notes = [line for line in lines if _LEFT_OUT.search(line)]
    assert len(notes) == 1, lines
    assert lines[-1] == notes[0], "the note is the last line"
    assert REPORT_LIMIT_VARIABLE in notes[0], "the note names the setting"
    found = _LEFT_OUT.search(notes[0])
    assert found is not None
    return int(found.group(1)), int(found.group(2))


def test_the_module_names_the_report_limit_variable_the_docs_name() -> None:
    assert getattr(guard(), "REPORT_LIMIT_ENV_VAR", None) == REPORT_LIMIT_VARIABLE
    assert REPORT_LIMIT_VARIABLE in getattr(guard(), "SETTING_ENV_VARS", ()), (
        "the command hands the container each variable named there"
    )


@pytest.mark.parametrize("limit", [3, 4])
def test_a_report_that_fits_the_limit_is_printed_whole_with_no_note(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    limit: int,
) -> None:
    report = a_report_of(3, 3, 3)

    printed = printed_for(monkeypatch, capsys, report, limit)

    assert printed.code == 1
    assert printed.lines == written_in_full(report)


@pytest.mark.parametrize(("findings", "limit"), [(7, 3), (4, 3), (2, 1)])
def test_findings_past_the_limit_are_left_out_and_counted(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    findings: int,
    limit: int,
) -> None:
    report = a_report_of(*[1] * findings)

    printed = printed_for(monkeypatch, capsys, report, limit)

    assert printed.code == 1
    assert printed.lines[:-1] == written_in_full(a_report_of(*[1] * limit)), (
        "the first findings are printed, each whole"
    )
    left = findings - limit
    assert left_out(printed.lines) == (left, left), "each left-out finding held a line"


@pytest.mark.parametrize(("details", "limit"), [(12, 5), (6, 5), (2, 1)])
def test_detail_lines_past_the_limit_are_left_out_and_counted(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    details: int,
    limit: int,
) -> None:
    report = a_report_of(details)

    printed = printed_for(monkeypatch, capsys, report, limit)

    assert printed.code == 1
    assert printed.lines[:-1] == written_in_full(report)[: 1 + limit], (
        "the finding is printed, with its first details"
    )
    assert left_out(printed.lines) == (0, details - limit)


@pytest.mark.parametrize(
    ("shapes", "limit"),
    [((10, 2, 2, 2), 2), ((1, 1, 1), 1), ((5, 0, 7), 2), ((4,), 3)],
)
def test_the_cut_counts_what_the_left_out_findings_held_with_the_left_out_details(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    shapes: tuple[int, ...],
    limit: int,
) -> None:
    report = a_report_of(*shapes)
    printed_shapes, left_shapes = shapes[:limit], shapes[limit:]

    printed = printed_for(monkeypatch, capsys, report, limit)

    assert printed.code == 1
    assert len(finding_lines("\n".join(printed.lines[:-1]))) == len(printed_shapes)
    details_printed = [line for line in printed.lines if line.startswith(" ")]
    assert len(details_printed) == sum(min(count, limit) for count in printed_shapes)
    cut_from_printed = sum(max(count - limit, 0) for count in printed_shapes)
    assert left_out(printed.lines) == (
        len(left_shapes),
        cut_from_printed + sum(left_shapes),
    )


def test_the_list_of_clean_repositories_is_cut_and_its_first_line_keeps_the_count(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report = a_report_of(repositories=7)
    limit = 3

    printed = printed_for(monkeypatch, capsys, report, limit)

    assert printed.code == 0
    assert printed.lines[0] == (
        "every repository under /workspace is clean and pushed (7 checked):"
    ), "the verdict and the number checked are the whole report's"
    assert printed.lines[1:-1] == [f"  /workspace/repo-{n}" for n in range(limit)]
    assert left_out(printed.lines) == (0, 7 - limit)


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_a_cut_report_ends_with_the_status_and_the_first_line_of_the_whole_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    limit: int,
) -> None:
    workspace = an_ordinary_workspace_that_holds_everything(tmp_path)
    report = scan(workspace)
    kinds_past_the_cut = {finding.kind for finding in report.findings[limit:]}
    kinds_printed = {finding.kind for finding in report.findings[:limit]}
    assert kinds_past_the_cut - kinds_printed, "a kind of finding is only past the cut"
    in_full = sum(1 + len(finding.details) for finding in report.findings)

    monkeypatch.setenv(REPORT_LIMIT_VARIABLE, str(in_full))
    whole = Printed(
        guard().main([str(workspace)]), capsys.readouterr().out.splitlines()
    )
    monkeypatch.setenv(REPORT_LIMIT_VARIABLE, str(limit))
    cut = Printed(guard().main([str(workspace)]), capsys.readouterr().out.splitlines())

    assert whole.code == 1
    assert cut.code == whole.code, "the cut does not change the verdict"
    assert cut.lines[0] == whole.lines[0], "nor the first line"
    printed_findings = finding_lines("\n".join(cut.lines[:-1]))
    assert len(printed_findings) == limit
    printed_details = [line for line in cut.lines[:-1] if line.startswith(" ")]
    findings_left, details_left = left_out(cut.lines)
    assert findings_left == len(report.findings) - limit
    in_total = sum(len(finding.details) for finding in report.findings)
    assert details_left == in_total - len(printed_details)


def test_a_finding_that_is_only_past_the_cut_still_ends_the_run_with_1(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The stash and the tag are found after the first finding, so a limit of 1 leaves
    both out of the text, and the status is still the one they give."""
    workspace = an_ordinary_workspace_that_holds_everything(tmp_path)
    kinds = {finding.kind for finding in scan(workspace).findings}
    assert {guard().STASHED, guard().UNPUSHED_TAG} <= kinds
    monkeypatch.setenv(REPORT_LIMIT_VARIABLE, "1")

    code = guard().main([str(workspace)])

    shown = capsys.readouterr().out
    assert code == 1
    assert "stash entr" not in shown
    assert "tag(s)" not in shown
    findings_left, _ = left_out(shown.splitlines())
    assert findings_left >= 2, "the note counts the stash and the tag it did not print"


def test_the_default_limit_cuts_a_folder_of_untracked_files_and_says_how_many(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    default = getattr(guard(), "DEFAULT_REPORT_LIMIT", None)
    assert isinstance(default, int), "the default is a named whole number of lines"
    assert default > 0
    world = seeded(tmp_path)
    extra = default // 2 + 1
    total = default + extra
    folder = world.clone / "node_modules"
    folder.mkdir()
    for number in range(total):
        (folder / f"file-{number}.js").write_text("module\n", encoding="utf-8")

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr().out.splitlines()
    assert code == 1
    assert shown[0].endswith(f"{total} uncommitted change(s)"), (
        "the summary holds the true number, whatever is printed under it"
    )
    assert len([line for line in shown if line.startswith(" ")]) == default
    assert left_out(shown) == (0, extra)


def test_a_limit_larger_than_any_report_prints_the_report_whole(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report = a_report_of(4, 4)
    monkeypatch.setenv(REPORT_LIMIT_VARIABLE, "9" * 40)

    printed = printed_for(monkeypatch, capsys, report, None)

    assert printed.code == 1
    assert printed.lines == written_in_full(report)


@pytest.mark.parametrize("raw", _NOT_A_POSITIVE_WHOLE_NUMBER)
def test_a_report_limit_that_is_not_a_positive_whole_number_is_refused_before_git_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    raw: str,
) -> None:
    world = seeded(tmp_path)
    monkeypatch.setenv(REPORT_LIMIT_VARIABLE, raw)
    recorded = _RecordedRun(guard().run_in_own_group)
    monkeypatch.setattr(guard(), "run_in_own_group", recorded)

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2, (shown.out, shown.err)
    assert REPORT_LIMIT_VARIABLE in shown.err
    assert GIT_TIMEOUT_VARIABLE not in shown.err, "it names the setting that is wrong"
    assert shown.out == ""
    assert recorded.calls == [], "no git was run under a setting that was refused"


# ---------------------------------------------------------------------------
# the module runs in the container from a planted file, beside the kit
# ---------------------------------------------------------------------------


def test_the_payload_carries_this_checkouts_kit_and_guard_beside_each_other() -> None:
    """The container receives one program, built from this checkout: every Python file
    of the kit and the guard module itself ride in it as text, each named by its own
    path from the repository root, and the program runs the guard from the file it
    plants, which is where the guard's bootstrap looks for the kit."""
    import ast as ast_module

    from devcontainer_config import workspace_guard as the_guard

    text = source_of_module()
    planted = {
        node.targets[0].id: ast_module.literal_eval(node.value)
        for node in ast_module.parse(text).body
        if isinstance(node, ast_module.Assign)
        and isinstance(node.targets[0], ast_module.Name)
        and node.targets[0].id in {"_KIT", "_GUARD", "_GUARD_SOURCE"}
    }
    guard_path = Path(the_guard.__file__)
    assert guard_path is not None
    root = find_root(Path(__file__).resolve().parent)
    guard_name = str(guard_path.resolve().relative_to(root))
    assert planted["_GUARD"] == guard_name
    assert planted["_GUARD_SOURCE"] == guard_path.read_text(encoding="utf-8")
    kit = find_kit_root()
    assert planted["_KIT"] == {
        str(path.relative_to(root)): path.read_text(encoding="utf-8")
        for path in sorted(kit.rglob("*.py"))
    }
    assert planted["_KIT"], "the program carries the kit, or this check reads nothing"
    assert 'run_name="__main__"' in text, "the guard runs from its planted file"


def test_the_payload_runs_from_stdin_the_way_the_container_runs_it(
    tmp_path: Path,
) -> None:
    world = seeded(tmp_path)
    clean = _run_source(world.workspace)
    (world.clone / "notes.txt").write_text("new\n", encoding="utf-8")
    dirty = _run_source(world.workspace)

    assert clean.returncode == 0, clean.stderr
    assert str(world.clone) in clean.stdout
    assert dirty.returncode == 1, dirty.stderr
    assert f"{world.clone}: " in dirty.stdout
    assert "notes.txt" in dirty.stdout


_RUN_STDIN_WITH_A_RECURSION_LIMIT = (
    "import sys; sys.setrecursionlimit(int(sys.argv.pop(1))); "
    "source = compile(sys.stdin.read(), 'workspace_guard', 'exec'); "
    "exec(source, {'__name__': '__main__'})"
)


def _run_source(
    workspace: Path, *, recursion_limit: int | None = None
) -> subprocess.CompletedProcess[str]:
    """`python3 -I - <workspace>`, the program that plants the kit and the guard on
    stdin, and no path to this checkout; with a `recursion_limit`, the same program run
    by an interpreter that has that limit."""
    command = [sys.executable, "-I", "-", str(workspace)]
    if recursion_limit is not None:
        command = [
            sys.executable,
            "-I",
            "-c",
            _RUN_STDIN_WITH_A_RECURSION_LIMIT,
            str(recursion_limit),
            str(workspace),
        ]
    return subprocess.run(
        command,
        input=source_of_module(),
        capture_output=True,
        text=True,
        check=False,
        cwd=workspace,
        timeout=_timeout(),
    )


# ---------------------------------------------------------------------------
# the command that ships the kit and the guard
# ---------------------------------------------------------------------------

_COMMAND = [
    "workspace-guard",
    "--container",
    "abc123",
    "--user",
    "vscode",
    "--workspace",
    "/workspaces/general-dev",
]


def test_the_command_ships_the_kit_and_the_guard_in_the_container_on_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[tuple[list[str], str | None]] = []

    def fake(
        argv: list[str], stdin: str | None, *, env: object = None
    ) -> subprocess.CompletedProcess[str]:
        calls.append((list(argv), stdin))
        return completed("the report\n", 1, "a warning\n")

    monkeypatch.setattr(hostcreds, "subprocess_runner", fake)

    code = run_cli(monkeypatch, tmp_path, _COMMAND)

    shown = capsys.readouterr()
    assert code == 1
    assert shown.out == "the report\n"
    assert shown.err == "a warning\n"
    ((argv, stdin),) = calls
    assert argv == [
        "docker",
        "exec",
        "-i",
        "-u",
        "vscode",
        "abc123",
        "python3",
        "-I",
        "-",
        "/workspaces/general-dev",
    ]
    assert stdin == source_of_module(), (
        "the container runs this checkout's kit and guard, from stdin"
    )


@pytest.mark.parametrize("status", [0, 1, 3, 125])
def test_the_command_ends_with_the_status_the_container_ended_with(
    status: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake(
        argv: list[str], stdin: str | None, *, env: object = None
    ) -> subprocess.CompletedProcess[str]:
        return completed("", status, "")

    monkeypatch.setattr(hostcreds, "subprocess_runner", fake)

    assert run_cli(monkeypatch, tmp_path, _COMMAND) == status


def test_a_docker_exec_that_timed_out_is_a_workspace_that_could_not_be_inspected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The caller reads 1 as work that exists nowhere else, so a call that was ended
    before the guard answered ends with 2, as a git call that was ended does, and says
    what the runner says: the command and the seconds it was given."""
    timed_out = hostcreds.CommandTimedOutError(
        ["docker", "exec", "-i", "abc123", "python3", "-"], _deadline()
    )

    def fake(
        argv: list[str], stdin: str | None, *, env: object = None
    ) -> subprocess.CompletedProcess[str]:
        raise timed_out

    monkeypatch.setattr(hostcreds, "subprocess_runner", fake)

    code = run_cli(monkeypatch, tmp_path, _COMMAND)

    shown = capsys.readouterr()
    assert code == 2, (shown.out, shown.err)
    assert shown.out == "", "a workspace that was not looked at is reported as nothing"
    assert shown.err.strip() == str(timed_out).strip()
    assert "docker exec" in shown.err, "the command that gave no answer"
    assert f"{_deadline()} seconds" in shown.err, "how long it was given"
    assert hostcreds.COMMAND_TIMEOUT_ENV_VAR in shown.err, "how to give it longer"


def test_a_docker_exec_that_failed_for_any_other_reason_still_ends_with_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only a call that gave no answer in time is turned into a workspace that could not
    be inspected: any other error of the runner is the command's own to report."""
    failed = hostcreds.ResolutionError("ERROR: docker could not be started")

    def fake(
        argv: list[str], stdin: str | None, *, env: object = None
    ) -> subprocess.CompletedProcess[str]:
        raise failed

    monkeypatch.setattr(hostcreds, "subprocess_runner", fake)

    code = run_cli(monkeypatch, tmp_path, _COMMAND)

    shown = capsys.readouterr()
    assert code == 1, (shown.out, shown.err)
    assert shown.err.strip() == str(failed)


def _docker_exec_the_command_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    """The `docker exec` that `workspace-guard` runs, with the environment as it is."""
    calls: list[list[str]] = []

    def fake(
        argv: list[str], stdin: str | None, *, env: object = None
    ) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return completed("", 0, "")

    monkeypatch.setattr(hostcreds, "subprocess_runner", fake)
    run_cli(monkeypatch, tmp_path, _COMMAND)
    (argv,) = calls
    return argv


def _environment_given_to_the_container(argv: list[str]) -> list[str]:
    """Each `-e` of a `docker exec` before the container: the `NAME=value` it sets."""
    container = _COMMAND[_COMMAND.index("--container") + 1]
    before_the_container = argv[: argv.index(container)]
    return [
        before_the_container[at + 1]
        for at, word in enumerate(before_the_container)
        if word == "-e"
    ]


def test_the_command_hands_the_container_the_deadline_the_environment_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`docker exec` carries nothing of this machine's environment into the container
    unless it is given each variable with `-e`."""
    seconds = str(_deadline())
    monkeypatch.setenv(GIT_TIMEOUT_VARIABLE, seconds)

    argv = _docker_exec_the_command_runs(tmp_path, monkeypatch)

    assert _environment_given_to_the_container(argv) == [
        f"{GIT_TIMEOUT_VARIABLE}={seconds}"
    ]
    assert argv[-4:] == ["python3", "-I", "-", "/workspaces/general-dev"], (
        "the guard is started in isolated mode, the way the pins run it"
    )


def test_the_command_hands_the_container_a_setting_that_is_empty_for_it_to_refuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A variable that is set to nothing is a setting the guard refuses by name. Left
    out, it would be read as unset and the default would be used in silence."""
    monkeypatch.setenv(GIT_TIMEOUT_VARIABLE, "")

    argv = _docker_exec_the_command_runs(tmp_path, monkeypatch)

    assert _environment_given_to_the_container(argv) == [f"{GIT_TIMEOUT_VARIABLE}="]


def test_the_command_hands_the_container_nothing_when_no_setting_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = _docker_exec_the_command_runs(tmp_path, monkeypatch)

    assert _environment_given_to_the_container(argv) == []
    assert "-e" not in argv


def test_the_command_hands_the_container_the_report_limit_the_environment_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(REPORT_LIMIT_VARIABLE, _A_LIMIT)

    argv = _docker_exec_the_command_runs(tmp_path, monkeypatch)

    assert _environment_given_to_the_container(argv) == [
        f"{REPORT_LIMIT_VARIABLE}={_A_LIMIT}"
    ]


def test_the_command_hands_the_container_both_settings_when_both_are_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seconds = str(_deadline())
    monkeypatch.setenv(GIT_TIMEOUT_VARIABLE, seconds)
    monkeypatch.setenv(REPORT_LIMIT_VARIABLE, _A_LIMIT)

    argv = _docker_exec_the_command_runs(tmp_path, monkeypatch)

    assert sorted(_environment_given_to_the_container(argv)) == sorted(
        [f"{GIT_TIMEOUT_VARIABLE}={seconds}", f"{REPORT_LIMIT_VARIABLE}={_A_LIMIT}"]
    )


def test_the_command_hands_the_container_a_report_limit_that_is_empty_to_refuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(REPORT_LIMIT_VARIABLE, "")

    argv = _docker_exec_the_command_runs(tmp_path, monkeypatch)

    assert _environment_given_to_the_container(argv) == [f"{REPORT_LIMIT_VARIABLE}="]


def test_the_bootstrap_refuses_a_file_with_no_kit_beside_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The walk that finds the kit ends at the file system root: when no
    directory above the script holds `packages/gd-kit/src`, the run says so
    and exits, rather than importing from an accident of the environment."""
    g = guard()
    monkeypatch.setattr(g.os.path, "isdir", lambda _path: False)

    with pytest.raises(SystemExit, match="no gd_kit beside"):
        g._find_the_kit()


def test_a_git_that_starts_but_cannot_run_is_an_error_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A `git` the system starts but cannot execute (a file with the exec bit
    and no executable format) is the `OSError` of a git call, distinct from a
    missing one and from one that answers: the scan ends naming the refusal,
    and nothing is reported as checked."""
    world = seeded(tmp_path)
    pretender = tmp_path / "bin"
    pretender.mkdir()
    junk = pretender / "git"
    junk.write_bytes(b"\x00\x01not-an-executable-format\x02")
    junk.chmod(0o755)
    monkeypatch.setenv("PATH", f"{pretender}:{os.environ['PATH']}")

    code = guard().main([str(world.workspace)])

    shown = capsys.readouterr()
    assert code == 2
    assert "git could not be run" in shown.err
    assert "Exec format error" in shown.err
    assert shown.out == ""
