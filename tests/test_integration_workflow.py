"""`.github/workflows/integration.yml`: the profile build, and what the SSH engine job still does.

The workflow holds two jobs that run on every pull request. `ssh-engine-integration` exercises the
SSH engine against an sshd container on the runner. `profile-build` builds a CI profile
(`tests/test_ci_profiles.py`) into a real container on the runner's own docker, and it is the only
test of that path a pull request gets. These cases read the YAML and run nothing, and they pin what
makes the build a build of the repository's own targets:

- it is `make` and nothing else, in order: the private files, the git sign-in, the build, the
  verification, the check and the removal. The one other command is the install of the devcontainer
  CLI the build asks for, which no make target provides;
- every step says `shell: bash`, no step sleeps, and the job has its own timeout and a read-only
  token;
- the token reaches `make` on standard input, from a step environment variable that holds the
  secret, and is on no command line, in no script and in no other place in the file;
- a command that names a profile can find it: `GD_PROFILES_DIR` is the folder under the checkout
  that holds `profiles/<name>/profile.json`;
- no workflow hides the refusal of a target that needs a profile behind `|| true`.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, TypeVar

import pytest
from acting_targets import ACTING_TARGETS
from devcontainer_config import repo
from workflow_steps import (
    MakeCommand,
    load_workflow,
    make_commands,
    make_commands_in,
    run_steps,
    workflow_names,
)

WORKFLOW = "integration.yml"
BUILD_JOB = "profile-build"
SSH_JOB = "ssh-engine-integration"

# The only command a build step may run that is not one make command: the devcontainer CLI the
# build's own error message tells a developer to install, which no make target installs.
CLI_INSTALL = "sudo npm install -g @devcontainers/cli"

# The sign-in target, and the one line it is run on: the token comes from the step's environment
# variable by a here-string, which is the target's standard input.
SIGN_IN_TARGET = "ci-git-credentials"
TOKEN_VARIABLE = "GITHUB_TOKEN"
TOKEN_SECRET = "${{ secrets.GITHUB_TOKEN }}"
PROFILES_VARIABLE = "GD_PROFILES_DIR"
PROFILES_FOLDER_EXPRESSION = "${{ github.workspace }}/tests/data"

_ONE_MAKE_COMMAND = re.compile(
    r"make [a-z][a-z0-9-]*(?: [A-Za-z_][A-Za-z0-9_]*=[^\s\"']+)*(?: <<< \"\$"
    + TOKEN_VARIABLE
    + r"\")?"
)
_SLEEP = re.compile(r"\bsleep\b")
_TOKEN_USE = re.compile(r"\$\{?" + TOKEN_VARIABLE + r"\}?")


_Item = TypeVar("_Item")


def _only(items: Sequence[_Item], what: str) -> _Item:
    """The one item of `items`; any other count fails naming what was looked for."""
    assert len(items) == 1, f"{WORKFLOW} has {len(items)} of {what}, and the cases expect one"
    return items[0]


def _jobs() -> dict[str, dict[str, Any]]:
    jobs: dict[str, dict[str, Any]] = load_workflow(WORKFLOW)["jobs"]
    return jobs


def _job(name: str) -> dict[str, Any]:
    jobs = _jobs()
    assert name in jobs, f"{WORKFLOW} has no job {name}; it has {sorted(jobs)}"
    return jobs[name]


def _steps(job: str) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = _job(job)["steps"]
    return steps


def _command_of(job: str, target: str) -> MakeCommand:
    """The one make command of `job` that runs `target`."""
    return _only(
        [c for c in make_commands(WORKFLOW) if c.job == job and c.target == target],
        f"make {target} in {job}",
    )


def _run_steps(job: str) -> list[dict[str, Any]]:
    return [step for step in _steps(job) if "run" in step]


def _script(step: dict[str, Any]) -> str:
    script: str = step["run"]
    return script.strip()


# ---------------------------------------------------------------------------
# the profile build: make only, in order
# ---------------------------------------------------------------------------


def test_the_integration_workflow_builds_the_ci_profile_through_make_only() -> None:
    steps = _run_steps(BUILD_JOB)
    scripts = [_script(step) for step in steps]

    not_make = [script for script in scripts if _ONE_MAKE_COMMAND.fullmatch(script) is None]
    assert not_make == [CLI_INSTALL], (
        f"every step of {BUILD_JOB} is one make command, bar the install of the CLI: {not_make}"
    )
    commands = make_commands(WORKFLOW)
    build = [command for command in commands if command.job == BUILD_JOB]
    assert [command.target for command in build] == [
        "init",
        SIGN_IN_TARGET,
        "build",
        "verify-container",
        "check",
        "clean",
    ]
    profiles = {command.variables["PROFILE"] for command in build if "PROFILE" in command.variables}
    assert len(profiles) == 1, f"{BUILD_JOB} builds more than one profile: {profiles}"
    for command in build:
        assert ("PROFILE" in command.variables) == (command.target != "init"), command.line


def test_the_build_and_the_removal_are_forced_and_the_removal_always_runs() -> None:
    build = _command_of(BUILD_JOB, "build")
    clean = _command_of(BUILD_JOB, "clean")

    assert build.variables.get("FORCE") == "1"
    assert clean.variables.get("FORCE") == "1"
    assert clean.variables.get("CONFIRM") == "destroy"
    step = _only(
        [step for step in _run_steps(BUILD_JOB) if "make clean" in step["run"]], "the removal step"
    )
    assert step.get("if") == "always()"


def test_every_step_of_the_integration_workflow_runs_in_bash_and_none_sleeps() -> None:
    for job in _jobs():
        for step in _run_steps(job):
            assert step.get("shell") == "bash", (
                f"{job}: {step.get('name')} does not say shell: bash"
            )
            assert _SLEEP.search(step["run"]) is None, f"{job}: {step.get('name')} sleeps"


def test_the_build_job_has_its_own_timeout_and_a_read_only_token() -> None:
    job = _job(BUILD_JOB)

    assert isinstance(job["timeout-minutes"], int)
    assert job["timeout-minutes"] > 0
    assert job["permissions"] == {"contents": "read"}


def test_the_checkout_is_the_first_step_of_the_build() -> None:
    first = _steps(BUILD_JOB)[0]

    assert str(first["uses"]).startswith("actions/checkout@")


# ---------------------------------------------------------------------------
# the token
# ---------------------------------------------------------------------------


def test_the_token_reaches_make_on_stdin_from_one_step_variable_only() -> None:
    step = _only(
        [step for job in _jobs() for step in _run_steps(job) if SIGN_IN_TARGET in step["run"]],
        "the sign-in step",
    )
    assert step.get("env") == {TOKEN_VARIABLE: TOKEN_SECRET}
    assert re.fullmatch(
        r"make " + SIGN_IN_TARGET + r" PROFILE=[a-z0-9-]+ <<< \"\$" + TOKEN_VARIABLE + r"\"",
        _script(step),
    ), _script(step)


def test_no_script_holds_an_expression_and_the_token_is_used_only_as_standard_input() -> None:
    for job in _jobs():
        for step in _run_steps(job):
            assert "${{" not in step["run"], f"{job}: {step.get('name')} expands an expression"
            for use in _TOKEN_USE.finditer(step["run"]):
                before = step["run"][: use.start()]
                assert before.endswith('<<< "'), f"{job}: {step.get('name')} uses the token"


def _strings(node: object, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], str]]:
    """Every string in a parsed workflow with the keys and indexes that lead to it."""
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _strings(value, (*path, str(key)))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _strings(value, (*path, str(index)))


def test_the_secret_appears_only_as_the_environment_of_the_sign_in_step() -> None:
    holding = [
        (path, text) for path, text in _strings(load_workflow(WORKFLOW)) if "secrets." in text
    ]

    (path, text) = _only(holding, "the places a secret is named")
    assert text == TOKEN_SECRET
    assert path[-2:] == ("env", TOKEN_VARIABLE)


# ---------------------------------------------------------------------------
# where a command finds its profile
# ---------------------------------------------------------------------------


def _step_environment(job: str, step: dict[str, Any]) -> dict[str, str]:
    """The environment a step runs with: the workflow's, the job's and the step's own."""
    environment: dict[str, str] = {}
    for source in (load_workflow(WORKFLOW).get("env"), _job(job).get("env"), step.get("env")):
        environment.update(source or {})
    return environment


