"""`.github/workflows/integration.yml`: the profile build, and what the SSH engine job
still does.

The workflow holds two jobs that run on every pull request. `ssh-engine-integration`
exercises the SSH engine against an sshd container on the runner. `profile-build` builds
the CI profiles (`tests/test_ci_profiles.py`) into real containers on the runner's own
docker, and it is the only test of that path a pull request gets. These cases read the
YAML and run nothing, apart from the sign-in target the job's one sign-in step runs, and
they pin what makes the build a build of the repository's own targets:

- it is `make` and nothing else, in order: the install of the devcontainer CLI at the
  version the Makefile pins, the private files, the git sign-in, and then for each
  profile the build, the verification, the check and the removal, for the profile of
  this checkout, for a profile that selects some bundles and for a profile pinned to the
  oldest release the tool builds from;
- the git sign-in is made once. The target never replaces a credential file, so a second
  one would fail, and the credential a pinned build reads for origin is this machine's
  for the host of origin, which the one sign-in wrote, whichever profile asks;
- every step says `shell: bash`, no step sleeps, and the job has its own timeout, which
  is an integer and no particular number, and a read-only token;
- the token reaches `make` on standard input, from a step environment variable that
  holds the secret, and is on no command line, in no script and in no other place in the
  file;
- a command that names a profile can find it: `GD_PROFILES_DIR` is the folder under the
  checkout that holds `profiles/<name>/profile.json`;
- no workflow hides the refusal of a target that needs a profile behind `|| true`.
"""

from __future__ import annotations

import re
import subprocess
import uuid
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, TypeVar

import pytest
from acting_targets import ACTING_TARGETS
from devcontainer_config import ci_signin, repo
from devcontainer_config.profile_checks import git_usernames
from gd_kit.profile import Profile, load_profile
from gd_kit.profile.render_git import CREDENTIALS_PATH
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

# The target that installs the devcontainer CLI at the pinned version, and the other
# target of the build that names no profile.
CLI_INSTALL_TARGET = "devcontainer-cli"
NO_PROFILE_TARGETS = (CLI_INSTALL_TARGET, "init")

# The profiles the job builds, in the order it builds them: the profile of this
# checkout, a profile that selects some of the bundles, and a profile pinned to the
# oldest release the tool builds from. What each proves is
# `tests/test_ci_profiles.py`'s.
BUILT_PROFILES = ("ci-local", "ci-bundles", "ci-pinned")

# What the job runs for each profile, in this order, after the one sign-in.
PER_PROFILE_TARGETS = ("build", "verify-container", "check", "clean")

# The sign-in target, and the one line it is run on: the token comes from the step's
# environment variable by a here-string, which is the target's standard input.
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
    assert len(items) == 1, (
        f"{WORKFLOW} has {len(items)} of {what}, and the cases expect one"
    )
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


def _build_commands() -> list[MakeCommand]:
    return [command for command in make_commands(WORKFLOW) if command.job == BUILD_JOB]


def _commands_of(profile: str) -> list[MakeCommand]:
    """The make commands of the build job that name `profile`, in the order the job runs
    them."""
    return [c for c in _build_commands() if c.variables.get("PROFILE") == profile]


def _step_of(profile: str, target: str) -> Mapping[str, str]:
    """The one step of the build job that runs `target` for `profile`, as its text keys.

    A make step has `name`, `if`, `shell` and `run`, all text, which are the only keys
    read.
    """
    return _only(
        [
            step
            for step in _run_steps(BUILD_JOB)
            if any(
                command[0] == target and command[1].get("PROFILE") == profile
                for command in make_commands_in(step["run"])
            )
        ],
        f"the step of make {target} for {profile}",
    )


def test_the_integration_workflow_builds_the_ci_profiles_through_make_only() -> None:
    steps = _run_steps(BUILD_JOB)
    scripts = [_script(step) for step in steps]

    not_make = [
        script for script in scripts if _ONE_MAKE_COMMAND.fullmatch(script) is None
    ]
    assert not_make == [], f"every step of {BUILD_JOB} is one make command: {not_make}"
    build = _build_commands()
    assert [command.target for command in build] == [
        CLI_INSTALL_TARGET,
        "init",
        SIGN_IN_TARGET,
        *PER_PROFILE_TARGETS * len(BUILT_PROFILES),
    ]
    for command in build:
        assert ("PROFILE" in command.variables) == (
            command.target not in NO_PROFILE_TARGETS
        ), command.line


