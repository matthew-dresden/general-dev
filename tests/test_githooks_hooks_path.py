"""`python3 -m gd_kit.githooks` says which hooks directory git runs when it is not
`.git/hooks`.

`install` writes the hooks under `.git/hooks`. When `core.hooksPath` is set, in the
repository, in the user's or the system configuration, or through `GIT_CONFIG_COUNT`,
`GIT_CONFIG_KEY_<n>` and `GIT_CONFIG_VALUE_<n>` in the environment of the process, git
runs the hooks of that directory instead, so the hooks the install wrote run only if
those hooks run them. Whether a directory does is not something the files can say: the
commit guard of a Claude Code session points `core.hooksPath` at launchers that run the
repository's own hooks from their own code. So the command reports the fact, names the
directory, and decides nothing: it exits as it always did, it writes where it always
wrote, and it prints nothing new when git runs `.git/hooks`.

Every case runs against a real, disposable repository, and git runs with no global or
system configuration of the machine. A case that needs `GIT_CONFIG_*` or a user
configuration file gives them to its own child process, so the pytest session is never
changed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gd_kit.executables import resolve_executable
from gitfixtures import (
    commit_text,
    generated_repository,
    generated_root,
    hermetic_git_env,
)
from refusal_support import refused_link
from test_githooks import import_githooks

_TIMEOUT_ENV_VAR = "GITHOOKS_HOOKS_PATH_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

_INSTALL_TARGET = "hooks-install"
_HOOKS = ("pre-commit", "pre-push")

# What a note must not say: that the hooks are broken, or that they work. The command
# cannot know either, so it states what git runs and what follows from it.
_VERDICT_WORDS = ("broken", "never run", "not run", "works", "working", "chain")


def _timeout() -> float:
    return read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), *args],
        check=True,
        capture_output=True,
        timeout=_timeout(),
    )


def _directory(tmp_path: Path) -> Path:
    """A fresh, existing directory, resolved, for a hooks path to name."""
    return generated_root(tmp_path).resolve()


def _remove_the_hooks_directory(root: Path) -> Path:
    """`root`'s `.git/hooks`, no longer there (git's template may have made it)."""
    hooks = root / ".git" / "hooks"
    if hooks.exists():
        shutil.rmtree(hooks)
    return hooks


def _what_git_says(root: Path, *args: str) -> str:
    """What git prints on standard error for `git -C <root> <args>`, which must fail,
    decoded and stripped the way the command reads it.

    The text is git's own, in the language of the machine, so a test compares the
    command's message with this and never with a phrase of its own.
    """
    done = subprocess.run(
        [resolve_executable("git"), "-C", str(root), *args],
        capture_output=True,
        check=False,
        timeout=_timeout(),
    )
    said = done.stderr.decode("utf-8", errors="replace").strip()
    assert done.returncode != 0
    assert said
    return said


def _install_argv(root: Path) -> list[str]:
    return ["install", "--root", str(root), "--install-target", _INSTALL_TARGET]


def _check_argv(root: Path) -> list[str]:
    return ["check", "--root", str(root), "--install-target", _INSTALL_TARGET]


def _installed_lines() -> list[str]:
    return [f"installed .git/hooks/{name}" for name in _HOOKS]


def _match_lines() -> list[str]:
    return [f"{name}: match" for name in _HOOKS]


def _note_after(lines: list[str], usual: list[str]) -> str:
    """The text that follows the lines a command always prints, with those checked."""
    assert lines[: len(usual)] == usual
    return "\n".join(lines[len(usual) :])


def _run_as_a_command(
    argv: list[str], environment: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    """The command in its own interpreter, git configured by `environment` alone."""
    source = find_root(Path(__file__).resolve().parent) / "packages" / "gd-kit" / "src"
    return subprocess.run(
        [sys.executable, "-m", "gd_kit.githooks", *argv],
        env={**hermetic_git_env(os.environ), "PYTHONPATH": str(source), **environment},
        capture_output=True,
        text=True,
        check=False,
        timeout=_timeout(),
    )


def _hooks_path_through_the_environment(directory: Path) -> dict[str, str]:
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.hooksPath",
        "GIT_CONFIG_VALUE_0": str(directory),
    }


def _write_launchers(directory: Path, body: str) -> None:
    for name in _HOOKS:
        launcher = directory / name
        launcher.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        launcher.chmod(0o755)


# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------


def test_install_names_the_directory_git_runs_when_the_repository_sets_core_hooks_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    other = _directory(tmp_path)
    _git(root, "config", "core.hooksPath", str(other))

    code = githooks.main(_install_argv(root))

    captured = capsys.readouterr()
    note = _note_after(captured.out.splitlines(), _installed_lines())
    assert code == 0
    assert captured.err == ""
    assert str(other) in note
    assert f"run only if the hooks of {other} run them" in note
    assert (
        "point core.hooksPath at .git/hooks, unset it, or make the hooks of "
        f"{other} run the installed ones"
    ) in note
    assert f"set in {root / '.git' / 'config'}" in note
    for name in _HOOKS:
        written = (root / ".git" / "hooks" / name).read_text(encoding="utf-8")
        assert written == githooks.hook_body(name, install_target=_INSTALL_TARGET)
        assert not (other / name).exists()


def test_the_note_gives_no_verdict_on_whether_the_installed_hooks_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    _git(root, "config", "core.hooksPath", str(_directory(tmp_path)))

    githooks.main(_install_argv(root))

    note = _note_after(capsys.readouterr().out.splitlines(), _installed_lines())
    assert note
    for word in _VERDICT_WORDS:
        assert word not in note.lower(), word


def test_a_relative_hooks_path_is_named_as_the_absolute_directory_git_resolves(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    _git(root, "config", "core.hooksPath", "launchers")

    code = githooks.main(_install_argv(root))

    note = _note_after(capsys.readouterr().out.splitlines(), _installed_lines())
    assert code == 0
    assert f"run only if the hooks of {root / 'launchers'} run them" in note


def test_a_relative_hooks_path_is_resolved_against_the_repository_not_the_start(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    start = root / "docs" / "guides"
    start.mkdir(parents=True)
    _git(root, "config", "core.hooksPath", "launchers")

    code = githooks.main(_install_argv(start))

    note = _note_after(capsys.readouterr().out.splitlines(), _installed_lines())
    assert code == 0
    assert str(root / "launchers") in note
    assert str(start / "launchers") not in note


def test_a_hooks_path_from_the_environment_is_reported_as_set_through_it(
    tmp_path: Path,
) -> None:
    root = generated_repository(tmp_path)
    launchers = _directory(tmp_path)
    _write_launchers(launchers, f'exec "{root}/.git/hooks/$(basename "$0")" "$@"')

    done = _run_as_a_command(
        _install_argv(root), _hooks_path_through_the_environment(launchers)
    )

    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
    note = _note_after(done.stdout.splitlines(), _installed_lines())
    assert str(launchers) in note
    assert "set through the environment of this process" in note
    assert f"run only if the hooks of {launchers} run them" in note
    for name in _HOOKS:
        assert (root / ".git" / "hooks" / name).is_file()


def test_the_note_is_the_same_for_launchers_that_run_the_hooks_and_ones_that_do_not(
    tmp_path: Path,
) -> None:
    """The command never reads the hooks of the other directory to guess at a chain."""
    root = generated_repository(tmp_path)
    notes = []
    for body in (f'exec "{root}/.git/hooks/$(basename "$0")" "$@"', "exit 0"):
        launchers = _directory(tmp_path)
        _write_launchers(launchers, body)
        done = _run_as_a_command(
            _install_argv(root), _hooks_path_through_the_environment(launchers)
        )
        assert done.returncode == 0, done.stderr
        note = _note_after(done.stdout.splitlines(), _installed_lines())
        notes.append(note.replace(str(launchers), "<directory>"))

    assert notes[0] == notes[1]
    assert "<directory>" in notes[0]


def test_a_hooks_path_in_the_users_configuration_is_named_with_its_file(
    tmp_path: Path,
) -> None:
    root = generated_repository(tmp_path)
    other = _directory(tmp_path)
    user_configuration = _directory(tmp_path) / "gitconfig"
    user_configuration.write_text(f"[core]\n\thooksPath = {other}\n", encoding="utf-8")

    done = _run_as_a_command(
        _install_argv(root), {"GIT_CONFIG_GLOBAL": str(user_configuration)}
    )

    assert done.returncode == 0, done.stderr
    note = _note_after(done.stdout.splitlines(), _installed_lines())
    assert str(other) in note
    assert f"set in {user_configuration}" in note


def _spelling_of_dot_git_hooks(root: Path, how: str) -> str:
    hooks = root / ".git" / "hooks"
    if how == "absolute":
        return str(hooks)
    if how == "relative":
        return ".git/hooks"
    link = root / f"link-{uuid.uuid4().hex}"
    link.symlink_to(hooks)
    return str(link)


@pytest.mark.parametrize("how", ["absolute", "relative", "symlink"])
def test_a_hooks_path_that_resolves_to_dot_git_hooks_prints_nothing_new(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], how: str
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    _git(root, "config", "core.hooksPath", _spelling_of_dot_git_hooks(root, how))

    assert githooks.main(_install_argv(root)) == 0
    installed = capsys.readouterr()
    assert githooks.main(_check_argv(root)) == 0
    checked = capsys.readouterr()

    assert installed.out.splitlines() == _installed_lines()
    assert checked.out.splitlines() == _match_lines()
    assert installed.err == checked.err == ""


def test_a_hooks_directory_that_is_a_link_to_the_directory_git_runs_prints_nothing_new(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`.git/hooks` is a link to a shared folder and `core.hooksPath` names the folder:
    git resolves the setting to the folder while `.git/hooks` is spelled as the link, so
    only the two resolved are the same directory, and the hooks install wrote are the
    ones git runs."""
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    shared = _directory(tmp_path)
    _remove_the_hooks_directory(root).symlink_to(shared)
    _git(root, "config", "core.hooksPath", str(shared))

    assert githooks.main(_install_argv(root)) == 0
    installed = capsys.readouterr()
    assert githooks.main(_check_argv(root)) == 0
    checked = capsys.readouterr()

    assert installed.out.splitlines() == _installed_lines()
    assert checked.out.splitlines() == _match_lines()
    assert installed.err == checked.err == ""
    for name in _HOOKS:
        assert (shared / name).read_text(encoding="utf-8") == githooks.hook_body(
            name, install_target=_INSTALL_TARGET
        )