def test_every_command_that_names_a_profile_can_find_it() -> None:
    named = 0
    for job in _jobs():
        for step in _run_steps(job):
            if "PROFILE=" not in step["run"]:
                continue
            named += 1
            environment = _step_environment(job, step)
            assert environment.get(PROFILES_VARIABLE) == PROFILES_FOLDER_EXPRESSION, (
                f"{job}: {step.get('name')} names a profile and has no {PROFILES_VARIABLE}"
            )
    assert named, f"{WORKFLOW} names no profile"


def test_the_profiles_folder_the_workflow_names_is_the_one_that_holds_the_profiles() -> None:
    root = repo.find_root(Path(__file__).resolve().parent)
    relative = PROFILES_FOLDER_EXPRESSION.removeprefix("${{ github.workspace }}/")

    profiles = sorted(path.name for path in (root / relative / "profiles").iterdir())

    assert profiles, f"{relative}/profiles holds no profile"
    for command in make_commands(WORKFLOW):
        if "PROFILE" in command.variables:
            assert command.variables["PROFILE"] in profiles


# ---------------------------------------------------------------------------
# the SSH engine job
# ---------------------------------------------------------------------------


def _ssh_step_names() -> list[str]:
    return [str(step.get("name", "")) for step in _steps(SSH_JOB)]