def test_job_builds_profiles_in_order_checkout_bundle_subset_pinned_release() -> None:
    named = [
        c.variables["PROFILE"] for c in _build_commands() if "PROFILE" in c.variables
    ]
    first_seen = [
        profile for index, profile in enumerate(named) if profile not in named[:index]
    ]

    assert first_seen == list(BUILT_PROFILES), f"{BUILD_JOB} names {named}"


@pytest.mark.parametrize("profile", BUILT_PROFILES)
def test_each_profile_is_built_verified_checked_and_removed_in_that_order(
    profile: str,
) -> None:
    commands = [c for c in _commands_of(profile) if c.target != SIGN_IN_TARGET]

    assert [command.target for command in commands] == list(PER_PROFILE_TARGETS)
    positions = [_build_commands().index(command) for command in commands]
    assert positions == list(range(positions[0], positions[0] + len(positions))), (
        f"the four steps of {profile} are not one after another"
    )


@pytest.mark.parametrize("profile", BUILT_PROFILES)
def test_each_build_and_removal_is_forced_and_each_removal_always_runs(
    profile: str,
) -> None:
    build = _step_of(profile, "build")
    clean = _step_of(profile, "clean")
    build_command = _only(
        make_commands_in(build["run"]), f"the command of the {profile} build"
    )
    clean_command = _only(
        make_commands_in(clean["run"]), f"the command of the {profile} removal"
    )

    assert build_command[1].get("FORCE") == "1"
    assert clean_command[1].get("FORCE") == "1"
    assert clean_command[1].get("CONFIRM") == "destroy"
    assert clean.get("if") == "always()", (
        f"the removal of {profile} does not always run"
    )
    assert "if" not in build, f"the build of {profile} is conditional"


def test_every_step_of_the_integration_workflow_runs_in_bash_and_none_sleeps() -> None:
    for job in _jobs():
        for step in _run_steps(job):
            assert step.get("shell") == "bash", (
                f"{job}: {step.get('name')} does not say shell: bash"
            )
            assert _SLEEP.search(step["run"]) is None, (
                f"{job}: {step.get('name')} sleeps"
            )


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
        [
            step
            for job in _jobs()
            for step in _run_steps(job)
            if SIGN_IN_TARGET in step["run"]
        ],
        "the sign-in step",
    )
    assert step.get("env") == {TOKEN_VARIABLE: TOKEN_SECRET}
    assert re.fullmatch(
        r"make "
        + SIGN_IN_TARGET
        + r" PROFILE=[a-z0-9-]+ <<< \"\$"
        + TOKEN_VARIABLE
        + r"\"",
        _script(step),
    ), _script(step)


def test_the_git_sign_in_is_made_once_for_the_first_profile_before_any_build() -> None:
    build = _build_commands()
    sign_in = _only(
        [c for c in build if c.target == SIGN_IN_TARGET], "sign-ins in the build job"
    )
    first_build = next(c for c in build if c.target == "build")

    assert [c for c in make_commands(WORKFLOW) if c.target == SIGN_IN_TARGET] == [
        sign_in
    ], f"{WORKFLOW} signs git in somewhere besides the build job, or more than once"
    assert build.index(sign_in) < build.index(first_build)
    assert sign_in.variables["PROFILE"] == BUILT_PROFILES[0]


