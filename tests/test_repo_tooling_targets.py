"""The make targets that front the kit, and the one Python path every target shares.

`make release` and `make pr-title` are what `.github/workflows/release.yml` and
`.github/workflows/pr-title.yml` run, so the same command runs on a developer's machine
and on the runner; `make github-verify` and `make github-apply` compare and write the
declared GitHub settings. Each recipe only names a Python module: the decisions live in
`devcontainer_config` and `gd_kit`, which their own suites test. What these cases pin is
the wiring: the recipes put both source trees on `PYTHONPATH` through one variable, the
title and the backup path are read from the environment and never written into a recipe,
the command, not a guard in the recipe, refuses a missing backup path, and the four
targets are advertised in `make help` as host targets.

The behavior cases run the real recipes. `make pr-title` is hermetic, so it runs for
real, and so does `make github-apply`, over a stand-in `gh` (`tests/gh_stand_in.py`)
that answers the reads of a repository that already matches the declaration, so no case
reaches git, a real gh or the network. The others are shown with `make -n`, which prints
the command a recipe would run without running it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
from conftest import _makefile_text
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gh_stand_in import StandInGh
from github_fakes import FakeGitHub
from test_makefile_contract import _phony_targets, _target_recipe_body

_TIMEOUT_ENV_VAR = "REPO_TOOLING_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0
_TARGETS = ("release", "pr-title", "github-verify", "github-apply")


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _make(
    *args: str, env: dict[str, str] | None = None, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    make = shutil.which("make")
    assert make is not None, (
        "make must be installed on the machine running this test suite"
    )
    base = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "")}
    return subprocess.run(
        [make, "--no-print-directory", "-C", str(_root()), *args],
        cwd=cwd or _root(),
        env={**base, **(env or {})},
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )


def _dry_run_command(target: str, *args: str) -> str:
    """The one command `make -n <target>` prints, which is what the recipe would run.

    A recipe that grew a step, a guard in front of its command included, prints more
    than one line, and fails here instead of being skipped over.
    """
    done = _make("-n", target, *args)
    assert done.returncode == 0, done.stderr
    *earlier, last = [line for line in done.stdout.splitlines() if line.strip()]
    assert earlier == [], (
        f"make -n {target} printed more than its one command: {earlier}"
    )
    return last


def _python_path_from(command: str) -> list[Path]:
    match = re.search(r"PYTHONPATH=(\S+)", command)
    assert match is not None, f"no PYTHONPATH in {command!r}"
    return [Path(part) for part in match.group(1).split(":")]


# ---------------------------------------------------------------------------
# the shared Python path
# ---------------------------------------------------------------------------


def test_one_variable_names_both_source_trees_and_both_exist() -> None:
    command = _dry_run_command("release")

    directories = _python_path_from(command)

    assert directories == [
        _root() / ".claude" / "plugins" / "devcontainer" / "scripts",
        _root() / "packages" / "gd-kit" / "src",
    ]
    assert (directories[0] / "devcontainer_config" / "__init__.py").is_file()
    assert (directories[1] / "gd_kit" / "__init__.py").is_file()


def test_every_python_invocation_in_the_makefile_uses_that_one_variable() -> None:
    makefile = _makefile_text()

    assignments = re.findall(r"PYTHONPATH=(\S+)", makefile)

    assert assignments, "no PYTHONPATH assignment found in the Makefile"
    assert set(assignments) == {"$(PYTHON_SRC_PATH)"}


def test_the_source_path_variable_is_the_scripts_directory_then_the_kit() -> None:
    makefile = _makefile_text()

    assert re.search(
        r"^PYTHON_SRC_PATH := \$\(DEVCONTAINER_SCRIPTS_DIR\):\$\(GD_KIT_SRC_DIR\)$",
        makefile,
        re.MULTILINE,
    )
    assert re.search(
        r"^GD_KIT_SRC_DIR := \$\(CURDIR\)/packages/gd-kit/src$", makefile, re.MULTILINE
    )


# ---------------------------------------------------------------------------
# wiring
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target", _TARGETS)
def test_the_target_is_phony(target: str) -> None:
    assert target in _phony_targets(_makefile_text())


@pytest.mark.parametrize("target", _TARGETS)
def test_the_target_has_one_help_row_and_it_is_a_host_target(target: str) -> None:
    help_recipe = _target_recipe_body(_makefile_text(), "help")

    rows = [line for line in help_recipe.splitlines() if f'row "make {target}"' in line]

    assert len(rows) == 1
    assert '"host"' in rows[0]


def test_release_runs_the_plugin_release_module() -> None:
    command = _dry_run_command("release")

    assert command.endswith("python3 -m devcontainer_config.plugin_release")


def test_pr_title_runs_the_title_check_reading_the_title_from_the_environment() -> None:
    command = _dry_run_command("pr-title")

    assert command.endswith("python3 -m gd_kit.conventional --title-env PR_TITLE")


def test_the_pr_title_recipe_never_expands_the_title_into_the_command() -> None:
    recipe = _target_recipe_body(_makefile_text(), "pr-title")

    assert "$(PR_TITLE)" not in recipe
    assert "${PR_TITLE}" not in recipe
    assert "$$PR_TITLE" not in recipe


def _comment_above(makefile: str, target: str) -> str:
    """The `#` comment block directly above `<target>:`, without the leading hashes."""
    lines = makefile.splitlines()
    at = lines.index(next(line for line in lines if line.startswith(f"{target}:")))
    comment: list[str] = []
    for line in reversed(lines[:at]):
        if not line.startswith("#"):
            break
        comment.append(line.lstrip("# ").rstrip())
    return " ".join(reversed(comment))


def test_the_pr_title_comment_calls_only_the_environment_form_safe() -> None:
    """`make pr-title PR_TITLE=...` is expanded by make, so only the environment form is
    safe."""
    comment = _comment_above(_makefile_text(), "pr-title")

    assert "environment" in comment
    assert "docs/gd-kit.md" in comment
    assert "or the same as a make variable" not in comment
    assert "expands" in comment, (
        "the comment must say make expands a variable given as an argument"
    )


def test_github_verify_compares_the_declared_file_with_the_live_settings() -> None:
    command = _dry_run_command("github-verify")

    assert command.endswith(
        "python3 -m gd_kit.github_settings verify --config config/github-settings.json"
    )


_APPLY_COMMAND = (
    "python3 -m gd_kit.github_settings apply "
    "--config config/github-settings.json --backup-env RULESET_BACKUP"
)


@pytest.mark.parametrize("given", ["as-an-argument", "not-at-all"])
def test_github_apply_names_the_backup_variable_and_never_its_value(
    given: str,
) -> None:
    backup = f"/nowhere/a folder {uuid.uuid4().hex}/backup.json"

    command = _dry_run_command(
        "github-apply",
        *([f"RULESET_BACKUP={backup}"] if given == "as-an-argument" else []),
    )

    assert command.endswith(_APPLY_COMMAND)
    assert backup not in command


def test_the_text_that_showed_the_injection_is_not_in_the_recipe() -> None:
    done = _make("-n", "github-apply", 'RULESET_BACKUP=x"; echo INJECTED; "')

    assert done.returncode == 0, done.stderr
    assert "INJECTED" not in done.stdout
    assert done.stdout.strip().endswith(_APPLY_COMMAND)


def test_the_github_apply_recipe_is_one_command_that_never_expands_the_path() -> None:
    recipe = _target_recipe_body(_makefile_text(), "github-apply")

    assert "$(RULESET_BACKUP)" not in recipe
    assert "${RULESET_BACKUP}" not in recipe
    assert "$$RULESET_BACKUP" not in recipe
    assert "if [ -z" not in recipe
    assert [line.strip() for line in recipe.splitlines() if line.strip()] == [
        "@PYTHONPATH=$(PYTHON_SRC_PATH) python3 -m gd_kit.github_settings apply "
        "--config $(GITHUB_SETTINGS_FILE) --backup-env RULESET_BACKUP"
    ]


def test_the_github_apply_comment_says_the_path_is_read_from_the_environment() -> None:
    comment = _comment_above(_makefile_text(), "github-apply")

    assert "RULESET_BACKUP" in comment
    assert "--backup-env" in comment
    assert "environment" in comment
    assert "runs nothing" in comment
    assert "expands" in comment, (
        "the comment must say make expands a dollar sign in an argument"
    )
    assert (
        "A path that holds a function call, such as `$(shell ...)`, is evaluated by "
        "`make` when it is given as an argument, so give such a path in the "
        "environment"
    ) in comment
    assert "refuses a path that is not set or is empty" in comment


def _declared_settings() -> dict[str, Any]:
    text = (_root() / "config" / "github-settings.json").read_text(encoding="utf-8")
    declaration: dict[str, Any] = json.loads(text)
    return declaration


def _scratch(tmp_path: Path) -> Path:
    folder = tmp_path / f"scratch-{uuid.uuid4().hex}"
    folder.mkdir()
    return folder


def _github_apply(
    folder: Path, *args: str, env: dict[str, str]
) -> tuple[subprocess.CompletedProcess[str], StandInGh, dict[str, str]]:
    """`make github-apply` for real, run from `folder`, over a stand-in `gh` that
    answers the reads of a repository whose settings already match the declaration.

    Returns the finished run, the stand-in, and the reads it was given a table for.
    """
    answers = FakeGitHub(_declared_settings()).read_answers()
    gh = StandInGh(folder, answers)
    path = f"{gh.directory}{os.pathsep}{os.environ['PATH']}"
    done = _make("github-apply", *args, env={"PATH": path, **env}, cwd=folder)
    return done, gh, answers


# Backup paths whose last part is shell syntax, as the one name of a file in a folder.
# `{marker}` stands for a word that only a shell that ran the text would print alone on
# a line. The first holds the text the issue showed; each is safe on a file system.
_NAMES_OF_ANY_KIND = {
    "quote-semicolon-echo": 'x"; echo {marker}; "',
    "single-quote-and-hash": "it's; echo {marker} #",
    "spaces": "a folder with spaces ; echo {marker}",
}
# Make expands a dollar sign in an argument before the recipe runs, so these two reach
# the command only in the environment, where make passes them on as they are.
_NAMES_FOR_THE_ENVIRONMENT = {
    "command-substitution": "$(echo {marker}) done",
    "backticks-and-a-variable": "`echo {marker}` $HOME",
}


def _runs_nothing_and_backs_up_to_one_path(
    done: subprocess.CompletedProcess[str],
    gh: StandInGh,
    answers: dict[str, str],
    backup: Path,
    marker: str,
) -> None:
    assert done.returncode == 0, done.stderr
    assert backup.is_file()
    assert [entry.name for entry in backup.parent.iterdir()] == [backup.name]
    lines = done.stdout.splitlines()
    assert lines[0].endswith(f" to {backup}"), lines
    assert [line for line in lines if marker in line] == [lines[0]], (
        "a line of output holds the marker alone or beside other text: a command ran"
    )
    assert marker not in done.stderr
    assert gh.calls() == [["api", path] for path in answers], (
        "gh was asked for more than the reads, or for fewer"
    )


@pytest.mark.parametrize("name", _NAMES_OF_ANY_KIND.values(), ids=_NAMES_OF_ANY_KIND)
@pytest.mark.parametrize("given", ["in-the-environment", "as-an-argument"])
def test_a_backup_path_with_shell_syntax_is_one_path_and_runs_nothing(
    tmp_path: Path, given: str, name: str
) -> None:
    marker = f"INJECTED_{uuid.uuid4().hex}"
    folder = _scratch(tmp_path)
    backup = folder / "backups" / name.format(marker=marker)
    arguments, environment = (
        ((f"RULESET_BACKUP={backup}",), {})
        if given == "as-an-argument"
        else ((), {"RULESET_BACKUP": str(backup)})
    )

    done, gh, answers = _github_apply(folder, *arguments, env=environment)

    _runs_nothing_and_backs_up_to_one_path(done, gh, answers, backup, marker)


@pytest.mark.parametrize(
    "name", _NAMES_FOR_THE_ENVIRONMENT.values(), ids=_NAMES_FOR_THE_ENVIRONMENT
)
def test_a_dollar_sign_or_backticks_in_the_environment_are_one_path_and_run_nothing(
    tmp_path: Path, name: str
) -> None:
    marker = f"INJECTED_{uuid.uuid4().hex}"
    folder = _scratch(tmp_path)
    backup = folder / "backups" / name.format(marker=marker)

    done, gh, answers = _github_apply(folder, env={"RULESET_BACKUP": str(backup)})

    _runs_nothing_and_backs_up_to_one_path(done, gh, answers, backup, marker)


def test_github_apply_refuses_to_run_without_a_backup_path(tmp_path: Path) -> None:
    folder = _scratch(tmp_path)

    done, gh, _ = _github_apply(folder, env={})

    assert "Error 2" in done.stderr
    assert "ERROR: the environment variable RULESET_BACKUP is not set" in done.stderr
    assert "make github-apply RULESET_BACKUP=" in done.stderr
    assert done.stdout == ""
    assert gh.calls() == []
    assert not (folder / "backups").exists()


def test_github_apply_refuses_an_empty_backup_path(tmp_path: Path) -> None:
    folder = _scratch(tmp_path)

    done, gh, _ = _github_apply(folder, "RULESET_BACKUP=", env={})

    assert "Error 2" in done.stderr
    assert "ERROR: the environment variable RULESET_BACKUP is empty" in done.stderr
    assert "make github-apply RULESET_BACKUP=" in done.stderr
    assert gh.calls() == []


def test_the_github_verify_help_row_says_make_exits_non_zero_not_one() -> None:
    """The tool exits 1 on drift, but make turns any failed recipe into its own exit
    status 2."""
    help_recipe = _target_recipe_body(_makefile_text(), "help")
    (row,) = [
        line for line in help_recipe.splitlines() if 'row "make github-verify"' in line
    ]

    assert "non-zero" in row
    assert "Exit 1" not in row and "exits 1" not in row


@pytest.mark.parametrize("target", _TARGETS)
def test_the_module_each_recipe_runs_is_on_the_path_the_recipe_sets(
    target: str,
) -> None:
    """A rename of a module, or a wrong path, fails here and not on the first run."""
    command = _dry_run_command(target)
    match = re.search(r"python3 -m (\S+)", command)
    assert match is not None, f"no module in {command!r}"
    module_file = Path(*match.group(1).split(".")).with_suffix(".py")

    holders = [
        directory
        for directory in _python_path_from(command)
        if (directory / module_file).is_file()
    ]

    assert holders, (
        f"{match.group(1)} is not under PYTHONPATH {_python_path_from(command)}"
    )


def test_the_settings_file_the_targets_name_is_the_one_in_the_repository() -> None:
    assert (_root() / "config" / "github-settings.json").is_file()


def test_the_settings_file_is_named_once_and_both_targets_read_that_variable() -> None:
    makefile = _makefile_text()

    definitions = re.findall(r"^GITHUB_SETTINGS_FILE := (\S+)$", makefile, re.MULTILINE)

    assert definitions == ["config/github-settings.json"]
    for target in ("github-verify", "github-apply"):
        recipe = _target_recipe_body(makefile, target)
        assert "$(GITHUB_SETTINGS_FILE)" in recipe, target
        assert "config/github-settings.json" not in recipe, target


# ---------------------------------------------------------------------------
# make pr-title, for real
# ---------------------------------------------------------------------------


def test_an_approved_title_passes_and_names_its_release() -> None:
    done = _make(
        "pr-title", env={"PR_TITLE": "feat(release): share the semver calculation"}
    )

    assert done.returncode == 0, done.stderr
    assert "makes a minor release" in done.stdout


def test_a_title_given_as_a_make_variable_reaches_the_check_too() -> None:
    done = _make("pr-title", "PR_TITLE=fix: a thing")

    assert done.returncode == 0, done.stderr
    assert "makes a patch release" in done.stdout


def test_an_unapproved_title_fails_the_target_with_the_reason() -> None:
    done = _make("pr-title", env={"PR_TITLE": "Update the readme"})

    assert done.returncode != 0
    assert "does not start with an approved prefix" in done.stderr


def test_a_missing_title_fails_the_target_naming_the_variable() -> None:
    done = _make("pr-title", env={})

    assert done.returncode != 0
    assert "the environment variable PR_TITLE is not set" in done.stderr


def test_a_title_holding_shell_syntax_is_read_as_text_and_never_run(
    tmp_path: Path,
) -> None:
    # Short, so the whole title stays inside the length the check allows and the run
    # reaches the point where it would have executed the shell syntax.
    marker = f"pwned-{uuid.uuid4().hex[:12]}"
    title = f"fix: a $(shell touch {marker}) `touch {marker}` ; touch {marker}"
    try:
        done = _make("pr-title", env={"PR_TITLE": title}, cwd=tmp_path)
        assert done.returncode == 0, done.stderr
        assert not (_root() / marker).exists()
        assert not (tmp_path / marker).exists()
    finally:
        (_root() / marker).unlink(missing_ok=True)
