"""Read the workflows under `.github/workflows` and run one step's script locally.

Shared by the tests that check a workflow file's structure and by the tests that
run a step's shell script against stub tools. A workflow is parsed with
`yaml.safe_load` and indexed into, as `tests/test_ci_workflow.py` does, so only a
step GitHub Actions itself would run is ever returned. A step's script is run the
way Actions runs `shell: bash`, as `bash --noprofile --norc -eo pipefail`, with a
`PATH` that holds only the stub tools a test wrote and the system directories, so
the script reaches no real cloud, container engine or network.

Like `tests/gitfixtures.py`, this is a sibling module under `tests/` that pytest's
prepend import mode makes importable by name.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml
from devcontainer_config import repo

WORKFLOWS_RELATIVE = Path(".github") / "workflows"

_SYSTEM_PATH = "/usr/bin:/bin"


def workflows_dir() -> Path:
    return repo.find_root(Path(__file__).resolve().parent) / WORKFLOWS_RELATIVE


def workflow_names() -> tuple[str, ...]:
    """The file name of every workflow, from the directory as it exists on disk."""
    return tuple(sorted(path.name for path in workflows_dir().glob("*.yml")))


def load_workflow(name: str) -> dict[str, Any]:
    parsed = yaml.safe_load((workflows_dir() / name).read_text(encoding="utf-8"))
    assert isinstance(parsed, dict), f"{WORKFLOWS_RELATIVE / name} is not a YAML mapping"
    return parsed


def run_steps(name: str) -> list[tuple[str, dict[str, Any]]]:
    """Every `(job, step)` pair of workflow `name` whose step has a `run` key."""
    return [
        (job_name, step)
        for job_name, job in (load_workflow(name).get("jobs") or {}).items()
        for step in job.get("steps") or []
        if "run" in step
    ]


def runs_on_pull_request(workflow: dict[Any, Any]) -> bool:
    """Whether `workflow` names the `pull_request` event among its triggers.

    PyYAML reads the bare key `on` as the boolean True, and a workflow may give its triggers as one
    event name, a list of names, or a mapping of names to their settings.
    """
    assert "on" in workflow or True in workflow, "the workflow has no `on` trigger"
    triggers = workflow["on"] if "on" in workflow else workflow[True]
    if isinstance(triggers, str):
        return triggers == "pull_request"
    return "pull_request" in triggers


def pull_request_job_names() -> tuple[str, ...]:
    """The check name of every job of every workflow that runs on `pull_request`.

    A job reports its `name`, or its id when it has none, which is the context a required status
    check is matched against.
    """
    names: list[str] = []
    for workflow_name in workflow_names():
        workflow = load_workflow(workflow_name)
        if runs_on_pull_request(workflow):
            names.extend(
                str(job.get("name", job_id)) for job_id, job in (workflow.get("jobs") or {}).items()
            )
    return tuple(sorted(names))


def step_named(workflow: str, step_name: str) -> dict[str, Any]:
    """The one step of `workflow` called `step_name`; a missing or repeated name is an error."""
    matches = [step for _job, step in run_steps(workflow) if step.get("name") == step_name]
    assert len(matches) == 1, f"{workflow} has {len(matches)} steps named {step_name!r}"
    return matches[0]


def write_stub(directory: Path, name: str, body: str) -> Path:
    """An executable bash script `directory/name`, for use as a stand-in tool."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def link_real_tool(directory: Path, name: str) -> bool:
    """Link the real `name` into the stub directory; False when this machine has none."""
    found = shutil.which(name)
    if found is None:
        return False
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).symlink_to(found)
    return True


def run_script(
    step: dict[str, Any],
    *,
    stubs: Path,
    home: Path,
    env: dict[str, str] | None = None,
    deadline_seconds: float = 30.0,
) -> subprocess.CompletedProcess[str]:
    """Run a step's script as Actions runs `shell: bash`, with `stubs` ahead of system tools."""
    assert step.get("shell") == "bash", f"step {step.get('name')!r} does not declare shell: bash"
    bash = shutil.which("bash")
    assert bash is not None, "bash is not on PATH"
    environment = {"PATH": f"{stubs}:{_SYSTEM_PATH}", "HOME": str(home)}
    environment.update(env or {})
    return subprocess.run(
        [bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        capture_output=True,
        text=True,
        env=environment,
        timeout=deadline_seconds,
        check=False,
    )
