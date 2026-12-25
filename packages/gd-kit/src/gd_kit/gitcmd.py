"""The one subprocess wrapper every git call in the kit goes through.

`run_git` runs `git -C <root> <args>` and returns the raw stdout bytes. A missing binary
and a non-zero exit become an exception of the caller's own type, so the secret scanner
reports its own error and the hooks installer reports its own from the same code. The
type is required, never defaulted, so a failure can never surface as an error the caller
did not choose. The caller also supplies both messages, because only the caller knows
which git invocation failed and what the operator should do about it.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import overload

from gd_kit.executables import ExecutableNotFoundError, resolve_executable

# What ends the options of a git command. A call that passes a revision a person or a
# ref supplied puts this before it, so a value that starts with a dash is read as a
# revision, never as an option.
END_OF_OPTIONS = "--end-of-options"

# What `git log` is told so that the settings of the person who runs it do not change
# what it prints: the verdict on a signed commit (`log.showSignature`), the names that
# point at a commit (`log.decorate`) and color (`color.ui`). The command line outranks
# the configuration, so a call that reads what `git log` prints puts these before its
# revisions. A command that only names a commit is plumbing (`rev-list`), which reads
# none of them.
PLAIN_LOG_OPTIONS = ("--no-show-signature", "--no-decorate", "--no-color")


@overload
def run_git(
    args: Sequence[str],
    *,
    root: Path,
    not_installed_message: Callable[[], str],
    failure_message: Callable[[str], str],
    error_type: type[Exception],
    input_bytes: bytes | None = None,
    config: Mapping[str, str] = MappingProxyType({}),
    tolerated_exit_code: None = None,
) -> bytes: ...


@overload
def run_git(
    args: Sequence[str],
    *,
    root: Path,
    not_installed_message: Callable[[], str],
    failure_message: Callable[[str], str],
    error_type: type[Exception],
    input_bytes: bytes | None = None,
    config: Mapping[str, str] = MappingProxyType({}),
    tolerated_exit_code: int,
) -> bytes | None: ...


def run_git(
    args: Sequence[str],
    *,
    root: Path,
    not_installed_message: Callable[[], str],
    failure_message: Callable[[str], str],
    error_type: type[Exception],
    input_bytes: bytes | None = None,
    config: Mapping[str, str] = MappingProxyType({}),
    tolerated_exit_code: int | None = None,
) -> bytes | None:
    """Run `git <args>` under `root`; the raw stdout bytes on success.

    `input_bytes` is fed to git's stdin. `config` becomes one `-c key=value` pair per
    entry, ahead of `-C`, so a caller can run a command with `core.quotepath=false`.
    `tolerated_exit_code` names the single exit code that is an expected outcome rather
    than a failure. It belongs to the subcommand the caller runs, which reserves that
    code for a result that is not an error: the exit code `cat-file` reserves for an
    object that is missing, or the one `merge-base` reserves for two commits with no
    common ancestor. The call then returns None. Every other failure still raises,
    whether or not a code is tolerated.

    `git` is looked up on PATH at every call and started by the absolute path found, so
    the program that runs is the one that was found.

    Raises:
        error_type: built from `not_installed_message` if the `git` binary is not on
            PATH, or from `failure_message` (given git's decoded stderr) if git exits
            non-zero and its exit code is not `tolerated_exit_code`.
    """
    try:
        git = resolve_executable("git")
    except ExecutableNotFoundError as exc:
        raise error_type(not_installed_message()) from exc
    config_args = [
        flag for key, value in config.items() for flag in ("-c", f"{key}={value}")
    ]
    try:
        completed = subprocess.run(
            [git, *config_args, "-C", str(root), *args],
            input=input_bytes,
            capture_output=True,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        if tolerated_exit_code is not None and exc.returncode == tolerated_exit_code:
            return None
        stderr = (
            exc.stderr.decode("utf-8", errors="replace").strip() if exc.stderr else ""
        )
        raise error_type(failure_message(stderr)) from exc
    return completed.stdout


def empty_tree_object_id(root: Path, *, error_type: type[Exception]) -> str:
    """Git's empty-tree object id for `root`'s hash algorithm, computed rather than
    assumed.

    The empty tree is what a root commit, or a push with nothing known to be on a
    remote, diffs against to mean "nothing". Its id is a constant of the object format a
    repository uses (SHA-1 or SHA-256), not a value this code chooses, so it is derived
    with `git hash-object` on every call rather than hard-coded as a hex string that
    would be silently wrong for the other format.

    Raises:
        error_type: if the `git` binary is not on PATH, or if git cannot compute the
            object id under `root`.
    """
    stdout = run_git(
        ["hash-object", "-t", "tree", "--stdin"],
        root=root,
        input_bytes=b"",
        error_type=error_type,
        not_installed_message=lambda: (
            "ERROR: git is not installed\n"
            f"empty_tree_object_id needs the git binary to derive the empty "
            f"tree id under {root} and none was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        ),
        failure_message=lambda stderr: (
            f"ERROR: cannot derive the empty tree object id under {root}\n"
            f"'git hash-object -t tree --stdin' reported: {stderr}\n"
            "Run this from inside a git checkout, or pass the checkout root "
            "explicitly instead of relying on discovery."
        ),
    )
    return stdout.decode("utf-8").strip()


def repository_root(start: Path, *, error_type: type[Exception]) -> Path:
    """The top of the git work tree that contains `start`.

    A command run from a subdirectory, or given a directory that is not a repository at
    all, must not write into or scan whatever `start` happens to be, so each module
    command resolves its root through this one call: `git rev-parse --show-toplevel`.

    Raises:
        error_type: if the `git` binary is not on PATH, or if `start` is not inside a
            git work tree.
    """
    stdout = run_git(
        ["rev-parse", "--show-toplevel"],
        root=start,
        error_type=error_type,
        not_installed_message=lambda: (
            "ERROR: git is not installed\n"
            "repository_root needs the git binary to find the repository containing "
            f"{start} and none was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        ),
        failure_message=lambda stderr: (
            f"ERROR: {start} is not inside a git work tree\n"
            f"'git rev-parse --show-toplevel' reported: {stderr}\n"
            "Run this from inside a git checkout, or name one with --root."
        ),
    )
    return Path(os.fsdecode(stdout).removesuffix("\n"))
