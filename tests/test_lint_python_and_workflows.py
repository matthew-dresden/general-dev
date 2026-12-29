"""`make lint` checks Python with ruff and mypy and the workflows with actionlint.

Three targets join the lint composition, so the same gate runs in the pre-commit hook,
in `make validate` and in the CI `lint` job, which runs `make lint`:

- `lint-python` runs `ruff check` and then `ruff format --check` over the repository.
  ruff comes from the locked `dev` dependency group, so a developer and CI check
  against one version.
- `lint-types` runs mypy, strict as `pyproject.toml` configures it, over every
  tracked Python file, from the same locked group: the tests, the scripts, the hooks,
  the provider Python and both packages. The two packages and the `tests` directory
  are found through `MYPYPATH`, as pytest finds them through its `pythonpath` setting
  and its rootdir insertion, and `--explicit-package-bases` names each file by the
  `MYPYPATH` entry that holds it.
- `lint-workflows` runs actionlint over `.github/workflows`, with shellcheck supplied
  to it so the shell in every `run` step is checked too. Both come through `uvx`, as
  every other lint tool here does, so `uv` stays the only host prerequisite.

The text tests pin the wiring: the composition, `.PHONY`, and the tool each target
runs. The behavior tests run the real recipes with the tool replaced by a stub, as the
`?=` assignment allows, and check what the recipe asks of it and that its exit status
decides the target's: a finding in either ruff command fails the target, and the
format check does not run once the lint check has failed.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest
from conftest import _makefile_text
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gd_kit.executables import resolve_executable
from gitfixtures import hermetic_git_env
from test_makefile_contract import _phony_targets, _run_make, _target_recipe_body
from workflow_steps import write_stub

_TARGETS = ("lint-python", "lint-types", "lint-workflows")
_TIMEOUT_ENV_VAR = "MAKEFILE_LINT_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

# Records its arguments, and the MYPYPATH it was started with, and fails when its
# arguments are exactly STUB_FAIL_ON, or always when STUB_FAIL_ALWAYS is set.
_TOOL_STUB = """\
echo "$*" >> "$STUB_LOG"
echo "${MYPYPATH:-}" > "$STUB_LOG.mypypath"
if [ "$*" = "${STUB_FAIL_ON:-}" ] || [ -n "${STUB_FAIL_ALWAYS:-}" ]; then
  echo "the stub tool reports a finding" >&2
  exit 1
