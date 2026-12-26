"""Contract tests for `.github/workflows/ci.yml` (E1-F1-S1-T3).

CI is an inbound integration whose contract is defined entirely by this one
file (spec Section 11): `main` requires the `lint` and `test` status checks. The suite
runs as slices, one `shard` job for each number of a matrix, and the `test` job is the
check that stands for all of them. A text search over the raw YAML would pass on a
`test:` job commented out, nested under the wrong key, or a step whose command merely
mentions `make coverage` inside an unrelated string -- none of which would actually
run in CI. Every assertion here instead parses the file with `yaml.safe_load` and
indexes into the resulting structure, so only a job and step that GitHub Actions
itself would execute can satisfy it.

The first group of cases pins the slicing: that the check named `test` needs every
slice and runs whatever the slices ended as, that its first step fails it unless every
slice succeeded (and is run here for each result a job can end with), that no step
continues on error and no step of that check can be skipped by a condition of its own,
that the number of slices is declared once and the matrix lists that many, and that
the data of each slice is uploaded and downloaded by the same names. What only a real
run proves is left to a real run: that GitHub starts the slices on separate runners,
that a skipped required check is read as passed, and that the artifacts reach the
`test` job.

`.github/workflows/ci.yml` is not Python production source under
`.claude/plugins/devcontainer/scripts/devcontainer_config` (this task's Changes Manifest
carries no rows there), so unlike the modules that test Python production source this
module needs no deferred-import convention: the TDD RED gate stashes only the workflow
file itself back to its pre-change, `lint`-only state, and the file continues to exist
either way. `yaml` and `gitignore_check` both import cleanly regardless of which state
the workflow is in, so a module-level import never risks turning a genuine test failure
into a collection error.

The `shell: bash` requirement for every `run` step is checked for all the
workflows at once by `tests/test_workflow_shell.py`.

`test_ci_zsh_install_step_package_matches_makefile_prerequisites_row`
(AC-TEST-006, transferred from E3-F2-S2-T5's AC-TEST-003) is the one case in
this module that also reads `Makefile`. E3-F2-S2-T5 owns the Makefile's
`test` PREREQUISITES row -- the host-side documentation of the same `zsh`
dependency this file's `Install zsh` step satisfies in CI -- but that unit's
own suite (`tests/test_makefile_contract.py`) cannot see this file's step,
so the drift check has to live on this side of the pair. Both the CI
package name and the documented package name are parsed out of the files
that declare them (`_ci_zsh_install_package_name`,
`_makefile_test_row_linux_package_name`) rather than hardcoded, so the
comparison is a real cross-check of two independently-authored strings, not
two copies of the same literal. `_makefile_text` and `_resolve_make_refs`
are imported from `tests/conftest.py` rather than defined here
(`_make_variable`, the helper `_resolve_make_refs` calls internally, lives
in `tests/conftest.py` too but is not imported directly by any test in this
file): `tests/test_makefile_contract.py` needs the identical
Makefile-variable-resolution logic, and a private copy in each file risked
one drifting from the other while its sibling suite stayed green.
`test_makefile_parsing_helpers_are_defined_once` pins that neither this file
nor `tests/test_makefile_contract.py` locally re-declares them, mirroring
the precedent `tests/test_render.py::test_shared_fixture_helpers_are_defined_once`
already sets for `_generated_dir`/`_example_root`.
"""

from __future__ import annotations

import ast
import copy
import fnmatch
import re
from pathlib import Path
from typing import Any

import conftest
import pytest
import yaml
from conftest import _make_default, _makefile_text, _resolve_make_refs
from gitignore_check import repo_root
from python_version_support import (
    PYTHON_VERSION_FILE,
    interpreter_selections,
    python_version_text,
)
from workflow_steps import load_workflow, run_script, run_steps, workflow_names

# Mirrors `[tool.coverage.run] source` in pyproject.toml (E1-F1-S1-T1): the plugin's
# `devcontainer_config` package and the shared `gd_kit` package. The CI coverage
# steps do not spell this path themselves: a slice's command is exactly
# `make coverage` and the combine's is exactly `make coverage-combine`, and the
# Makefile-side pin in tests/test_makefile_contract.py (which imports this constant
# from here) proves that `coverage` expands $(PYTEST) with this exact path -- so CI,
# the Makefile and the coverage tool's own configuration still cannot name different
# trees. The floor is declared once, in the Makefile, and
# tests/test_shard_make.py holds it to `[tool.coverage.report] fail_under`.
_PACKAGE_COVERAGE_PATHS = (
    ".claude/plugins/devcontainer/scripts/devcontainer_config",
    "packages/gd-kit/src/gd_kit",
)

