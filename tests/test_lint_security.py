"""`make lint` runs bandit over the project's own Python, with the launcher's own rules
skipped.

`lint-security` joins the lint composition, so the pre-commit hook, `make validate` and
the CI `lint` job run it. bandit comes from the locked `dev` dependency group and reads
`[tool.bandit]` from `pyproject.toml`. It scans every tracked Python file, at every
severity: the config sets no severity floor and no excluded path, and scopes one
rule, the pytest assertion, to the tests tree.

Two rules are skipped, B404 and B603, and after the hook, the postAttach script, the
workspace guard and the relay listener moved their starts to `gd_kit.launch`, the only
matches left in the tracked Python are the launcher's own: its import of the module and
its two calls. The tests here keep that list exactly as approved, so a third skip, a
severity floor or an excluded path fails the suite and has to be argued for, and they
run the real bandit with the real config to show what is still reported and what is
not. They also run bandit with no skips at all over the one file that still imports
`subprocess`, so a second importer, or a call the launcher added, fails here. A process
started by a bare executable name (B607) is reported, so a call that names an
executable by its absolute path is the only way to start one.

The text tests pin the wiring. The behavior tests run the real recipe with a stub tool
for what it asks of bandit and for the guard against an empty file list, and the real
bandit over throwaway files for what the config does.

The last tests run the real bandit over `tests/` itself, with the same repository
config, and hold the tree to nothing: the scan set names every tracked Python file,
and the config scopes the pytest assertion to this tree, the operator's decision on
issue #66. Every rule the scan raised on test code beyond the assertion was fixed in
the code of the tests (measured 2026-12-29: 203 findings, B607, B604, B105, B106,
B108, B324 and B311), and a reintroduced one fails here.
"""

from __future__ import annotations

import json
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
from gitfixtures import tracked_files
from markdown_blocks import collapse
from test_lint_python_and_workflows import _assignment, _lint_prerequisites, _Run
from test_makefile_contract import _phony_targets, _target_recipe_body
from test_one_launcher import _LAUNCHER, _imports_subprocess, _tracked_python

_ROOT = find_root(Path(__file__).resolve().parent)
_PYPROJECT = _ROOT / "pyproject.toml"
_TIMEOUT_ENV_VAR = "BANDIT_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 120.0
_SCAN_TIMEOUT_ENV_VAR = "BANDIT_TESTS_SCAN_TIMEOUT_SECONDS"
_SCAN_DEFAULT_TIMEOUT_SECONDS = 240.0

# The skipped rules, each with the issue that records it. The launcher is the one
# module that starts a process; after the last caller moved to it, its own import and
# its two calls are the only matches these skips cover.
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
# The config: exactly the approved skips and the one scoped rule, nothing that
# lowers the bar
# ---------------------------------------------------------------------------


def test_the_skipped_rules_are_exactly_the_launchers_own_two() -> None:
    assert sorted(_bandit_config()["skips"]) == sorted(_SKIPS)


def test_the_config_names_nothing_but_the_skips_and_the_scoped_rule() -> None:
    """No severity floor, no confidence floor, no excluded path. The one per-plugin
    config is the approved scope of the pytest assertion to the tests tree, and a
    plugin config beyond it fails here the way a third skip does."""
    assert set(_bandit_config()) == {"skips", "assert_used"}


def test_the_scoped_rule_is_exactly_the_tests_tree() -> None:
    """The per-plugin config freezes the one approved scope: the pytest assertion
    for the tests tree alone, the value the operator approved on issue #66."""
    assert _bandit_config()["assert_used"]["skips"] == ["./tests/*"]


@pytest.mark.parametrize(("rule", "issue"), sorted(_SKIPS.items()))
def test_each_skip_names_the_issue_that_records_it(rule: str, issue: int) -> None:
    assert re.search(
        rf"^#\s+{rule}\s+#{issue}\b", _PYPROJECT.read_text(encoding="utf-8"), re.M
    )


def test_the_comment_above_the_skips_says_the_launcher_is_what_they_cover() -> None:
    listed = re.findall(
        r"^#\s+(B\d+)\s+#(\d+)\b", _PYPROJECT.read_text(encoding="utf-8"), re.M
    )
    comment = collapse(_PYPROJECT.read_text(encoding="utf-8").split("[tool.bandit]")[0])

    assert {rule: int(issue) for rule, issue in listed} == _SKIPS
    assert len(listed) == len(_SKIPS)
    assert "the only matches left are the launcher's own" in comment
    assert comment.count("B404") == 1
    assert comment.count("B603") == 1


