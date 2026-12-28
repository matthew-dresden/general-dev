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

import re
import shutil
import subprocess
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from devcontainer_config import repo
from devcontainer_config.hostprobe import read_positive_seconds

WORKFLOWS_RELATIVE = Path(".github") / "workflows"

_SYSTEM_PATH = "/usr/bin:/bin"

# The variable and the default bounding every step script this module runs for the
# suites that exercise a workflow's `run` step.
_TIMEOUT_ENV_VAR = "WORKFLOW_STEP_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0


def workflows_dir() -> Path:
    return repo.find_root(Path(__file__).resolve().parent) / WORKFLOWS_RELATIVE


def workflow_names() -> tuple[str, ...]:
    """The file name of every workflow, from the directory as it exists on disk."""
    return tuple(sorted(path.name for path in workflows_dir().glob("*.yml")))


def load_workflow(name: str) -> dict[str, Any]:
    parsed = yaml.safe_load((workflows_dir() / name).read_text(encoding="utf-8"))
    assert isinstance(parsed, dict), (
        f"{WORKFLOWS_RELATIVE / name} is not a YAML mapping"
    )
    return parsed


def run_steps(name: str) -> list[tuple[str, dict[str, Any]]]:
    """Every `(job, step)` pair of workflow `name` whose step has a `run` key."""
    return [
        (job_name, step)
        for job_name, job in (load_workflow(name).get("jobs") or {}).items()
        for step in job.get("steps") or []
        if "run" in step
    ]


@dataclass(frozen=True)
class MakeCommand:
    """One `make <target> NAME=value ...` found in a step's script.

    `line` is the whole logical line the command sits on, with a backslash continuation
    joined, so a test can see what follows it, such as `|| true`.
    """

    job: str
    step: str
    target: str
    variables: Mapping[str, str]
    line: str


# `make`, a target, and the `NAME=value` words that follow it. The value stops at the
# characters that end a word in a script (a quote, a closing parenthesis, a pipe, a
# redirection), so a command inside `$(...)` or `if ... ; then` reads the same as one on
# a line of its own.
_MAKE_COMMAND = re.compile(
    r"\bmake[ \t]+(?P<target>[a-z][a-z0-9-]*)"
    r"(?P<rest>(?:[ \t]+[A-Za-z_][A-Za-z0-9_]*=[^\s)\"';|&<>]+)*)"
)
_VARIABLE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=([^\s)\"';|&<>]+)")


def logical_lines(script: str) -> list[str]:
    """The lines of `script` with each backslash continuation joined into one."""
    return re.sub(r"\\\n[ \t]*", " ", script).splitlines()


def make_commands_in(script: str) -> list[tuple[str, dict[str, str], str]]:
    """Every `(target, variables, line)` of the make commands in `script`, in order."""
    found: list[tuple[str, dict[str, str], str]] = []
    for line in logical_lines(script):
        for match in _MAKE_COMMAND.finditer(line):
            variables = dict(_VARIABLE.findall(match.group("rest")))
            found.append((match.group("target"), variables, line))
    return found


def make_commands(workflow: str) -> list[MakeCommand]:
    """Every make command in every `run` step of `workflow`, in job and step order."""
    return [
        MakeCommand(job, str(step.get("name", "")), target, variables, line)
        for job, step in run_steps(workflow)
        for target, variables, line in make_commands_in(step["run"])
    ]


def runs_on_pull_request(workflow: dict[Any, Any]) -> bool:
    """Whether `workflow` names the `pull_request` event among its triggers.

    PyYAML reads the bare key `on` as the boolean True, and a workflow may give its
    triggers as one event name, a list of names, or a mapping of names to their
    settings.
    """
    assert "on" in workflow or True in workflow, "the workflow has no `on` trigger"
    triggers = workflow["on"] if "on" in workflow else workflow[True]
    if isinstance(triggers, str):
        return triggers == "pull_request"
    return "pull_request" in triggers