# The suite runs as slices on a matrix of runners. A slice runs the shared Makefile
# target a person runs, with the two shard variables in the environment of its step, and
# the combine runs the shared target that joins the slices' coverage, so the commands
# live in exactly one place: the recipes these constants name.
_SHARD_JOB = "shard"
_COMBINE_JOB = "test"
_COVERAGE_COMMAND = "make coverage"
_COMBINE_COMMAND = "make coverage-combine"
_SHARD_COUNT_ENV = "SHARD_COUNT"
_SHARD_MATRIX_KEY = "shard"

# The suite's shell end-to-end cases parametrize over ("bash", "zsh");
# `ubuntu-latest`'s base image does not ship zsh, so the
# shard job must install it itself before `make coverage` runs. Both markers must
# appear in the SAME run step's command text -- a bare "zsh" substring match
# would be satisfied by a step whose command only mentions zsh in a comment
# and never installs it.
_ZSH_INSTALL_COMMAND_MARKER = "apt-get install"
_ZSH_PACKAGE_MARKER = "zsh"


def _zsh_install_step_indices(run_steps: list[tuple[int, dict[str, Any]]]) -> list[int]:
    """Indices, within `run_steps`, of steps whose command actually installs zsh.

    A step satisfies this only when its `run` text contains both an
    `apt-get install`-shaped command AND the package name `zsh`, so a step
    that merely mentions zsh in a comment or in unrelated prose does not
    satisfy it.
    """
    return [
        index
        for index, step in run_steps
        if _ZSH_INSTALL_COMMAND_MARKER in step["run"]
        and _ZSH_PACKAGE_MARKER in step["run"]
    ]


_APT_GET_INSTALL_PATTERN = re.compile(r"apt-get install(?:\s+-y)?\s+(\S+)")


def _apt_get_package_name(command_text: str) -> str:
    """The package name argument of an `apt-get install [-y] <package>` command.

    Applied to both the CI workflow's `Install zsh` step and to the
    Makefile PREREQUISITES row's Linux install hint
    (`_makefile_test_row_linux_package_name`), so the AC-TEST-006 cross-check
    compares two independently-parsed package names to each other instead of
    hardcoding either one as a separate literal in this file.
    """
    match = _APT_GET_INSTALL_PATTERN.search(command_text)
    assert match is not None, (
        f"expected an 'apt-get install [-y] <package>' command in {command_text!r}"
    )
    return match.group(1)


def _ci_zsh_install_package_name(workflow: dict[str, Any]) -> str:
    """The package name the CI shard job's `Install zsh` step actually installs.

    Located by that step's own declared `name` (there must be exactly one),
    then read out of its `run` text with `_apt_get_package_name`.
    """
    jobs = _jobs(workflow)
    assert _SHARD_JOB in jobs, f"the workflow has no job named {_SHARD_JOB!r}"
    steps = jobs[_SHARD_JOB].get("steps", [])
    install_steps = [step for step in steps if step.get("name") == "Install zsh"]
    assert len(install_steps) == 1, (
        "expected exactly one step named 'Install zsh' in the shard job, found "
        f"{len(install_steps)}"
    )
    return _apt_get_package_name(install_steps[0]["run"])


def _makefile_test_row_linux_package_name(makefile_text: str) -> str:
    """The package name the Makefile's `test` PREREQUISITES row installs on Linux.

    Reads the row directly out of the `help` recipe's own `@printf` line (not
    `make help`'s rendered output), resolves any `$(TEST_INSTALL_HINT_...)`
    reference against the Makefile's own variable declaration, and applies
    `_apt_get_package_name` to the resolved text -- picking out the `apt-get`
    (Linux) command specifically, even though the same row also carries a
    `brew install` (macOS) command for the same tool.
    """
    help_recipe_match = re.search(
        r"^help:.*\n((?:\t.*\n?)*)", makefile_text, re.MULTILINE
    )
    assert help_recipe_match is not None, "no help target found in Makefile"
    help_body = help_recipe_match.group(1)

    row_pattern = re.compile(
        r"^\t@printf '  %-23s %s\\n' \"test\"\s+\"([^\"]*)\"$", re.MULTILINE
    )
    row_match = row_pattern.search(help_body)
    assert row_match is not None, (
        "no PREREQUISITES row found for 'test' in the help recipe"
    )
    row = _resolve_make_refs(makefile_text, row_match.group(1))

    return _apt_get_package_name(row)


def _load_workflow() -> dict[str, Any]:
    """Parse `.github/workflows/ci.yml` from the checkout root."""
    workflow_path = repo_root() / ".github" / "workflows" / "ci.yml"
    loaded = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), (
        f"expected a YAML mapping at {workflow_path}, got {type(loaded)}"
    )
    return loaded


