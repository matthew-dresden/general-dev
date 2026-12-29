"""`gd_kit.gitcmd`: the one wrapper every git subprocess in the kit is spawned through.

`run_git` turns a missing binary and a non-zero exit into an exception of the caller's
own type, so the secret scanner reports `SecretScanError` and the hooks installer
reports `GitHooksError` from the same code. The type is required, never defaulted, so a
failure can never surface as an error the caller did not choose. A missing binary is a
`PATH` with no git on it and a stand-in git is a real executable on a `PATH` of the
test's own; a non-zero exit is driven by replacing `subprocess.run`; the success paths
run real git in a temporary repository.
"""

from __future__ import annotations

import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from executable_support import (
    RELATIVE_ENTRIES,
    Answer,
    StandInTool,
    carried_by_working_directory,
    empty_path,
    only_on_path,
    started_commands,
)
from gd_kit.executables import ExecutableNotFoundError, resolve_executable
from gd_kit.gitcmd import empty_tree_object_id, repository_root, run_git
from gitfixtures import generated_root, init_repo

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "GITCMD_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0


class _CallerError(Exception):
    """A caller-defined error type, so a test fails if the wrapper raises any other."""


def test_run_git_raises_the_caller_supplied_error_type_for_a_non_zero_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    git = StandInTool(tmp_path, "git", Answer(stderr="synthetic stderr", exit_code=1))
    only_on_path(monkeypatch, git.directory)

    def _failure_message(stderr: str) -> str:
        return f"ERROR: synthetic failure message for stderr={stderr!r}"

    with pytest.raises(_CallerError) as exc_info:
        run_git(
            ["status"],
            root=tmp_path,
            not_installed_message=lambda: "ERROR: synthetic not-installed message",
            failure_message=_failure_message,
            error_type=_CallerError,
        )

    assert str(exc_info.value) == _failure_message("synthetic stderr")


def test_run_git_with_no_git_on_path_raises_the_callers_error_and_starts_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty_path(monkeypatch, tmp_path)
    started = started_commands(monkeypatch)
    not_installed_message = f"ERROR: synthetic not-installed message {uuid.uuid4().hex}"

    with pytest.raises(_CallerError) as exc_info:
        run_git(
            ["status"],
            root=tmp_path,
            not_installed_message=lambda: not_installed_message,
            failure_message=lambda stderr: f"ERROR: {stderr}",
            error_type=_CallerError,
        )

    assert str(exc_info.value) == not_installed_message
    assert isinstance(exc_info.value.__cause__, ExecutableNotFoundError)
    assert "git" in str(exc_info.value.__cause__)
    assert started == []


def test_run_git_starts_the_git_it_found_on_path_by_its_absolute_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = generated_root(tmp_path)
    git = StandInTool(tmp_path, "git", Answer(stdout="from the stand-in\n"))
    only_on_path(monkeypatch, git.directory)
    started = started_commands(monkeypatch)

    stdout = run_git(
        ["status"],
        root=root,
        config={"core.quotepath": "false"},
        not_installed_message=lambda: "ERROR: git is not installed",
        failure_message=lambda stderr: f"ERROR: {stderr}",
        error_type=_CallerError,
    )

    arguments = ["-c", "core.quotepath=false", "-C", str(root), "status"]
    assert stdout == b"from the stand-in\n"
    assert started == [[str(git.path), *arguments]]
    assert git.calls == [arguments]


