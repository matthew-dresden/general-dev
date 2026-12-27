"""`make lint` runs bandit over the project's own Python, with two rules skipped.

`lint-security` joins the lint composition, so the pre-commit hook, `make validate` and
the CI `lint` job run it. bandit comes from the locked `dev` dependency group and reads
`[tool.bandit]` from `pyproject.toml`. It scans the tracked Python files outside
`tests/`, at every severity: the config sets no severity floor and no excluded path.

Two rules are skipped, because every use of the `subprocess` module matches them
(B404, B603). Each skip names the issue that removes it. The tests here keep that list
exactly as approved, so a third skip, a severity floor or an excluded path fails the
suite and has to be argued for, and they run the real bandit with the real config to
show what is still reported and what is not. A process started by a bare executable
name (B607) is reported, so a call that names an executable by its absolute path is the
only way to start one. A constant whose name names a credential (B105) is reported too,
so the code names such a constant after what it holds instead of what it stores.

The text tests pin the wiring. The behavior tests run the real recipe with a stub tool
for what it asks of bandit and for the guard against an empty file list, and the real
bandit over throwaway files for what the config does.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
from conftest import _makefile_text
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from markdown_blocks import collapse
from test_lint_python_and_workflows import _assignment, _lint_prerequisites, _Run
from test_makefile_contract import _phony_targets, _target_recipe_body

_ROOT = find_root(Path(__file__).resolve().parent)
_PYPROJECT = _ROOT / "pyproject.toml"
_TIMEOUT_ENV_VAR = "BANDIT_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 120.0

# The skipped rules, each with the issue whose work removes the skip.
_SKIPS = {"B404": 57, "B603": 56}


def _bandit_config() -> dict[str, Any]:
    parsed = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    config = parsed["tool"]["bandit"]
    assert isinstance(config, dict)
    return config


# ---------------------------------------------------------------------------
# The wiring
# ---------------------------------------------------------------------------


def test_the_lint_composition_runs_the_security_scan() -> None:
    assert "lint-security" in _lint_prerequisites()


def test_the_security_target_is_phony() -> None:
    assert "lint-security" in _phony_targets(_makefile_text())


def test_bandit_comes_from_the_locked_dev_group() -> None:
    assert _assignment("SECURITY_LINT") == "uv run --group dev bandit"


def test_the_recipe_scans_the_listed_files_with_the_repository_config() -> None:
    commands = re.findall(
        r"^\t@(\$\(SECURITY_LINT\).*)$",
        _target_recipe_body(_makefile_text(), "lint-security"),
        re.MULTILINE,
    )
    assert commands == [
        "$(SECURITY_LINT) --quiet --configfile pyproject.toml $(SECURITY_FILES)"
    ]


# ---------------------------------------------------------------------------
# The config: exactly the approved skips, nothing that lowers the bar
# ---------------------------------------------------------------------------


def test_the_skipped_rules_are_exactly_the_two_approved() -> None:
    assert sorted(_bandit_config()["skips"]) == sorted(_SKIPS)


def test_the_config_sets_nothing_but_the_skips() -> None:
    """No severity floor, no confidence floor, no excluded path, no per-test
    override."""
    assert set(_bandit_config()) == {"skips"}


@pytest.mark.parametrize(("rule", "issue"), sorted(_SKIPS.items()))
def test_each_skip_names_the_issue_that_removes_it(rule: str, issue: int) -> None:
    assert re.search(
        rf"^#\s+{rule}\s+#{issue}\b", _PYPROJECT.read_text(encoding="utf-8"), re.M
    )


def test_the_comment_above_the_skips_lists_exactly_the_skipped_rules() -> None:
    listed = re.findall(
        r"^#\s+(B\d+)\s+#(\d+)\b", _PYPROJECT.read_text(encoding="utf-8"), re.M
    )

    assert {rule: int(issue) for rule, issue in listed} == _SKIPS
    assert len(listed) == len(_SKIPS)


def _words(relative: str) -> str:
    return collapse((_ROOT / relative).read_text(encoding="utf-8"))


def test_the_quality_skill_names_the_skips_that_remain() -> None:
    skill = _words(".agents/skills/gd-quality/SKILL.md")

    assert "The two skips already there (B404, B603)" in skill
    assert "do not add a third" in skill
    assert "B607" not in skill
    assert "B105" not in skill


def test_the_lint_page_and_the_help_row_count_the_skips_that_remain() -> None:
    assert "The only skips are bandit's two" in _words("docs/devcontainer.md")
    assert "with two rules skipped" in _makefile_text()


# ---------------------------------------------------------------------------
# The recipe, with a stub for bandit
# ---------------------------------------------------------------------------


def test_the_recipe_hands_bandit_the_tracked_python_outside_tests(
    tmp_path: Path,
) -> None:
    run = _Run(tmp_path, "lint-security", "SECURITY_LINT", fail_on="never")
    assert run.done.returncode == 0, run.done.stderr
    (call,) = run.calls
    prefix = "--quiet --configfile pyproject.toml "
    assert call.startswith(prefix)
    files = call.removeprefix(prefix).split()
    assert ".devcontainer/resmon-disks.py" in files
    assert ".claude/plugins/devcontainer/scripts/devcontainer_config/cli.py" in files
    assert "packages/gd-kit/src/gd_kit/secrets_scan.py" in files
    assert "packages/gd-kit/src/gd_kit/github_settings.py" in files
    assert not [name for name in files if name.startswith("tests/")]
    assert all(name.endswith(".py") for name in files)


def test_a_finding_from_bandit_fails_the_target(tmp_path: Path) -> None:
    run = _Run(
        tmp_path,
        "lint-security",
        "SECURITY_LINT",
        fail_on="never",
        env={"STUB_FAIL_ALWAYS": "1"},
    )
    assert run.done.returncode != 0
    assert "the stub tool reports a finding" in run.done.stderr


def test_an_empty_file_list_fails_instead_of_scanning_nothing(tmp_path: Path) -> None:
    run = _Run(
        tmp_path,
        "lint-security",
        "SECURITY_LINT",
        fail_on="never",
        env={"SECURITY_FILES": ""},
    )
    assert run.done.returncode != 0
    assert "SECURITY_FILES resolved to nothing" in run.done.stderr
    assert run.calls == []


# ---------------------------------------------------------------------------
# The config, with the real bandit
# ---------------------------------------------------------------------------


def _bandit(tmp_path: Path, source: str) -> subprocess.CompletedProcess[str]:
    probe = tmp_path / "probe.py"
    probe.write_text(source, encoding="utf-8")
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "bandit",
            "--quiet",
            "--configfile",
            str(_PYPROJECT),
            str(probe),
        ],
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        check=False,
    )


def test_a_rule_that_is_not_skipped_is_reported_at_low_severity(tmp_path: Path) -> None:
    done = _bandit(tmp_path, "def check(value):\n    assert value\n")
    assert done.returncode == 1, done.stdout
    assert "B101" in done.stdout


def test_a_high_severity_finding_is_reported(tmp_path: Path) -> None:
    done = _bandit(tmp_path, "import hashlib\n\nhashlib.md5(b'x')\n")
    assert done.returncode == 1, done.stdout
    assert "B324" in done.stdout


def test_a_swallowed_exception_is_reported(tmp_path: Path) -> None:
    done = _bandit(tmp_path, "try:\n    pass\nexcept Exception:\n    pass\n")
    assert done.returncode == 1, done.stdout
    assert "B110" in done.stdout


def test_the_skipped_rules_are_not_reported(tmp_path: Path) -> None:
    source = "import subprocess\n"
    source += "subprocess.run(['/usr/bin/git', 'status'], check=False)\n"
    done = _bandit(tmp_path, source)
    assert done.returncode == 0, done.stdout


def test_a_constant_that_names_a_credential_is_reported(tmp_path: Path) -> None:
    done = _bandit(tmp_path, "session_token = 'AWS_SESSION_TOKEN'\n")
    assert done.returncode == 1, done.stdout
    assert "B105" in done.stdout


@pytest.mark.parametrize("executable", ["git", "df", "openssl"])
def test_a_process_started_by_a_bare_executable_name_is_reported(
    tmp_path: Path, executable: str
) -> None:
    source = f"import subprocess\n\nsubprocess.run(['{executable}', 'status'])\n"
    done = _bandit(tmp_path, source)
    assert done.returncode == 1, done.stdout
    assert "B607" in done.stdout


def test_a_process_started_by_an_absolute_path_is_not_reported_as_a_bare_name(
    tmp_path: Path,
) -> None:
    source = "import subprocess\n\nsubprocess.run(['/usr/bin/git', 'status'])\n"
    done = _bandit(tmp_path, source)
    assert "B607" not in done.stdout