def _jobs(workflow: dict[str, Any]) -> dict[str, Any]:
    jobs: dict[str, Any] = workflow["jobs"]
    return jobs


def _run_step_commands(job: dict[str, Any]) -> list[str]:
    """Every `run:` step command in `job`, in declaration order."""
    return [step["run"] for step in job.get("steps", []) if "run" in step]


def _uses_actions(job: dict[str, Any]) -> list[str]:
    """Every `uses:` action reference in `job`, in declaration order."""
    return [step["uses"] for step in job.get("steps", []) if "uses" in step]


def _job(name: str) -> dict[str, Any]:
    jobs = _jobs(_load_workflow())
    assert name in jobs, (
        f"ci.yml has no job named {name!r}; its jobs are {sorted(jobs)}"
    )
    job: dict[str, Any] = jobs[name]
    return job


def _step_named(job: dict[str, Any], name: str) -> dict[str, Any]:
    matches = [step for step in job.get("steps", []) if step.get("name") == name]
    assert len(matches) == 1, f"expected one step named {name!r}, found {len(matches)}"
    step: dict[str, Any] = matches[0]
    return step


def _expression(text: str) -> str:
    """The expression inside `${{ ... }}`, or the text itself when it is not wrapped."""
    stripped = text.strip()
    if stripped.startswith("${{") and stripped.endswith("}}"):
        return stripped[3:-2].strip()
    return stripped


def _needs(job: dict[str, Any]) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else list(needs)


def test_the_workflow_has_a_lint_job_the_slices_and_the_check_that_joins_them() -> None:
    jobs = _jobs(_load_workflow())

    assert {"lint", _SHARD_JOB, _COMBINE_JOB} <= set(jobs)
    for name in ("lint", _SHARD_JOB, _COMBINE_JOB):
        assert jobs[name]["runs-on"] == "ubuntu-latest"


def test_the_jobs_check_out_and_install_uv_with_the_same_actions_as_lint() -> None:
    lint_actions = _uses_actions(_job("lint"))
    checkout_action = next(
        action for action in lint_actions if action.startswith("actions/checkout")
    )
    setup_uv_action = next(
        action for action in lint_actions if action.startswith("astral-sh/setup-uv")
    )

    for name in (_SHARD_JOB, _COMBINE_JOB):
        actions = _uses_actions(_job(name))
        assert checkout_action in actions, name
        assert setup_uv_action in actions, name


# ---------------------------------------------------------------------------
# the check named `test` stands for every slice
# ---------------------------------------------------------------------------


def test_the_check_named_test_is_a_job_of_that_name_and_the_slices_are_not() -> None:
    assert _job(_COMBINE_JOB)["name"] == "test"
    assert _job(_SHARD_JOB)["name"] != "test"


def test_the_check_named_test_needs_every_slice_and_nothing_else() -> None:
    assert _needs(_job(_COMBINE_JOB)) == [_SHARD_JOB]


def test_the_check_named_test_runs_whatever_the_slices_ended_as() -> None:
    """A job whose `needs` did not succeed is skipped unless it says `always()`, and
    GitHub reads a skipped required check as passed."""
    assert _expression(str(_job(_COMBINE_JOB).get("if", ""))) == "always()"


def test_the_slices_do_not_wait_for_lint_and_lint_does_not_wait_for_them() -> None:
    assert "needs" not in _job(_SHARD_JOB)
    assert "needs" not in _job("lint")
    assert "lint" not in _needs(_job(_COMBINE_JOB))


def test_a_slice_that_fails_does_not_cancel_the_others() -> None:
    assert _job(_SHARD_JOB)["strategy"]["fail-fast"] is False


_RESULTS = ["success", "failure", "cancelled", "skipped", ""]


def _slice_result_step() -> tuple[dict[str, Any], str]:
    """The first step of the check named `test`, and the environment variable that holds
    the result of the slices for it."""
    steps = _job(_COMBINE_JOB)["steps"]
    first = steps[0]
    assert "run" in first, "the first step of the test job must be a run step"
    holders = [
        name
        for name, value in first.get("env", {}).items()
        if _expression(str(value)) == f"needs.{_SHARD_JOB}.result"
    ]
    assert len(holders) == 1, (
        f"the first step must read needs.{_SHARD_JOB}.result into one variable: "
        f"{first.get('env')}"
    )
    return first, holders[0]


@pytest.mark.parametrize("result", _RESULTS)
def test_the_first_step_of_the_check_named_test_fails_unless_every_slice_succeeded(
    tmp_path: Path, result: str
) -> None:
    step, variable = _slice_result_step()
    home = tmp_path / "home"
    home.mkdir()

    done = run_script(step, stubs=tmp_path / "stubs", home=home, env={variable: result})

    if result == "success":
        assert done.returncode == 0, done.stderr
    else:
        assert done.returncode != 0, f"a result of {result!r} passed the step"
        assert f"'{result}'" in done.stderr, "the step does not say what it found"