@dataclass(frozen=True)
class WorkflowJob:
    """One job of a workflow: the check name it reports and the jobs it needs.

    A job reports its `name`, or its id when it has none, which is the context a
    required status check is matched against. `needs` holds job ids of the same
    workflow, which is all a workflow can name.
    """

    workflow: str
    job_id: str
    check_name: str
    needs: tuple[str, ...]


def jobs_of(workflow_name: str, workflow: Mapping[Any, Any]) -> list[WorkflowJob]:
    """The jobs of `workflow`, a parsed workflow of the file called `workflow_name`."""
    jobs: list[WorkflowJob] = []
    for job_id, job in (workflow.get("jobs") or {}).items():
        needs = job.get("needs", [])
        jobs.append(
            WorkflowJob(
                workflow_name,
                str(job_id),
                str(job.get("name", job_id)),
                (needs,) if isinstance(needs, str) else tuple(needs),
            )
        )
    return jobs


def pull_request_jobs() -> tuple[WorkflowJob, ...]:
    """Every job of every workflow that runs on `pull_request`."""
    found: list[WorkflowJob] = []
    for workflow_name in workflow_names():
        workflow = load_workflow(workflow_name)
        if runs_on_pull_request(workflow):
            found.extend(jobs_of(workflow_name, workflow))
    return tuple(found)


def pull_request_job_names() -> tuple[str, ...]:
    """The check name of every job of every workflow that runs on `pull_request`."""
    return tuple(sorted(job.check_name for job in pull_request_jobs()))


def ungated_job_names(
    jobs: Iterable[WorkflowJob], required: Collection[str]
) -> list[str]:
    """The check name of each job that no required check gates.

    A job is gated when its check name is required, or when a gated job needs it,
    directly or through other jobs: a required job that needs a job fails when that job
    fails, so the job cannot let a red result merge. A job that is neither is the one a
    red result could pass.
    """
    listed = list(jobs)
    by_key = {(job.workflow, job.job_id): job for job in listed}
    gated = {key for key, job in by_key.items() if job.check_name in required}
    pending = list(gated)
    while pending:
        workflow, job_id = pending.pop()
        for needed in by_key[(workflow, job_id)].needs:
            key = (workflow, needed)
            if key in by_key and key not in gated:
                gated.add(key)
                pending.append(key)
    return sorted(
        job.check_name for job in listed if (job.workflow, job.job_id) not in gated
    )


def job_names_nothing_needs(jobs: Iterable[WorkflowJob]) -> list[str]:
    """The check name of each job that no job of its workflow needs."""
    listed = list(jobs)
    needed = {(job.workflow, name) for job in listed for name in job.needs}
    return sorted(
        job.check_name for job in listed if (job.workflow, job.job_id) not in needed
    )


def step_named(workflow: str, step_name: str) -> dict[str, Any]:
    """The one step of `workflow` called `step_name`; a missing or repeated name is an
    error."""
    matches = [
        step for _job, step in run_steps(workflow) if step.get("name") == step_name
    ]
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
    """Link the real `name` into the stub directory; False when this machine has
    none."""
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
    deadline_seconds: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a step's script as Actions runs `shell: bash`, with `stubs` ahead of system
    tools, bounded by a deadline read from `WORKFLOW_STEP_TEST_TIMEOUT_SECONDS`.

    `deadline_seconds` gives the caller's own, read from its environment variable, for
    a step that runs a real tool and needs longer than a step against stubs."""
    assert step.get("shell") == "bash", (
        f"step {step.get('name')!r} does not declare shell: bash"
    )
    bash = shutil.which("bash")
    assert bash is not None, "bash is not on PATH"
    environment = {"PATH": f"{stubs}:{_SYSTEM_PATH}", "HOME": str(home)}
    environment.update(env or {})
    deadline = deadline_seconds
    if deadline is None:
        deadline = read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    return subprocess.run(
        [bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        capture_output=True,
        text=True,
        env=environment,
        timeout=deadline,
        check=False,
    )