def _words(relative: str) -> str:
    return collapse((_ROOT / relative).read_text(encoding="utf-8"))


def test_the_quality_skill_names_the_skips_that_remain() -> None:
    skill = _words(".agents/skills/gd-quality/SKILL.md")

    assert "The two skips already there (B404, B603)" in skill
    assert "only `gd_kit.launch` itself" in skill
    assert "do not add a third" in skill
    assert "B607" not in skill


def test_the_lint_page_and_the_help_row_count_the_skips_that_remain() -> None:
    assert "The only skips are bandit's two, both the launcher's own" in _words(
        "docs/devcontainer.md"
    )
    assert "with two rules skipped" in _makefile_text()


def test_the_launcher_is_the_only_tracked_importer_outside_the_tests() -> None:
    root, names = _tracked_python()

    importers = sorted(
        name
        for name in names
        if _imports_subprocess((root / name).read_text(encoding="utf-8"))
    )

    assert importers == [_LAUNCHER]


def _bandit_without_skips(
    tmp_path: Path, source: Path
) -> subprocess.CompletedProcess[str]:
    config = tmp_path / "bandit-without-skips.toml"
    config.write_text("[tool.bandit]\nskips = []\n", encoding="utf-8")
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "bandit",
            "--quiet",
            "--configfile",
            str(config),
            str(source),
        ],
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        check=False,
    )


def test_bandit_without_skips_reports_only_the_launchers_own_findings(
    tmp_path: Path,
) -> None:
    """The proof the skips are the launcher's narrow exception and nothing else: with
    the skip list emptied, the one tracked file outside the tests that still imports
    `subprocess` reports its import and its two calls, and nothing more. The test
    beside this one pins that the launcher is the only importer, so between them the
    skips cover no file and no call beyond `launch` itself."""
    done = _bandit_without_skips(tmp_path, _ROOT / _LAUNCHER)

    assert done.returncode == 1, done.stdout
    assert done.stdout.count(">> Issue: ") == 3, done.stdout
    assert done.stdout.count("[B404") == 1
    assert done.stdout.count("[B603") == 2


# ---------------------------------------------------------------------------
# The recipe, with a stub for bandit
# ---------------------------------------------------------------------------


def test_the_recipe_hands_bandit_the_tracked_python(tmp_path: Path) -> None:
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
    assert "tests/test_lint_security.py" in files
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


def test_the_two_skipped_rules_are_not_reported(tmp_path: Path) -> None:
    source = (
        "import subprocess\n\nsubprocess.run(['/usr/bin/git', 'status'], check=False)\n"
    )
    done = _bandit(tmp_path, source)
    assert done.returncode == 0, done.stdout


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


# ---------------------------------------------------------------------------
# The scan over the tracked Python under `tests/`, held to nothing
# ---------------------------------------------------------------------------


# The fixes removed every finding but the pytest assertion, and the config scopes
# that one rule to this tree, so the real bandit over these files reports nothing.


def _tracked_tests() -> list[str]:
    """The tracked Python under `tests/`, relative to the root: the names the scan set
    would hand bandit."""
    timeout = read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    names = tracked_files(_ROOT, "tests/*.py", timeout=timeout)
    assert names, f"git lists no tracked Python under tests/ in {_ROOT}"
    return names


@pytest.fixture(scope="module")
def _tests_findings() -> dict[str, Any]:
    """What the real bandit, with this repository's config, reports over the tracked
    Python under `tests/`: one scan's JSON answer, parsed. bandit exits 1 when it has
    findings and 0 when it has none, and both are answers the pins read."""
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "bandit",
            "--quiet",
            "--configfile",
            str(_PYPROJECT),
            "-f",
            "json",
            *_tracked_tests(),
        ],
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(
            _SCAN_TIMEOUT_ENV_VAR, _SCAN_DEFAULT_TIMEOUT_SECONDS
        ),
        check=False,
    )
    assert done.returncode in (0, 1), done.stderr
    parsed = json.loads(done.stdout)
    assert isinstance(parsed, dict)
    return parsed


def test_bandit_reports_no_error_over_the_tests(
    _tests_findings: dict[str, Any],
) -> None:
    """A file bandit cannot parse is not a finding; it is a hole in the scan."""
    assert _tests_findings["errors"] == []


def test_bandit_over_the_tests_reports_nothing(
    _tests_findings: dict[str, Any],
) -> None:
    assert _tests_findings["results"] == []