def test_no_job_or_step_of_the_slices_or_the_check_continues_on_error() -> None:
    for name in (_SHARD_JOB, _COMBINE_JOB):
        job = _job(name)
        assert "continue-on-error" not in job, name
        for step in job["steps"]:
            assert "continue-on-error" not in step, (name, step.get("name"))


def _steps_with_a_condition(workflow: dict[str, Any]) -> list[str]:
    """The steps of the check named `test` that carry an `if` of their own.

    The job's `if: always()` makes the check run whatever the slices ended as, and a
    step with an `if` of its own can still be skipped, which GitHub counts as passed. On
    "Re-run all jobs" a slice that fails in the second attempt leaves the artifact of
    its first attempt in the run, so the data alone would not show it: the first step is
    what fails the check, and the combine is what applies the floor, so neither may be
    skippable, and no step has a reason to be.
    """
    steps = _jobs(workflow)[_COMBINE_JOB]["steps"]
    return [
        str(step.get("name") or step.get("uses") or f"step {number}")
        for number, step in enumerate(steps, start=1)
        if "if" in step
    ]


def test_no_step_of_the_check_named_test_has_a_condition_of_its_own() -> None:
    assert _steps_with_a_condition(_load_workflow()) == []


def _with_a_condition(
    workflow: dict[str, Any], position: int, condition: str
) -> dict[str, Any]:
    """A copy of `workflow` whose step number `position` (from 0) of the check named
    `test` has `if: condition`."""
    changed = copy.deepcopy(workflow)
    changed["jobs"][_COMBINE_JOB]["steps"][position]["if"] = condition
    return changed


@pytest.mark.parametrize(
    "condition",
    [
        pytest.param("${{ false }}", id="never"),
        pytest.param(
            "needs.shard.result == 'success'", id="only-when-the-slices-succeeded"
        ),
    ],
)
def test_a_condition_on_any_step_of_the_check_named_test_is_reported(
    condition: str,
) -> None:
    workflow = _load_workflow()
    steps = _jobs(workflow)[_COMBINE_JOB]["steps"]
    assert steps, "the check named test has no steps"

    for position in range(len(steps)):
        reported = _steps_with_a_condition(
            _with_a_condition(workflow, position, condition)
        )
        assert len(reported) == 1, (
            f"an `if: {condition}` on step {position + 1} of the check named test "
            f"was not reported once: {reported}"
        )


# ---------------------------------------------------------------------------
# the number of slices is declared once
# ---------------------------------------------------------------------------


def _count_and_matrix_disagree(workflow: dict[str, Any]) -> str | None:
    """Why the number of slices the workflow declares is not the matrix of its slice
    job, or None when they agree."""
    declared = (workflow.get("env") or {}).get(_SHARD_COUNT_ENV)
    if not isinstance(declared, int) or isinstance(declared, bool) or declared < 1:
        return f"env {_SHARD_COUNT_ENV} is {declared!r}, not a whole number from 1"
    jobs = _jobs(workflow)
    if _SHARD_JOB not in jobs:
        return f"the workflow has no job named {_SHARD_JOB!r}"
    listed = jobs[_SHARD_JOB]["strategy"]["matrix"][_SHARD_MATRIX_KEY]
    if listed != list(range(1, declared + 1)):
        return (
            f"env {_SHARD_COUNT_ENV} is {declared} but the matrix lists {listed}, "
            f"not 1 to {declared}"
        )
    return None


def test_the_matrix_lists_the_numbers_from_one_to_the_count_the_workflow_declares() -> (
    None
):
    assert _count_and_matrix_disagree(_load_workflow()) is None


def _with(workflow: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """A copy of `workflow` with `env.SHARD_COUNT` or the matrix list changed."""
    assert _SHARD_JOB in _jobs(workflow), f"ci.yml has no job named {_SHARD_JOB!r}"
    changed = copy.deepcopy(workflow)
    if "count" in changes:
        changed["env"][_SHARD_COUNT_ENV] = changes["count"]
    if "matrix" in changes:
        strategy = changed["jobs"][_SHARD_JOB]["strategy"]
        strategy["matrix"][_SHARD_MATRIX_KEY] = changes["matrix"]
    return changed


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"count": 5}, id="count-raised-without-the-matrix"),
        pytest.param({"count": 3}, id="count-lowered-without-the-matrix"),
        pytest.param({"matrix": [1, 2, 3, 4, 5]}, id="matrix-grown-without-the-count"),
        pytest.param({"matrix": [1, 2, 3]}, id="matrix-shrunk-without-the-count"),
        pytest.param({"matrix": [2, 3, 4, 5]}, id="matrix-shifted"),
        pytest.param({"matrix": [1, 2, 2, 4]}, id="matrix-repeats-a-number"),
        pytest.param({"count": "4"}, id="count-a-string"),
        pytest.param({"count": 0, "matrix": []}, id="count-zero"),
    ],
)
def test_a_matrix_that_differs_from_the_declared_count_is_reported(
    changes: dict[str, Any],
) -> None:
    assert _count_and_matrix_disagree(_with(_load_workflow(), **changes)) is not None