fi
"""


def _lint_prerequisites() -> list[str]:
    match = re.search(r"^lint:(.*)$", _makefile_text(), re.MULTILINE)
    assert match is not None, "no lint target found in Makefile"
    return match.group(1).split()


def _assignment(name: str) -> str:
    match = re.search(rf"^{name}\s*\?=\s*(.+)$", _makefile_text(), re.MULTILINE)
    assert match is not None, f"no `{name} ?=` assignment in the Makefile"
    return match.group(1).strip()


def _tracked_python(root: Path) -> list[str]:
    done = subprocess.run(
        [resolve_executable("git"), "-C", str(root), "ls-files", "-z", "--", "*.py"],
        capture_output=True,
        text=True,
        check=True,
        env=hermetic_git_env(os.environ),
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    return sorted(name for name in done.stdout.split("\0") if name)


def _definition(name: str) -> str:
    match = re.search(rf"^{name}\s*:?=\s*(.+)$", _makefile_text(), re.MULTILINE)
    assert match is not None, f"no `{name}` definition in the Makefile"
    return match.group(1).strip()


@pytest.mark.parametrize("target", _TARGETS)
def test_the_lint_composition_runs_the_target(target: str) -> None:
    assert target in _lint_prerequisites()


@pytest.mark.parametrize("target", _TARGETS)
def test_the_target_is_phony(target: str) -> None:
    assert target in _phony_targets(_makefile_text())


def test_ruff_comes_from_the_locked_dev_group() -> None:
    assert _assignment("PYTHON_LINT") == "uv run --group dev ruff"


def test_mypy_comes_from_the_locked_dev_group() -> None:
    assert _assignment("TYPE_LINT") == "uv run --group dev mypy"


def test_the_types_recipe_checks_every_tracked_python_file() -> None:
    commands = re.findall(
        r"^\t@(MYPYPATH=.*)$",
        _target_recipe_body(_makefile_text(), "lint-types"),
        re.MULTILINE,
    )
    assert commands == [
        "MYPYPATH=$(TYPE_PATH) $(TYPE_LINT) --explicit-package-bases $(TYPE_FILES)"
    ]


def test_the_type_check_reads_the_tests_and_both_packages_through_mypypath() -> None:
    assert _definition("TYPE_PATH") == "$(PYTHON_SRC_PATH):$(CURDIR)/tests"


def test_the_type_check_is_handed_the_tracked_python_files() -> None:
    assert _definition("TYPE_FILES") == "$(shell git ls-files '*.py')"


def test_actionlint_is_given_shellcheck_through_uvx() -> None:
    assert _assignment("WORKFLOW_LINT") == (
        "$(UVX) --from actionlint-py --with shellcheck-py actionlint"
    )


def test_the_python_recipe_runs_the_lint_check_then_the_format_check() -> None:
    commands = re.findall(
        r"^\t@(\$\(PYTHON_LINT\).*)$",
        _target_recipe_body(_makefile_text(), "lint-python"),
        re.MULTILINE,
    )
    assert commands == ["$(PYTHON_LINT) check .", "$(PYTHON_LINT) format --check ."]


def test_the_workflow_recipe_runs_actionlint_over_the_repository() -> None:
    commands = re.findall(
        r"^\t@(\$\(WORKFLOW_LINT\).*)$",
        _target_recipe_body(_makefile_text(), "lint-workflows"),
        re.MULTILINE,
    )
    assert commands == ["$(WORKFLOW_LINT)"]


class _Run:
    """`make <target>` run with a stub standing in for the tool, and what the stub
    saw."""

    def __init__(
        self,
        tmp_path: Path,
        target: str,
        *variables: str,
        fail_on: str,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.log = tmp_path / "calls.log"
        self.log.write_text("", encoding="utf-8")
        stub = write_stub(tmp_path / "stubs", "tool", _TOOL_STUB)
        env = {
            **os.environ,
            **{variable: str(stub) for variable in variables},
            "STUB_LOG": str(self.log),
            "STUB_FAIL_ON": fail_on,
            **(env or {}),
        }
        self.done: subprocess.CompletedProcess[str] = _run_make(
            target, env=env, timeout_env_var=_TIMEOUT_ENV_VAR
        )

    @property
    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines()

    @property
    def mypypath(self) -> str:
        return Path(f"{self.log}.mypypath").read_text(encoding="utf-8").strip()


def test_lint_python_passes_when_both_ruff_commands_pass(tmp_path: Path) -> None:
    run = _Run(tmp_path, "lint-python", "PYTHON_LINT", fail_on="never")
    assert run.done.returncode == 0, run.done.stderr
    assert run.calls == ["check .", "format --check ."]


def test_lint_python_fails_on_a_lint_finding_without_running_the_format_check(
    tmp_path: Path,
) -> None:
    run = _Run(tmp_path, "lint-python", "PYTHON_LINT", fail_on="check .")
    assert run.done.returncode != 0
    assert "the stub tool reports a finding" in run.done.stderr
    assert run.calls == ["check ."]


def test_lint_python_fails_on_a_file_ruff_would_reformat(tmp_path: Path) -> None:
    run = _Run(tmp_path, "lint-python", "PYTHON_LINT", fail_on="format --check .")
    assert run.done.returncode != 0
    assert run.calls == ["check .", "format --check ."]


def test_lint_types_checks_every_tracked_python_file_with_the_source_trees_on_mypypath(
    tmp_path: Path,
) -> None:
    run = _Run(tmp_path, "lint-types", "TYPE_LINT", fail_on="never")
    assert run.done.returncode == 0, run.done.stderr
    root = find_root(Path(__file__).resolve().parent)
    assert len(run.calls) == 1, run.calls
    flag, *files = run.calls[0].split()
    assert flag == "--explicit-package-bases"
    assert sorted(files) == _tracked_python(root)
    assert run.mypypath == os.pathsep.join(
        [
            str(root / ".claude" / "plugins" / "devcontainer" / "scripts"),
            str(root / "packages" / "gd-kit" / "src"),
            str(root / "tests"),
        ]
    )


def test_lint_types_fails_when_mypy_reports_an_error(tmp_path: Path) -> None:
    run = _Run(
        tmp_path,
        "lint-types",
        "TYPE_LINT",
        fail_on="never",
        env={"STUB_FAIL_ALWAYS": "1"},
    )
    assert run.done.returncode != 0
    assert "the stub tool reports a finding" in run.done.stderr


def test_format_fixes_the_markdown_and_then_formats_the_python(tmp_path: Path) -> None:
    run = _Run(tmp_path, "format", "MARKDOWN_LINT", "PYTHON_LINT", fail_on="never")
    assert run.done.returncode == 0, run.done.stderr
    assert run.calls[0].startswith("fix "), run.calls
    assert run.calls[1:] == ["format ."]


def test_lint_workflows_runs_actionlint_and_passes_when_it_passes(
    tmp_path: Path,
) -> None:
    run = _Run(tmp_path, "lint-workflows", "WORKFLOW_LINT", fail_on="never")
    assert run.done.returncode == 0, run.done.stderr
    assert run.calls == [""]


def test_lint_workflows_fails_when_actionlint_reports_a_finding(tmp_path: Path) -> None:
    run = _Run(tmp_path, "lint-workflows", "WORKFLOW_LINT", fail_on="")
    assert run.done.returncode != 0
    assert "the stub tool reports a finding" in run.done.stderr