@pytest.mark.parametrize("entry", RELATIVE_ENTRIES.values(), ids=list(RELATIVE_ENTRIES))
def test_run_git_does_not_run_a_git_the_working_directory_carries(
    entry: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A checkout can carry a `git` of its own, which the empty entry, `.` and a
    relative directory of `PATH` would find from the working directory."""
    carried, working = carried_by_working_directory(
        tmp_path, "git", Answer(stdout="from the working directory\n"), entry
    )
    trusted = StandInTool(tmp_path, "git", Answer(stdout="from an absolute entry\n"))
    monkeypatch.chdir(working)
    monkeypatch.setenv("PATH", f"{entry}:{trusted.directory}")

    stdout = run_git(
        ["status"],
        root=tmp_path,
        not_installed_message=lambda: "ERROR: git is not installed",
        failure_message=lambda stderr: f"ERROR: {stderr}",
        error_type=_CallerError,
    )

    assert stdout == b"from an absolute entry\n"
    assert carried.calls == []
    assert len(trusted.calls) == 1


@pytest.mark.parametrize("entry", RELATIVE_ENTRIES.values(), ids=list(RELATIVE_ENTRIES))
def test_run_git_finds_no_git_when_only_relative_entries_hold_one(
    entry: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    carried, working = carried_by_working_directory(tmp_path, "git", Answer(), entry)
    monkeypatch.chdir(working)
    monkeypatch.setenv("PATH", f"{entry}:{entry}")
    started = started_commands(monkeypatch)

    with pytest.raises(_CallerError, match="not installed"):
        run_git(
            ["status"],
            root=tmp_path,
            not_installed_message=lambda: "ERROR: git is not installed",
            failure_message=lambda stderr: f"ERROR: {stderr}",
            error_type=_CallerError,
        )

    assert carried.calls == []
    assert started == []


def test_run_git_requires_an_explicit_error_type(tmp_path: Path) -> None:
    # Built as a mapping so the call can leave out the argument under test.
    arguments: dict[str, Any] = {
        "root": tmp_path,
        "not_installed_message": lambda: "ERROR: git is not installed",
        "failure_message": lambda stderr: f"ERROR: {stderr}",
    }
    with pytest.raises(TypeError, match="error_type"):
        run_git(["status"], **arguments)


def test_run_git_returns_the_stdout_bytes_of_a_successful_command(
    tmp_path: Path,
) -> None:
    root = generated_root(tmp_path)
    init_repo(root)
    stdout = run_git(
        ["rev-parse", "--is-inside-work-tree"],
        root=root,
        not_installed_message=lambda: "ERROR: git is not installed",
        failure_message=lambda stderr: f"ERROR: {stderr}",
        error_type=_CallerError,
    )
    assert stdout == b"true\n"


def test_run_git_passes_each_config_pair_as_a_dash_c_option(tmp_path: Path) -> None:
    root = generated_root(tmp_path)
    init_repo(root)
    value = f"value-{uuid.uuid4().hex}"
    stdout = run_git(
        ["config", "--get", "gd-kit.probe"],
        root=root,
        config={"gd-kit.probe": value},
        not_installed_message=lambda: "ERROR: git is not installed",
        failure_message=lambda stderr: f"ERROR: {stderr}",
        error_type=_CallerError,
    )
    assert stdout == f"{value}\n".encode()


def test_run_git_feeds_input_bytes_to_the_command(tmp_path: Path) -> None:
    root = generated_root(tmp_path)
    init_repo(root)
    stdout = run_git(
        ["hash-object", "--stdin"],
        root=root,
        input_bytes=b"",
        not_installed_message=lambda: "ERROR: git is not installed",
        failure_message=lambda stderr: f"ERROR: {stderr}",
        error_type=_CallerError,
    )
    independent = subprocess.run(
        [resolve_executable("git"), "-C", str(root), "hash-object", "--stdin"],
        input=b"",
        capture_output=True,
        check=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    ).stdout
    assert stdout == independent


def test_run_git_returns_none_for_the_one_exit_code_the_caller_tolerates(
    tmp_path: Path,
) -> None:
    root = generated_root(tmp_path)
    init_repo(root)
    unresolved = run_git(
        ["rev-parse", "--verify", "--quiet", f"refs/heads/{uuid.uuid4().hex}"],
        root=root,
        tolerated_exit_code=1,
        not_installed_message=lambda: "ERROR: git is not installed",
        failure_message=lambda stderr: f"ERROR: {stderr}",
        error_type=_CallerError,
    )
    assert unresolved is None


def test_run_git_still_raises_for_every_other_exit_code(tmp_path: Path) -> None:
    root = generated_root(tmp_path)
    init_repo(root)
    with pytest.raises(_CallerError, match="ERROR: not-a-command"):
        # git exits 1 for a command it does not know, so tolerating 2 leaves that exit a
        # failure.
        run_git(
            ["not-a-git-command"],
            root=root,
            tolerated_exit_code=2,
            not_installed_message=lambda: "ERROR: git is not installed",
            failure_message=lambda stderr: "ERROR: not-a-command",
            error_type=_CallerError,
        )


def test_empty_tree_object_id_forwards_the_caller_supplied_error_type(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty_path(monkeypatch, tmp_path)
    with pytest.raises(_CallerError, match="git is not installed"):
        empty_tree_object_id(tmp_path, error_type=_CallerError)


def test_empty_tree_object_id_requires_an_explicit_error_type(tmp_path: Path) -> None:
    # Built as a mapping so the call can leave out the argument under test.
    arguments: dict[str, Any] = {}
    with pytest.raises(TypeError, match="error_type"):
        empty_tree_object_id(tmp_path, **arguments)


def test_empty_tree_object_id_reports_a_failure_naming_the_checkout(
    tmp_path: Path,
) -> None:
    absent = tmp_path / uuid.uuid4().hex
    with pytest.raises(
        _CallerError, match="cannot derive the empty tree object id"
    ) as exc_info:
        empty_tree_object_id(absent, error_type=_CallerError)
    assert str(absent) in str(exc_info.value)


def test_empty_tree_object_id_matches_an_independently_invoked_git_hash_object(
    tmp_path: Path,
) -> None:
    root = generated_root(tmp_path)
    init_repo(root)

    independent = (
        subprocess.run(
            [
                resolve_executable("git"),
                "-C",
                str(root),
                "hash-object",
                "-t",
                "tree",
                "--stdin",
            ],
            input=b"",
            capture_output=True,
            check=True,
            timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        )
        .stdout.decode("utf-8")
        .strip()
    )
    assert empty_tree_object_id(root, error_type=_CallerError) == independent


def test_repository_root_of_a_subdirectory_is_the_top_of_its_work_tree(
    tmp_path: Path,
) -> None:
    root = generated_root(tmp_path)
    init_repo(root)
    nested = root / "src" / "nested"
    nested.mkdir(parents=True)

    assert repository_root(nested, error_type=_CallerError).samefile(root)
    assert repository_root(root, error_type=_CallerError).samefile(root)


def test_repository_root_of_a_directory_outside_any_repository_is_the_callers_error(
    tmp_path: Path,
) -> None:
    outside = generated_root(tmp_path)

    with pytest.raises(_CallerError, match="not inside a git work tree") as exc_info:
        repository_root(outside, error_type=_CallerError)

    assert str(outside) in str(exc_info.value)


def test_repository_root_forwards_the_caller_supplied_error_type_when_git_is_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty_path(monkeypatch, tmp_path)

    with pytest.raises(_CallerError, match="git is not installed"):
        repository_root(tmp_path, error_type=_CallerError)


def test_repository_root_requires_an_explicit_error_type(tmp_path: Path) -> None:
    called_without_the_keyword: Callable[..., object] = repository_root
    with pytest.raises(TypeError, match="error_type"):
        called_without_the_keyword(tmp_path)