def test_both_steps_that_name_the_count_read_it_from_the_one_declaration() -> None:
    declared = f"${{{{ env.{_SHARD_COUNT_ENV} }}}}"
    slice_step = _step_named(_job(_SHARD_JOB), "make coverage (one slice)")
    combine_step = _step_named(_job(_COMBINE_JOB), "make coverage-combine")

    assert slice_step["env"]["TEST_SHARD_COUNT"] == declared
    assert combine_step["env"]["TEST_SHARD_COUNT"] == declared
    assert slice_step["env"]["TEST_SHARD_INDEX"] == (
        f"${{{{ matrix.{_SHARD_MATRIX_KEY} }}}}"
    )


# ---------------------------------------------------------------------------
# what a slice runs, and what the check named `test` runs
# ---------------------------------------------------------------------------


def test_a_slice_runs_the_coverage_target_and_no_other_command_of_the_suite() -> None:
    slice_step = _step_named(_job(_SHARD_JOB), "make coverage (one slice)")
    commands = [
        command
        for name in (_SHARD_JOB, _COMBINE_JOB)
        for command in _run_step_commands(_job(name))
    ]

    assert slice_step["run"] == _COVERAGE_COMMAND
    assert slice_step["shell"] == "bash"
    assert "make test" not in commands
    assert not any("pytest" in command for command in commands), (
        "a step runs pytest itself, so the suite would run by two commands"
    )


def test_the_check_named_test_combines_the_slices_with_the_shared_target() -> None:
    steps = _job(_COMBINE_JOB)["steps"]
    combine = [step for step in steps if step.get("run") == _COMBINE_COMMAND]
    download = [
        index
        for index, step in enumerate(steps)
        if str(step.get("uses", "")).startswith("actions/download-artifact")
    ]

    assert len(combine) == 1, "the check named test must run the combine exactly once"
    assert combine[0]["shell"] == "bash"
    assert len(download) == 1
    assert download[0] < steps.index(combine[0]), (
        "the data must be downloaded before it is combined"
    )