def test_an_origin_git_reports_is_put_in_words_and_a_relative_file_gets_its_base(
    tmp_path: Path,
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    absolute_file = _directory(tmp_path) / "gitconfig"

    assert githooks._describe_origin("command line:", root) == (
        "set through the environment of this process"
    )
    assert githooks._describe_origin(f"file:{absolute_file}", root) == (
        f"set in {absolute_file}"
    )
    assert githooks._describe_origin("file:.git/config", root) == (
        f"set in {root / '.git' / 'config'}"
    )
    assert githooks._describe_origin("blob:0123abc", root) == "set in blob:0123abc"


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------


def test_check_prints_the_same_note_after_its_match_lines_and_exits_as_it_did(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    _git(root, "config", "core.hooksPath", str(_directory(tmp_path)))
    githooks.main(_install_argv(root))
    from_install = _note_after(capsys.readouterr().out.splitlines(), _installed_lines())

    code = githooks.main(_check_argv(root))

    captured = capsys.readouterr()
    from_check = _note_after(captured.out.splitlines(), _match_lines())
    assert code == 0
    assert from_check == from_install
    assert from_check
    assert captured.err == ""


def test_check_keeps_its_drift_lines_and_exit_one_beside_the_note(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    other = _directory(tmp_path)
    _git(root, "config", "core.hooksPath", str(other))

    code = githooks.main(_check_argv(root))

    lines = capsys.readouterr().out.splitlines()
    note = _note_after(lines, [f"{name}: drift" for name in _HOOKS])
    assert code == 1
    assert f"run only if the hooks of {other} run them" in note


def _linked_worktree(tmp_path: Path) -> tuple[Path, Path]:
    """A repository with a commit and a worktree linked to it: both, resolved.

    In the linked worktree `.git` is a file, so `<linked>/.git/hooks` is no directory
    and nothing can be written there.
    """
    main_checkout = generated_repository(tmp_path)
    commit_text(main_checkout, "README.md", "base\n", "base commit")
    linked = _directory(tmp_path) / "linked"
    _git(main_checkout, "worktree", "add", "-q", "-b", "side", str(linked))
    return main_checkout, linked


def test_a_directory_git_runs_with_no_hooks_path_set_is_named_without_a_setting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A linked worktree runs the hooks of the repository it was added from, with
    `core.hooksPath` unset, so there is a directory to name and no origin to give. The
    note makes no claim about a hooks directory of the worktree, which does not exist,
    and offers no way to change a setting that is not set."""
    githooks = import_githooks()
    main_checkout, linked = _linked_worktree(tmp_path)
    git_runs = main_checkout / ".git" / "hooks"

    code = githooks.main(_check_argv(linked))

    captured = capsys.readouterr()
    note = _note_after(captured.out.splitlines(), [f"{n}: drift" for n in _HOOKS])
    assert code == 1
    assert captured.err == ""
    assert note.splitlines()[0] == f"note: git runs the hooks of {git_runs}."
    assert "core.hooksPath is" not in note
    assert f"run only if the hooks of {git_runs} run them" in note
    assert f"To change that, make the hooks of {git_runs} run the installed ones." in (
        note
    )
    assert str(linked / ".git" / "hooks") not in note
    for untrue in ("writes to", "not those of", "unset it", "point core.hooksPath"):
        assert untrue not in note, untrue


def test_a_linked_worktree_with_hooks_path_set_is_not_told_to_point_it_at_dot_git(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    main_checkout, linked = _linked_worktree(tmp_path)
    other = _directory(tmp_path)
    _git(main_checkout, "config", "core.hooksPath", str(other))

    code = githooks.main(_check_argv(linked))

    captured = capsys.readouterr()
    note = _note_after(captured.out.splitlines(), [f"{n}: drift" for n in _HOOKS])
    assert code == 1
    assert captured.err == ""
    assert note.splitlines()[0] == f"note: git runs the hooks of {other}."
    assert f"core.hooksPath is set in {main_checkout / '.git' / 'config'}." in note
    assert f"run only if the hooks of {other} run them" in note
    assert f"To change that, unset it or make the hooks of {other} run the" in note
    assert str(linked / ".git" / "hooks") not in note
    for untrue in ("writes to", "not those of", "point core.hooksPath"):
        assert untrue not in note, untrue


def test_the_note_of_a_repository_names_where_install_writes_and_how_to_point_at_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    other = _directory(tmp_path)
    _git(root, "config", "core.hooksPath", str(other))
    written = root / ".git" / "hooks"

    githooks.main(_install_argv(root))

    note = _note_after(capsys.readouterr().out.splitlines(), _installed_lines())
    assert (
        note.splitlines()[0]
        == f"note: git runs the hooks of {other}, not those of {written}."
    )
    assert (
        f"The hooks that install writes to {written} run only if the hooks of {other} "
        "run them."
    ) in note


def test_the_note_names_where_install_writes_before_the_hooks_directory_exists(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Install creates `.git/hooks`, so it writes there although it is not yet a
    directory when the note is made."""
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    _git(root, "config", "core.hooksPath", str(_directory(tmp_path)))
    written = _remove_the_hooks_directory(root)

    code = githooks.main(_install_argv(root))

    note = _note_after(capsys.readouterr().out.splitlines(), _installed_lines())
    assert code == 0
    assert f"The hooks that install writes to {written} run only if" in note
    assert all((written / name).is_file() for name in _HOOKS)


@pytest.mark.parametrize("command", ["install", "check"])
def test_a_hook_the_disk_refuses_to_look_up_is_an_error_and_no_note_is_printed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    """The note is held back until the command has run: a command that could not run
    prints its error and nothing else, though git does run another directory."""
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    _git(root, "config", "core.hooksPath", str(_directory(tmp_path)))
    hooks = root / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    refused_hook = refused_link(hooks / "pre-commit")
    argv = _install_argv(root) if command == "install" else _check_argv(root)

    code = githooks.main(argv)

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith("ERROR: cannot look up ")
    assert str(refused_hook) in captured.err
    assert not (hooks / "pre-push").exists()


# ---------------------------------------------------------------------------
# a git that cannot answer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["install", "check"])
def test_a_git_that_cannot_name_the_hooks_directory_is_an_error_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    configuration = root / ".git" / "config"
    configuration.write_text(
        configuration.read_text(encoding="utf-8") + "[core]\n\thooksPath\n",
        encoding="utf-8",
    )
    argv = _install_argv(root) if command == "install" else _check_argv(root)

    code = githooks.main(argv)

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith("ERROR:")
    assert "git rev-parse --git-path hooks" in captured.err
    assert _what_git_says(root, "rev-parse", "--git-path", "hooks") in captured.err
    for name in _HOOKS:
        assert not (root / ".git" / "hooks" / name).exists()


def test_a_directory_that_is_not_a_repository_is_an_error_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    not_a_repository = _directory(tmp_path)

    code = githooks.main(_install_argv(not_a_repository))

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith("ERROR:")
    assert _what_git_says(not_a_repository, "rev-parse", "--show-toplevel") in (
        captured.err
    )
    assert not (not_a_repository / ".git").exists()
