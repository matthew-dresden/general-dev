"""`gd_kit.gitcmd`: the one wrapper every git subprocess in the kit is spawned through.

`run_git` turns a missing binary and a non-zero exit into an exception of the caller's
own type, so the secret scanner reports `SecretScanError` and the hooks installer
reports `GitHooksError` from the same code. The type is required, never defaulted, so a
failure can never surface as an error the caller did not choose. Failures are driven by
replacing `subprocess.run`; the success paths run real git in a temporary repository.
"""

from __future__ import annotations

import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from gd_kit.gitcmd import empty_tree_object_id, repository_root, run_git
from gitfixtures import generated_root, init_repo


class _CallerError(Exception):
    """A caller-defined error type, so a test fails if the wrapper raises any other."""


def _raise_from_run(monkeypatch: pytest.MonkeyPatch, raised: BaseException) -> None:
    def _raise(*_args: object, **_kwargs: object) -> None:
        raise raised

    monkeypatch.setattr(subprocess, "run", _raise)


@pytest.mark.parametrize(
    "raised",
    [
        pytest.param(FileNotFoundError(), id="git-not-installed"),
        pytest.param(
            subprocess.CalledProcessError(
                1, ["git"], output=b"", stderr=b"synthetic stderr"
            ),
            id="git-nonzero-exit",
        ),
    ],
)
def test_run_git_raises_the_caller_supplied_error_type(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, raised: BaseException
) -> None:
    _raise_from_run(monkeypatch, raised)
    not_installed_message = f"ERROR: synthetic not-installed message {uuid.uuid4().hex}"

    def _failure_message(stderr: str) -> str:
        return f"ERROR: synthetic failure message for stderr={stderr!r}"

    with pytest.raises(_CallerError) as exc_info:
        run_git(
            ["status"],
            root=tmp_path,
            not_installed_message=lambda: not_installed_message,
            failure_message=_failure_message,
            error_type=_CallerError,
        )

    expected = (
        not_installed_message
        if isinstance(raised, FileNotFoundError)
        else _failure_message("synthetic stderr")
    )
    assert str(exc_info.value) == expected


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
        ["git", "-C", str(root), "hash-object", "--stdin"],
        input=b"",
        capture_output=True,
        check=True,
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
    _raise_from_run(monkeypatch, FileNotFoundError())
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
            ["git", "-C", str(root), "hash-object", "-t", "tree", "--stdin"],
            input=b"",
            capture_output=True,
            check=True,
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
    _raise_from_run(monkeypatch, FileNotFoundError())

    with pytest.raises(_CallerError, match="git is not installed"):
        repository_root(tmp_path, error_type=_CallerError)


def test_repository_root_requires_an_explicit_error_type(tmp_path: Path) -> None:
    called_without_the_keyword: Callable[..., object] = repository_root
    with pytest.raises(TypeError, match="error_type"):
        called_without_the_keyword(tmp_path)
