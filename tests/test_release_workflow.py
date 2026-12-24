"""Contract tests for `.github/workflows/release.yml`.

The workflow is the only thing that turns a merge into a tag and a GitHub Release, so a
change to it that stops it running, gives it too little permission to write the tag, or
loses the history the version check reads would stop every later release without a
failing build to say so. As in `tests/test_ci_workflow.py`, each assertion indexes into
the parsed YAML, so only a key GitHub Actions itself would act on can satisfy it. The
workflow runs one Makefile target, and a test finds that target in the Makefile, so a
rename of the target fails a test and not the first release.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml
from devcontainer_config import repo

_WORKFLOW_RELATIVE = Path(".github") / "workflows" / "release.yml"


def _root() -> Path:
    return repo.find_root(Path(__file__).resolve().parent)


def _workflow() -> dict[str | bool, Any]:
    parsed = yaml.safe_load((_root() / _WORKFLOW_RELATIVE).read_text(encoding="utf-8"))
    assert isinstance(parsed, dict), f"{_WORKFLOW_RELATIVE} is not a YAML mapping"
    return parsed


def _job() -> dict[str, Any]:
    job: dict[str, Any] = _workflow()["jobs"]["release"]
    return job


def _triggers() -> dict[str, Any]:
    # PyYAML reads the bare key `on` as the boolean True.
    workflow = _workflow()
    triggers: dict[str, Any] = workflow["on"] if "on" in workflow else workflow[True]
    return triggers


def test_a_push_to_main_runs_it_and_nothing_else_does() -> None:
    assert _triggers() == {"push": {"branches": ["main"]}}


def test_the_workflow_reads_by_default_and_only_the_release_job_writes() -> None:
    assert _workflow()["permissions"] == {"contents": "read"}
    assert _job()["permissions"] == {"contents": "write"}


def test_releases_run_one_at_a_time_and_none_is_cancelled() -> None:
    concurrency = _workflow()["concurrency"]
    assert concurrency["group"] == "release"
    assert concurrency["cancel-in-progress"] is False


def test_the_checkout_fetches_every_tag_the_version_check_compares_against() -> None:
    checkout = _job()["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["fetch-depth"] == 0


def test_gh_is_given_the_workflow_token_and_the_tag_a_committer() -> None:
    env = _job()["env"]
    assert env["GH_TOKEN"] == "${{ github.token }}"
    assert env["GIT_COMMITTER_NAME"] and env["GIT_COMMITTER_EMAIL"]


def test_the_job_makes_one_call_to_the_target_that_decides() -> None:
    run_steps = [step["run"] for step in _job()["steps"] if "run" in step]
    assert run_steps == ["make release"]


def test_the_release_step_names_its_shell_and_sets_no_python_path() -> None:
    """The Makefile owns the path, so a workflow copy of it could only drift from it."""
    (step,) = [step for step in _job()["steps"] if "run" in step]
    assert step["shell"] == "bash"
    assert "PYTHONPATH" not in _job()["env"]
    assert "PYTHONPATH" not in step.get("env", {})


def test_the_target_the_job_runs_is_a_make_target() -> None:
    """A rename of the target fails here and not on the first release."""
    (command,) = [step["run"] for step in _job()["steps"] if "run" in step]
    target = command.removeprefix("make ")
    makefile = (_root() / "Makefile").read_text(encoding="utf-8")
    assert re.search(rf"^{re.escape(target)}:", makefile, re.MULTILINE)
