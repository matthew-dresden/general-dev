"""Contract test: every `run` step of every workflow declares `shell: bash`.

The project standard is that a workflow step which runs shell code names its
shell and never relies on the runner's default, so the same flags (`-e`, and
`pipefail` with an explicit `bash`) apply on every runner. The test parses each
file under `.github/workflows` with `yaml.safe_load` and indexes into the result,
as `tests/test_ci_workflow.py` does, so only a step GitHub Actions itself would
run can satisfy it, and it reads the workflow files from the directory rather
than from a list, so a workflow added later is checked with no second edit.
"""

from __future__ import annotations

import pytest
from workflow_steps import WORKFLOWS_RELATIVE, run_steps, workflow_names, workflows_dir

# Read once, at collection time, from the directory as it exists on disk.
_WORKFLOW_NAMES: tuple[str, ...] = workflow_names()


def test_the_workflows_directory_holds_workflows() -> None:
    assert _WORKFLOW_NAMES, f"no workflow file found under {workflows_dir()}"


@pytest.mark.parametrize("name", _WORKFLOW_NAMES)
def test_every_run_step_declares_shell_bash(name: str) -> None:
    undeclared = [
        f"{job_name}: {step.get('name', step['run'])!r}"
        for job_name, step in run_steps(name)
        if step.get("shell") != "bash"
    ]
    assert not undeclared, (
        f"{WORKFLOWS_RELATIVE / name} has run steps without shell: bash: {undeclared}"
    )


@pytest.mark.parametrize("name", _WORKFLOW_NAMES)
def test_every_workflow_has_a_run_step_for_the_check_to_cover(name: str) -> None:
    """A workflow with no `run` step would pass the check above for no reason."""
    assert run_steps(name), f"{WORKFLOWS_RELATIVE / name} has no run step"
