"""Contract tests for `.github/workflows/pr-title.yml`.

The main ruleset requires the status check this workflow reports, by the job's name, and
the release decides the next version from the titles it lets through. A change that
renamed the job, stopped it rerunning when only the title is edited, or put the title
into the shell command would either block every merge, let an unapproved title reach
main, or let a title run as code, with no failing build to say so. As in
`tests/test_release_workflow.py`, each assertion indexes into the parsed YAML, so only a
key GitHub Actions itself would act on can satisfy it.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml
from devcontainer_config import repo

_WORKFLOW_RELATIVE = Path(".github") / "workflows" / "pr-title.yml"

# The status check name the main ruleset requires; docs/skills.md documents the same
# name.
_CHECK = "pr-title"


def _root() -> Path:
    return repo.find_root(Path(__file__).resolve().parent)


def _workflow() -> dict[str | bool, Any]:
    parsed = yaml.safe_load((_root() / _WORKFLOW_RELATIVE).read_text(encoding="utf-8"))
    assert isinstance(parsed, dict), f"{_WORKFLOW_RELATIVE} is not a YAML mapping"
    return parsed


def _triggers() -> dict[str, Any]:
    # PyYAML reads the bare key `on` as the boolean True.
    workflow = _workflow()
    triggers: dict[str, Any] = workflow["on"] if "on" in workflow else workflow[True]
    return triggers


def _job() -> dict[str, Any]:
    jobs = _workflow()["jobs"]
    assert list(jobs) == [_CHECK]
    job: dict[str, Any] = jobs[_CHECK]
    return job


def _run_steps() -> list[str]:
    return [step["run"] for step in _job()["steps"] if "run" in step]


def test_every_pull_request_to_main_runs_it_including_a_title_only_edit() -> None:
    assert _triggers() == {
        "pull_request": {
            "branches": ["main"],
            "types": ["opened", "edited", "reopened", "synchronize"],
        }
    }


def test_the_job_reports_the_status_check_name_the_ruleset_requires() -> None:
    assert _job()["name"] == _CHECK


def test_the_documented_required_check_is_this_job() -> None:
    documented = (_root() / "docs" / "skills.md").read_text(encoding="utf-8")
    assert f"`{_CHECK}`" in documented


def test_the_workflow_only_reads_and_keeps_no_token_in_the_checkout() -> None:
    assert _workflow()["permissions"] == {"contents": "read"}
    checkout = _job()["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["persist-credentials"] is False


def test_the_title_reaches_the_check_through_the_environment_only() -> None:
    assert _job()["env"]["PR_TITLE"] == "${{ github.event.pull_request.title }}"
    (command,) = _run_steps()
    assert "${{" not in command
    assert command == "make pr-title"


def test_the_check_step_names_its_shell_and_the_job_sets_no_python_path() -> None:
    """The Makefile owns the path, so a workflow copy of it could only drift from it."""
    (step,) = [step for step in _job()["steps"] if "run" in step]
    assert step["shell"] == "bash"
    assert "PYTHONPATH" not in _job()["env"]
    assert "PYTHONPATH" not in step.get("env", {})


def test_the_target_the_job_runs_is_a_make_target() -> None:
    """A rename of the target fails here and not on a pull request."""
    (command,) = _run_steps()
    target = command.removeprefix("make ")
    makefile = (_root() / "Makefile").read_text(encoding="utf-8")
    assert re.search(rf"^{re.escape(target)}:", makefile, re.MULTILINE)
