"""The make targets that front the kit, and the one Python path every target shares.

`make release` and `make pr-title` are what `.github/workflows/release.yml` and
`.github/workflows/pr-title.yml` run, so the same command runs on a developer's machine
and on the runner; `make github-verify` and `make github-apply` compare and write the
declared GitHub settings. Each recipe only names a Python module: the decisions live in
`devcontainer_config` and `gd_kit`, which their own suites test. What these cases pin is
the wiring: the recipes put both source trees on `PYTHONPATH` through one variable, the
title is read from the environment and never from the command line, `github-apply`
refuses to run without a place to back the rulesets up, and the four targets are
advertised in `make help` as host targets.

The behavior cases run the real recipes. `make pr-title` is hermetic, so it runs for
real; the others are shown with `make -n`, which prints the command a recipe would run
without running it, so no case reaches git, gh or the network.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from conftest import _makefile_text
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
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
    """The command `make -n <target>` prints last, which is what the recipe would
    finally run.

    Only `github-apply` has a guard in front of its command, and what `make -n` prints
    for it is that guard's `if ... fi` block. Anything else before the last line is a
    recipe that grew a step these cases do not know about, so it fails here instead of
    being skipped over.
    """
    done = _make("-n", target, *args)
    assert done.returncode == 0, done.stderr
    *earlier, last = [line for line in done.stdout.splitlines() if line.strip()]
    if target == "github-apply":
        assert earlier[0].startswith("if [ -z "), earlier
        assert earlier[-1].strip() == "fi", earlier
        assert all("printf" in line or "exit 2" in line for line in earlier[1:-1]), (
            earlier
        )
    else:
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


def test_github_apply_passes_the_backup_path_the_caller_gives() -> None:
    backup = f"/nowhere/{uuid.uuid4().hex}.json"

    command = _dry_run_command("github-apply", f"RULESET_BACKUP={backup}")

    assert command.endswith(
        "python3 -m gd_kit.github_settings apply "
        f'--config config/github-settings.json --backup "{backup}"'
    )


def test_github_apply_keeps_a_backup_path_with_a_space_as_one_argument() -> None:
    backup = f"/nowhere/a folder {uuid.uuid4().hex}/backup.json"

    command = _dry_run_command("github-apply", f"RULESET_BACKUP={backup}")

    assert command.endswith(f'--backup "{backup}"')


def test_the_github_verify_help_row_says_make_exits_non_zero_not_one() -> None:
    """The tool exits 1 on drift, but make turns any failed recipe into its own exit
    status 2."""
    help_recipe = _target_recipe_body(_makefile_text(), "help")
    (row,) = [
        line for line in help_recipe.splitlines() if 'row "make github-verify"' in line
    ]

    assert "non-zero" in row
    assert "Exit 1" not in row and "exits 1" not in row


def test_github_apply_refuses_to_run_without_a_backup_path() -> None:
    done = _make("github-apply", env={})

    assert done.returncode == 2
    assert "RULESET_BACKUP is required" in done.stderr
    assert "make github-apply RULESET_BACKUP=" in done.stderr


@pytest.mark.parametrize("target", _TARGETS)
def test_the_module_each_recipe_runs_is_on_the_path_the_recipe_sets(
    target: str,
) -> None:
    """A rename of a module, or a wrong path, fails here and not on the first run."""
    command = _dry_run_command(
        target, *(["RULESET_BACKUP=unused"] if target == "github-apply" else [])
    )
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
