"""Contract tests for `.github/workflows/release.yml`.

The workflow is the only thing that turns a merge into a tag and a GitHub Release, so a change to it
that stops it running, gives it too little permission to write the tag, or loses the history the
version check reads would stop every later release without a failing build to say so. As in
`tests/test_ci_workflow.py`, each assertion indexes into the parsed YAML, so only a key GitHub
Actions itself would act on can satisfy it. The module the workflow runs is looked up on the
path the workflow sets, so a rename of the module or a wrong `PYTHONPATH` fails a test and not
the first release.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from devcontainer_config import repo

_WORKFLOW_RELATIVE = Path(".github") / "workflows" / "release.yml"


def _root() -> Path:
    return repo.find_root(Path(__file__).resolve().parent)


def _workflow() -> dict[str, Any]:
    parsed = yaml.safe_load((_root() / _WORKFLOW_RELATIVE).read_text(encoding="utf-8"))
    assert isinstance(parsed, dict), f"{_WORKFLOW_RELATIVE} is not a YAML mapping"
    return parsed


def _job() -> dict[str, Any]:
    return _workflow()["jobs"]["release"]


def _triggers() -> dict[str, Any]:
    # PyYAML reads the bare key `on` as the boolean True.
    workflow = _workflow()
    return workflow["on"] if "on" in workflow else workflow[True]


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


def test_every_run_step_declares_shell_bash() -> None:
    run_steps = [step for step in _job()["steps"] if "run" in step]
    assert run_steps, "the release job has no run step"
    assert all(step.get("shell") == "bash" for step in run_steps)


def test_the_job_makes_one_call_to_the_module_that_decides() -> None:
    run_steps = [step["run"] for step in _job()["steps"] if "run" in step]
    assert run_steps == ["python3 -m devcontainer_config.plugin_release"]


def test_the_path_the_job_sets_holds_the_module_the_job_runs() -> None:
    """A rename of the module, or a wrong PYTHONPATH, fails here and not on the first release."""
    (command,) = [step["run"] for step in _job()["steps"] if "run" in step]
    module = command.removeprefix("python3 -m ")
    scripts = _root() / _job()["env"]["PYTHONPATH"]
    assert (scripts / Path(*module.split(".")).with_suffix(".py")).is_file(), (
        f"{module} is not under PYTHONPATH {scripts}"
    )