def _git_stand_in(
    argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """`git config --global credential.helper store`, which succeeds and touches
    nothing."""
    return subprocess.CompletedProcess(list(argv), 0, "", "")


def _built_profile(name: str) -> Profile:
    path = (
        repo.find_root(Path(__file__).resolve().parent) / "tests/data/profiles" / name
    )
    assert (path / "profile.json").is_file(), f"{path / 'profile.json'} is not tracked"
    return load_profile(path / "profile.json")


def test_the_one_sign_in_serves_every_profile_and_a_second_one_would_be_refused(
    tmp_path: Path,
) -> None:
    """Why the job does not sign in again for the profiles it builds after the first.

    A pinned build clones origin with this machine's credential for it, and on the
    runner that is the file the sign-in wrote. The file names the accounts the first
    profile names, which are the accounts every profile the job builds names, so it
    holds a credential for each of them. The target never replaces a credential file, so
    a sign-in for a later profile fails.
    """
    token = uuid.uuid4().hex
    home = tmp_path / "home"
    home.mkdir()
    environment = {ci_signin.RUNNER_VARIABLE: ci_signin.RUNNER_VALUE}
    first, *later = BUILT_PROFILES
    signed = ci_signin.sign_in(
        _built_profile(first),
        token,
        home=home,
        environ=environment,
        runner=_git_stand_in,
    )
    credentials = home / CREDENTIALS_PATH
    written = credentials.read_bytes()

    for name in later:
        profile = _built_profile(name)
        assert set(git_usernames(profile)) <= set(signed.usernames), (
            f"{name} names an account the sign-in for {first} holds no credential for"
        )
        with pytest.raises(ci_signin.SignInError) as refused:
            ci_signin.sign_in(
                profile, token, home=home, environ=environment, runner=_git_stand_in
            )
        assert CREDENTIALS_PATH in str(refused.value)
        assert token not in str(refused.value)
        assert credentials.read_bytes() == written, (
            f"a sign-in for {name} changed the file"
        )


_CONTAINER_SH = repo.find_root(Path(__file__).resolve().parent) / (
    ".devcontainer/remote-docker/container.sh"
)


def _shell_function(name: str) -> str:
    """The body of the shell function `name` in container.sh."""
    found = re.search(
        rf"^{name}\(\) \{{\n(.*?)^\}}\n",
        _CONTAINER_SH.read_text(encoding="utf-8"),
        re.S | re.M,
    )
    assert found is not None, f"container.sh has no function {name}"
    return found.group(1)


def test_the_credential_a_pinned_clone_uses_is_asked_for_by_origin_url_alone() -> None:
    asked = _shell_function("rdc_git_credentials")
    wrapper = _shell_function("rdc_origin_credentials")

    assert "git credential fill" in asked
    assert "url=" in asked
    for text in (asked, wrapper):
        assert "PROFILE" not in text, (
            "the credential of origin does not depend on the profile"
        )
        assert "username=" not in text, "no account is asked for by name"


def test_no_script_holds_an_expression_and_the_token_is_used_only_as_stdin() -> None:
    for job in _jobs():
        for step in _run_steps(job):
            assert "${{" not in step["run"], (
                f"{job}: {step.get('name')} expands an expression"
            )
            for use in _TOKEN_USE.finditer(step["run"]):
                before = step["run"][: use.start()]
                assert before.endswith('<<< "'), (
                    f"{job}: {step.get('name')} uses the token"
                )


def _strings(
    node: object, path: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], str]]:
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
        (path, text)
        for path, text in _strings(load_workflow(WORKFLOW))
        if "secrets." in text
    ]

    (path, text) = _only(holding, "the places a secret is named")
    assert text == TOKEN_SECRET
    assert path[-2:] == ("env", TOKEN_VARIABLE)


# ---------------------------------------------------------------------------
# where a command finds its profile
# ---------------------------------------------------------------------------


def _step_environment(job: str, step: dict[str, Any]) -> dict[str, str]:
    """The environment a step runs with: the workflow's, the job's and the step's
    own."""
    environment: dict[str, str] = {}
    for source in (
        load_workflow(WORKFLOW).get("env"),
        _job(job).get("env"),
        step.get("env"),
    ):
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
                f"{job}: {step.get('name')} names a profile "
                f"and has no {PROFILES_VARIABLE}"
            )
    assert named, f"{WORKFLOW} names no profile"


def test_the_profiles_folder_the_workflow_names_is_where_the_profiles_are() -> None:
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


def test_the_ssh_job_removes_what_the_ci_ssh_profile_built_while_forwarding() -> None:
    names = _ssh_step_names()
    clean = _only(
        [
            step
            for step in _run_steps(SSH_JOB)
            if re.search(r"make clean\b", step["run"])
        ],
        "the removal step",
    )

    assert re.fullmatch(
        r"make clean PROFILE=[a-z0-9-]+ CONFIRM=destroy FORCE=1", _script(clean)
    )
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
def test_no_workflow_hides_the_refusal_of_a_target_that_needs_a_profile(
    workflow: str,
) -> None:
    acting = [
        command
        for command in make_commands(workflow)
        if command.target in ACTING_TARGETS
    ]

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
            "make build PROFILE=a FORCE=1",
            [("build", {"PROFILE": "a", "FORCE": "1"})],
            id="plain",
        ),
        pytest.param(
            "make clean \\\n  PROFILE=a\n",
            [("clean", {"PROFILE": "a"})],
            id="continuation",
        ),
        pytest.param(
            'out="$(make status ENGINE=ci)"',
            [("status", {"ENGINE": "ci"})],
            id="substitution",
        ),
        pytest.param(
            "make init\nmake check PROFILE=a",
            [("init", {}), ("check", {"PROFILE": "a"})],
            id="two",
        ),
        pytest.param(
            "make clean PROFILE=a || true", [("clean", {"PROFILE": "a"})], id="or-true"
        ),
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