def test_the_ssh_job_removes_what_the_ci_ssh_profile_built_while_the_forward_is_open() -> None:
    names = _ssh_step_names()
    clean = _only(
        [step for step in _run_steps(SSH_JOB) if re.search(r"make clean\b", step["run"])],
        "the removal step",
    )

    assert re.fullmatch(r"make clean PROFILE=[a-z0-9-]+ CONFIRM=destroy FORCE=1", _script(clean))
    assert names.index("status on the empty engine") < names.index(clean["name"])
    assert names.index(clean["name"]) < names.index("connect-stop")


def test_the_ssh_job_still_lists_and_reports_status_with_no_profile_selected() -> None:
    environment = _step_environment(SSH_JOB, {})
    status = _command_of(SSH_JOB, "status")
    listing = _command_of(SSH_JOB, "list-containers")

    assert PROFILES_VARIABLE not in environment
    assert "PROFILE" not in status.variables
    assert "PROFILE" not in listing.variables


# ---------------------------------------------------------------------------
# no workflow hides a refusal
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("workflow", workflow_names())
def test_no_workflow_hides_the_refusal_of_a_target_that_needs_a_profile(workflow: str) -> None:
    acting = [command for command in make_commands(workflow) if command.target in ACTING_TARGETS]

    for command in acting:
        assert "PROFILE" in command.variables, f"{workflow}: {command.line.strip()}"
        assert "|| true" not in command.line, f"{workflow}: {command.line.strip()}"
        assert "|| :" not in command.line, f"{workflow}: {command.line.strip()}"


# ---------------------------------------------------------------------------
# the reader of make commands these cases rest on
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        pytest.param(
            "make build PROFILE=a FORCE=1", [("build", {"PROFILE": "a", "FORCE": "1"})], id="plain"
        ),
        pytest.param(
            "make clean \\\n  PROFILE=a\n", [("clean", {"PROFILE": "a"})], id="continuation"
        ),
        pytest.param(
            'out="$(make status ENGINE=ci)"', [("status", {"ENGINE": "ci"})], id="substitution"
        ),
        pytest.param(
            "make init\nmake check PROFILE=a", [("init", {}), ("check", {"PROFILE": "a"})], id="two"
        ),
        pytest.param("make clean PROFILE=a || true", [("clean", {"PROFILE": "a"})], id="or-true"),
        pytest.param(
            'make ci-git-credentials PROFILE=a <<< "$TOKEN"',
            [("ci-git-credentials", {"PROFILE": "a"})],
            id="here-string",
        ),
        pytest.param("echo no command here", [], id="none"),
    ],
)
def test_make_commands_reads_a_target_and_its_variables(
    script: str, expected: list[tuple[str, dict[str, str]]]
) -> None:
    assert [
        (target, variables) for target, variables, _line in make_commands_in(script)
    ] == expected


def test_the_workflow_files_are_found_and_every_run_step_is_read() -> None:
    assert WORKFLOW in workflow_names()
    assert run_steps(WORKFLOW)