def test_the_coverage_step_comment_names_both_packages_the_gate_measures() -> None:
    """A red combine can come from either package, so the comment says it measures
    both."""
    text = (repo_root() / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    lines = text.splitlines()
    step = next(
        i
        for i, line in enumerate(lines)
        if line.strip() == "- name: make coverage-combine"
    )
    comment: list[str] = []
    for line in reversed(lines[:step]):
        if not line.strip().startswith("#"):
            break
        comment.append(line)

    block = " ".join(comment)
    assert "devcontainer_config" in block
    assert "gd_kit" in block


def test_the_runner_setup_is_in_the_slice_job_once_and_not_in_the_test_job() -> None:
    slice_names = [step.get("name") for step in _job(_SHARD_JOB)["steps"]]
    combine_commands = "\n".join(_run_step_commands(_job(_COMBINE_JOB)))

    assert slice_names.count("Install zsh") == 1
    assert slice_names.count("Install terraform and terragrunt") == 1
    for tool in ("apt-get", "terraform", "terragrunt", "zsh"):
        assert tool not in combine_commands, (
            f"the check named test installs {tool}, which only a slice needs"
        )


def test_the_slice_job_installs_zsh_before_running_make_coverage() -> None:
    """The suite's zsh end-to-end cases need `zsh` on PATH, and

    `ubuntu-latest`'s base image (`actions/runner-images`) does not ship it, so a run
    step naming zsh must appear in the shard job before the `make coverage` step, or the
    zsh-parametrized cases fail with a raw `FileNotFoundError`-shaped assertion instead
    of running for real.
    """
    steps = _job(_SHARD_JOB).get("steps", [])
    run_steps = [(index, step) for index, step in enumerate(steps) if "run" in step]

    zsh_install_indices = _zsh_install_step_indices(run_steps)
    assert zsh_install_indices, (
        f"expected a run step in the shard job whose command contains both "
        f"{_ZSH_INSTALL_COMMAND_MARKER!r} and {_ZSH_PACKAGE_MARKER!r} (actually "
        f"installing zsh, not merely mentioning it) so the suite's "
        f"zsh-parametrized cases have an interpreter to run against"
    )

    coverage_index = next(
        index for index, step in run_steps if step["run"] == _COVERAGE_COMMAND
    )
    assert zsh_install_indices[0] < coverage_index, (
        "the zsh install step must run before the make coverage step"
    )


# ---------------------------------------------------------------------------
# the data of the slices travels from the slices to the check named `test`
# ---------------------------------------------------------------------------


def _makefile_default_data_directory() -> str:
    return _make_default(_makefile_text(), "COVERAGE_DATA_DIR")


def _artifact_step(job: dict[str, Any], action: str) -> dict[str, Any]:
    matches = [
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith(f"actions/{action}-artifact@")
    ]
    assert len(matches) == 1, f"expected one {action}-artifact step, found {matches}"
    step: dict[str, Any] = matches[0]
    return step


def test_each_slice_uploads_the_folder_make_coverage_writes_or_fails() -> None:
    upload = _artifact_step(_job(_SHARD_JOB), "upload")

    assert upload["with"]["path"] == _makefile_default_data_directory()
    assert upload["with"]["if-no-files-found"] == "error"
    assert "if" not in upload, "the upload is skipped when a condition says so"


def test_a_slice_that_runs_again_replaces_the_artifact_it_uploaded_before() -> None:
    """`upload-artifact@v4` fails when the run already holds an artifact of the name, so
    a slice that runs again in the same run would fail at its upload without this."""
    upload = _artifact_step(_job(_SHARD_JOB), "upload")

    assert upload["with"].get("overwrite") is True


def test_the_check_named_test_downloads_every_upload_into_the_same_folder() -> None:
    upload = _artifact_step(_job(_SHARD_JOB), "upload")["with"]
    download = _artifact_step(_job(_COMBINE_JOB), "download")["with"]
    declared = _count_and_matrix_disagree(_load_workflow())
    assert declared is None
    matrix = _job(_SHARD_JOB)["strategy"]["matrix"][_SHARD_MATRIX_KEY]

    uploaded = [
        upload["name"].replace(f"${{{{ matrix.{_SHARD_MATRIX_KEY} }}}}", str(number))
        for number in matrix
    ]
    assert len(set(uploaded)) == len(matrix), "two slices upload under one name"
    assert all(fnmatch.fnmatchcase(name, download["pattern"]) for name in uploaded)
    assert download["path"] == upload["path"]
    assert "merge-multiple" not in download, (
        "merging puts every file in one folder, where one slice's data would "
        "overwrite another's without a word"
    )


# ---------------------------------------------------------------------------
# a step of several commands stops at the first that fails
# ---------------------------------------------------------------------------


def _commands_of(script: str) -> list[str]:
    logical = script.replace("\\\n", " ")
    return [
        line.strip()
        for line in logical.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def test_a_run_step_of_several_commands_starts_with_set_euo_pipefail() -> None:
    unguarded = [
        f"{job_name}: {step.get('name')}"
        for job_name, job in _jobs(_load_workflow()).items()
        for step in job.get("steps", [])
        if "run" in step
        and len(_commands_of(step["run"])) > 1
        and _commands_of(step["run"])[0] != "set -euo pipefail"
    ]

    assert unguarded == [], f"these steps run several commands unguarded: {unguarded}"


def test_zsh_install_step_indices_rejects_a_comment_only_mention() -> None:
    """A run step that merely mentions `zsh` in a comment installs nothing.

    A bare substring match on `zsh` alone would be satisfied by a comment or
    unrelated prose; `_zsh_install_step_indices` must require the install
    command shape (`apt-get install`) in the SAME run block, not just the
    package name.
    """
    run_steps = [
        (0, {"run": "# this job needs zsh eventually\necho hello"}),
        (1, {"run": "echo unrelated"}),
    ]

    assert _zsh_install_step_indices(run_steps) == []


def test_zsh_install_step_indices_accepts_a_real_install_command() -> None:
    """A run step whose command actually installs zsh via apt-get is detected."""
    run_steps = [
        (0, {"run": "echo unrelated"}),
        (
            1,
            {
                "run": "set -euo pipefail\nsudo apt-get update\nsudo apt-get install "
                "-y "
                "zsh"
            },
        ),
    ]

    assert _zsh_install_step_indices(run_steps) == [1]


def test_apt_get_package_name_extracts_the_trailing_token() -> None:
    """`_apt_get_package_name` reads the package that follows `-y`, verbatim."""
    assert _apt_get_package_name("sudo apt-get install -y zsh") == "zsh"


def test_apt_get_package_name_fails_fast_when_no_install_command_is_present() -> None:
    """A command text with no `apt-get install` shape raises, it does not guess."""
    with pytest.raises(AssertionError, match="apt-get install"):
        _apt_get_package_name("echo hello")


def test_makefile_test_row_linux_package_name_reads_apt_get_not_the_brew_one() -> None:
    """The Linux (`apt-get`) command is read even when the same row's macOS

    (`brew install`) command names a different-looking package immediately
    before it -- proving this reads the `apt-get` command specifically,
    rather than whichever `install <package>`-shaped text appears first in
    the row.
    """
    synthetic_makefile = (
        "TEST_INSTALL_HINT_zsh := brew install not-the-same-package (macOS) or "
        "sudo apt-get install -y zsh (Linux, WSL)\n"
        "help:\n"
        "\t@printf '  %-23s %s\\n' \"test\"                  "
        '"uv, zsh                                 uv: brew install uv   '
        'zsh: $(TEST_INSTALL_HINT_zsh)"\n'
    )

    assert _makefile_test_row_linux_package_name(synthetic_makefile) == "zsh"


def test_ci_zsh_install_step_package_matches_makefile_prerequisites_row() -> None:
    """AC-TEST-006: the CI install step and the host prerequisite docs cannot drift.

    Both halves are extracted independently -- the package name the
    workflow's `Install zsh` step actually installs, and the package name
    the Makefile's `test` PREREQUISITES row documents for a Linux host --
    and compared to each other. A future edit that installs a
    differently-named package in CI, or documents a different one for a
    developer's host, fails here instead of the two silently drifting apart.
    """
    ci_package = _ci_zsh_install_package_name(_load_workflow())
    docs_package = _makefile_test_row_linux_package_name(_makefile_text())

    assert ci_package == docs_package, (
        f"CI's 'Install zsh' step installs {ci_package!r}, but the Makefile's "
        f"'test' PREREQUISITES row documents installing {docs_package!r} on Linux; "
        f"these must name the same package so `make test`'s host prerequisite "
        f"documentation and CI's own install step cannot drift apart"
    )


def test_makefile_parsing_helpers_are_defined_once() -> None:
    """tests/conftest.py owns _makefile_text, _make_variable and _resolve_make_refs.

    This file and tests/test_makefile_contract.py both need identical
    Makefile-variable-resolution logic (AC-TEST-006's cross-check that the
    CI `Install zsh` step and the Makefile's PREREQUISITES row name the same
    package); carrying independent copies in each risked one drifting from
    the other while its sibling suite stayed green. This pins that conftest
    exposes all three helpers and that neither this file's nor
    tests/test_makefile_contract.py's own parsed source defines any of them
    locally, so a re-introduced duplicate fails this test instead of
    drifting unnoticed. Mirrors
    tests/test_render.py::test_shared_fixture_helpers_are_defined_once,
    which pins the same convention for _generated_dir/_example_root.
    """
    shared_helper_names = {"_makefile_text", "_make_variable", "_resolve_make_refs"}
    for name in shared_helper_names:
        assert hasattr(conftest, name), f"conftest must define {name}"

    this_file = Path(__file__)
    sibling_file = this_file.parent / "test_makefile_contract.py"
    for test_file in (this_file, sibling_file):
        source = test_file.read_text(encoding="utf-8")
        tree = ast.parse(source)
        local_helper_names = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name in shared_helper_names
        }
        assert local_helper_names == set(), (
            f"{test_file.name} must not locally define {local_helper_names}; "
            "import from conftest instead"
        )


# A `uv sync` or `uv run` given no `--locked` installs whatever the resolver picks that
# day, so a stale uv.lock would not fail the job. Every job here installs through a make
# target, which the Makefile locks (tests/test_project_config.py runs that for real); a
# command typed into a step needs the flag itself.
_UV_INSTALL_COMMAND = re.compile(r"(?<![\w.-])uv\s+(?:sync|run)\b[^\n]*")


def _unlocked_uv_commands(script: str) -> list[str]:
    """Each `uv sync` or `uv run` command in `script` that is not given `--locked`."""
    logical = script.replace("\\\n", " ")
    code = "\n".join(
        line for line in logical.splitlines() if not line.lstrip().startswith("#")
    )
    return [
        match.group(0).strip()
        for match in _UV_INSTALL_COMMAND.finditer(code)
        if "--locked" not in match.group(0)
    ]


@pytest.mark.parametrize("workflow", workflow_names())
def test_no_workflow_step_installs_with_uv_outside_the_lock(workflow: str) -> None:
    unlocked = [
        (job, command)
        for job, step in run_steps(workflow)
        for command in _unlocked_uv_commands(step["run"])
    ]
    assert unlocked == [], (
        f"{workflow} runs uv without --locked, so a stale uv.lock would be re-resolved "
        "instead of "
        f"refused: {unlocked}"
    )


@pytest.mark.parametrize(
    ("script", "found"),
    [
        ("uv sync --group dev", ["uv sync --group dev"]),
        ("uv run pytest", ["uv run pytest"]),
        ("/usr/local/bin/uv sync", ["uv sync"]),
        ("uv sync --locked --group dev", []),
        ("uv run --locked pytest", []),
        ("uv sync \\\n  --locked", []),
        ("make test", []),
        ("uvx ruff check .", []),
        ("# uv sync\nmake lint", []),
    ],
    ids=[
        "sync",
        "run",
        "path-to-uv",
        "sync-locked",
        "run-locked",
        "locked-on-the-next-line",
        "make-target",
        "uvx",
        "comment",
    ],
)
def test_the_scan_for_unlocked_uv_commands_reads_commands_and_nothing_else(
    script: str, found: list[str]
) -> None:
    assert _unlocked_uv_commands(script) == found


# Without an interpreter of its own, every `uv run` a job makes reads `.python-version`
# from the checkout, as it does on a developer's machine, and so does the action's cache
# key. A value named in the workflow would override the file, and a value equal to the
# file today is a second copy that differs from it after the next edit, so any value
# named here fails, equal or not. `tests/test_project_config.py` runs the same scan over
# the Makefile.


def _declared_interpreters(workflow: dict[str, Any]) -> list[str]:
    """Each place `workflow` names an interpreter for uv instead of leaving it to the
    file."""
    declared: list[str] = []

    def in_environment(scope: dict[str, Any], where: str) -> None:
        environment = scope.get("env") or {}
        if "UV_PYTHON" in environment:
            declared.append(f"{where}: env UV_PYTHON={environment['UV_PYTHON']}")

    in_environment(workflow, "the workflow")
    for job_name, job in _jobs(workflow).items():
        in_environment(job, f"job {job_name}")
        for step in job.get("steps", []):
            where = f"job {job_name}, step {step.get('name') or step.get('uses')}"
            in_environment(step, where)
            version = (step.get("with") or {}).get("python-version")
            if version is not None:
                declared.append(f"{where}: python-version {version}")
            declared += [
                f"{where}: {line}"
                for line in interpreter_selections(step.get("run", ""))
            ]
    return declared


@pytest.mark.parametrize("workflow", workflow_names())
def test_a_workflow_leaves_the_interpreter_to_the_python_version_file(
    workflow: str,
) -> None:
    requested = python_version_text().strip()
    declared = _declared_interpreters(load_workflow(workflow))
    assert declared == [], (
        f"{workflow} names an interpreter of its own while {PYTHON_VERSION_FILE} holds "
        f"{requested!r}, so the two can differ; remove it and let uv read the file:\n"
        + "\n".join(declared)
    )


def _workflow_of(
    *steps: dict[str, Any], env: dict[str, str] | None = None
) -> dict[str, Any]:
    return {
        "env": env,
        "jobs": {"test": {"runs-on": "ubuntu-latest", "steps": list(steps)}},
    }


@pytest.mark.parametrize(
    ("workflow", "named"),
    [
        pytest.param(
            _workflow_of(
                {"uses": "astral-sh/setup-uv@v5", "with": {"python-version": "3.13"}}
            ),
            "python-version 3.13",
            id="setup-uv-input",
        ),
        pytest.param(
            _workflow_of(env={"UV_PYTHON": "3.12"}), "UV_PYTHON=3.12", id="workflow-env"
        ),
        pytest.param(
            {"jobs": {"test": {"env": {"UV_PYTHON": "3.12"}, "steps": []}}},
            "job test: env UV_PYTHON=3.12",
            id="job-env",
        ),
        pytest.param(
            _workflow_of(
                {"name": "t", "env": {"UV_PYTHON": "3.12"}, "run": "make test"}
            ),
            "step t: env UV_PYTHON=3.12",
            id="step-env",
        ),
        pytest.param(
            _workflow_of({"name": "t", "run": "uv run --python 3.12 pytest"}),
            "uv run --python 3.12 pytest",
            id="run-flag",
        ),
    ],
)
def test_an_interpreter_named_in_a_workflow_is_reported(
    workflow: dict[str, Any], named: str
) -> None:
    declared = _declared_interpreters(workflow)
    assert len(declared) == 1 and named in declared[0], declared


def test_a_workflow_that_names_no_interpreter_reports_none() -> None:
    workflow = _workflow_of(
        {"uses": "astral-sh/setup-uv@v5", "with": {"enable-cache": True}},
        {"name": "dirs", "run": "mkdir -p build\nmake test"},
    )
    assert _declared_interpreters(workflow) == []
