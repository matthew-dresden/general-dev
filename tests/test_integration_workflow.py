"""`.github/workflows/integration.yml`: the profile build, and the build of `ci-ssh` on
the SSH engine.

The workflow holds two jobs that run on every pull request. `ssh-engine-integration`
exercises the SSH engine against an sshd container on the runner, and builds, verifies,
checks and removes the `ci-ssh` profile on it. `profile-build` builds the CI profiles
(`tests/test_ci_profiles.py`) into real containers on the runner's own docker, and it is
the only test of that path on the local engine a pull request gets. These cases read the
YAML and run nothing, apart from the sign-in target the one sign-in step of a job runs
and the step that looks for what the SSH job's removal left, which runs against a
stand-in `make` and against what the real removal printed over a stand-in docker, and
they pin what makes the build a build of the repository's own targets:

- it is `make` and nothing else, in order: the install of the devcontainer CLI at the
  version the Makefile pins, the private files, the git sign-in, and then for each
  profile the build, the verification, the check and the removal, for the profile of
  this checkout, for a profile that selects some bundles and for a profile pinned to the
  first release whose Python feature names a line the feature verifies;
- the git sign-in is made once in a job. The target never replaces a credential file, so
  a second one would fail, and the credential a pinned build reads for origin is this
  machine's for the host of origin, which the one sign-in wrote, whichever profile asks.
  A job runs on a machine of its own, so each job signs in once;
- both jobs check out the head branch of the pull request from the repository it is in,
  each for a reason of its own: the guard of the local build reports a detached merge
  commit as unpushed work, and the build on the SSH engine clones origin, which holds a
  merge commit only as a pull ref;
- the SSH job prepares the build, then builds, verifies, checks and removes `ci-ssh`
  with the forward open, names no image and sets no variable that a step does not need,
  runs its removals even when a step failed, and fails when a step failed. Its last step
  removes again and fails unless there was nothing left to remove, which is how a
  leftover container or volume fails the job. The removal says so only when it removed
  no container and no volume, whichever of them the engine held;
- every step says `shell: bash`, no step sleeps, and each job has its own timeout, an
  integer in the job's own key and nowhere else, and a read-only token. The SSH job's is
  more than the bound of a lifecycle probe, since an image build does not fit in that;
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
from collections.abc import Callable, Iterator, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

import pytest
from acting_targets import ACTING_TARGETS
from build_support import Build, engine_changes
from devcontainer_config import ci_signin, repo
from devcontainer_config.profile_checks import git_usernames
from gd_kit.profile import Profile, load_profile
from gd_kit.profile.render_git import CREDENTIALS_PATH
from markdown_blocks import collapse
from test_container_lifecycle import a_container, orphan_volumes
from workflow_steps import (
    MakeCommand,
    load_workflow,
    make_commands,
    make_commands_in,
    run_script,
    run_steps,
    workflow_names,
    write_stub,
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
# first release whose Python feature names a line the feature verifies. What each
# proves is `tests/test_ci_profiles.py`'s.
BUILT_PROFILES = ("ci-local", "ci-bundles", "ci-pinned")

# What the job runs for each profile, in this order, after the one sign-in.
PER_PROFILE_TARGETS = ("build", "verify-container", "check", "clean")

# The sign-in target, and the one line it is run on: the token comes from the step's
# environment variable by a here-string, which is the target's standard input.
SIGN_IN_TARGET = "ci-git-credentials"
CREDENTIAL_VARIABLE = "GITHUB_TOKEN"
CREDENTIAL_EXPRESSION = "${{ secrets.GITHUB_TOKEN }}"
PROFILES_VARIABLE = "GD_PROFILES_DIR"
PROFILES_FOLDER_EXPRESSION = "${{ github.workspace }}/tests/data"

# The profile the SSH job builds, on the engine its sshd container stands in for.
SSH_PROFILE = "ci-ssh"

# Each job runs on a machine of its own, so each signs git in once, for the first
# profile it builds, and checks out the head branch of the pull request from the
# repository it is in: a build clones origin, and the merge commit that the action
# checks out by default is on origin only as a pull ref.
SIGNING_JOBS = ((BUILD_JOB, BUILT_PROFILES[0]), (SSH_JOB, SSH_PROFILE))
CHECKOUT_INPUTS = {
    "ref": "${{ github.head_ref }}",
    "repository": "${{ github.event.pull_request.head.repo.full_name }}",
}

# The forward is open from the step that reads the empty engine to the step that stops
# it, and what the SSH job does for the profile is between them, in this order: what the
# build needs, the build, the verification, the check, the removal, and the removal once
# more, which is the look at what the first one left.
SSH_FORWARD_OPEN_AFTER = "status on the empty engine"
SSH_FORWARD_CLOSED_BY = "connect-stop"
SSH_PROFILE_TARGETS = (
    CLI_INSTALL_TARGET,
    "init",
    SIGN_IN_TARGET,
    "build",
    "verify-container",
    "check",
    "clean",
    "clean",
)

# What each of those steps needs and no more, by the target it runs: the variables of
# its make command and the variables its environment adds to the one every step of the
# job has, which is the job's own. Nothing else is set for a step, so no step can carry
# a value, an image tag included, that these do not name. The job itself sets nothing:
# the local row of `make list-containers` follows the runner's active docker context,
# which is exactly what a host that sets nothing should resolve to.
SSH_JOB_ENVIRONMENT: dict[str, str] = {}
_PROFILE_ARGUMENT = {"PROFILE": SSH_PROFILE}
_PROFILE_FOLDER = {PROFILES_VARIABLE: PROFILES_FOLDER_EXPRESSION}
SSH_STEP_NEEDS: dict[str, tuple[dict[str, str], dict[str, str]]] = {
    CLI_INSTALL_TARGET: ({}, {}),
    "init": ({}, {}),
    SIGN_IN_TARGET: (
        _PROFILE_ARGUMENT,
        {**_PROFILE_FOLDER, CREDENTIAL_VARIABLE: CREDENTIAL_EXPRESSION},
    ),
    "build": ({**_PROFILE_ARGUMENT, "ALLOW_UNSAVED": "1"}, _PROFILE_FOLDER),
    "verify-container": (_PROFILE_ARGUMENT, _PROFILE_FOLDER),
    "check": (_PROFILE_ARGUMENT, _PROFILE_FOLDER),
    "clean": (
        {**_PROFILE_ARGUMENT, "CONFIRM": "destroy", "ALLOW_UNPUSHED": "1"},
        _PROFILE_FOLDER,
    ),
}

# The bound the SSH job had while it only probed the engine's lifecycle. An image build
# does not fit in it.
LIFECYCLE_PROBE_MINUTES = 10

# The line the removal prints when it found no container and no volume of the profile
# to remove, which the last step of the SSH job reads.
NOTHING_LEFT = "nothing left to remove"

_ONE_MAKE_COMMAND = re.compile(
    r"make [a-z][a-z0-9-]*(?: [A-Za-z_][A-Za-z0-9_]*=[^\s\"']+)*(?: <<< \"\$"
    + CREDENTIAL_VARIABLE
    + r"\")?"
)
_SLEEP = re.compile(r"\bsleep\b")
_TOKEN_USE = re.compile(r"\$\{?" + CREDENTIAL_VARIABLE + r"\}?")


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

    # The one exempt step repairs the disposable runner, and builds nothing:
    # the hosted runner image's docker configuration names a context that does
    # not resolve, and the anchor ahead of the first make step is what lets
    # every later make command reach docker at all.
    not_make = [
        script
        for script in scripts
        if script != _RUNNER_CONTEXT_ANCHOR
        and _ONE_MAKE_COMMAND.fullmatch(script) is None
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

    assert build_command[1].get("ALLOW_UNSAVED") == "1"
    assert "ALLOW_UNPUSHED" not in build_command[1], (
        "the build carries the override an unsaved profile needs, and not the "
        "destructive one"
    )
    assert clean_command[1].get("ALLOW_UNPUSHED") == "1"
    assert "ALLOW_UNSAVED" not in clean_command[1], (
        "the removal carries the override its guard reads, and not the build's"
    )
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


# The hosted runner image's docker configuration names a context that does not
# resolve: general-dev run 52091618495 shows docker itself answering
# `local (context orbstack)` and failing with `context "orbstack": context not
# found` for the context `docker context show` names active. No variable of
# this repository sets that name: the workflows pin no LOCAL_DOCKER_CONTEXT,
# and the dynamic resolution faithfully reports the runner's own active
# context, which is the one that is broken. Every plain docker call and every
# local-engine target fails before any make step can work, so each job anchors
# the disposable runner to docker's built-in default context -- present in
# every docker installation, no provider's name -- ahead of its first make
# step. The anchor repairs the runner only; the repository stays
# provider-free and the resolution stays dynamic.
_RUNNER_CONTEXT_ANCHOR = "docker context use default"


@pytest.mark.parametrize("job", [BUILD_JOB, SSH_JOB])
def test_every_job_anchors_the_runners_docker_context_before_its_first_make(
    job: str,
) -> None:
    make_positions = [
        position
        for position, step in enumerate(_run_steps(job))
        if "make " in _script(step)
    ]
    assert make_positions, f"{job} runs no make step"
    ahead = [_script(step) for step in _run_steps(job)[: make_positions[0]]]
    assert _RUNNER_CONTEXT_ANCHOR in ahead, (
        f"{job}: no step runs `{_RUNNER_CONTEXT_ANCHOR}` ahead of its first make "
        "step; the hosted runner image's docker configuration names a context "
        "that does not resolve, so every plain docker call fails before any "
        "target runs"
    )


def test_the_build_job_has_its_own_timeout_and_a_read_only_token() -> None:
    job = _job(BUILD_JOB)

    assert isinstance(job["timeout-minutes"], int)
    assert job["timeout-minutes"] > 0
    assert job["permissions"] == {"contents": "read"}


@pytest.mark.parametrize("job", [BUILD_JOB, SSH_JOB])
def test_the_checkout_is_the_first_step_and_takes_the_head_branch_of_the_pull_request(
    job: str,
) -> None:
    first = _steps(job)[0]

    assert str(first["uses"]).startswith("actions/checkout@")
    assert first.get("with") == CHECKOUT_INPUTS, (
        f"the checkout of {job} does not name the head branch of the pull request and "
        "the repository it is in"
    )


def test_the_ssh_job_has_one_timeout_that_an_image_build_fits_in() -> None:
    job = _job(SSH_JOB)

    assert isinstance(job["timeout-minutes"], int)
    assert job["timeout-minutes"] > LIFECYCLE_PROBE_MINUTES, (
        f"{SSH_JOB} builds an image, and {LIFECYCLE_PROBE_MINUTES} minutes is the "
        "bound of a lifecycle probe"
    )
    assert [
        step.get("name") for step in _steps(SSH_JOB) if "timeout-minutes" in step
    ] == [], "the job's own key is the one place that bounds it"


# ---------------------------------------------------------------------------
# the token
# ---------------------------------------------------------------------------


def _sign_in_step(job: str) -> dict[str, Any]:
    return _only(
        [step for step in _run_steps(job) if SIGN_IN_TARGET in step["run"]],
        f"the sign-in step of {job}",
    )


@pytest.mark.parametrize("job", [name for name, _ in SIGNING_JOBS])
def test_the_token_reaches_make_on_stdin_from_one_step_variable_only(job: str) -> None:
    step = _sign_in_step(job)
    workflow = load_workflow(WORKFLOW)

    assert step["env"][CREDENTIAL_VARIABLE] == CREDENTIAL_EXPRESSION
    assert set(step["env"]) <= {CREDENTIAL_VARIABLE, PROFILES_VARIABLE}, (
        "the step holds the token and the folder of the profile, and nothing else"
    )
    assert re.fullmatch(
        r"make "
        + SIGN_IN_TARGET
        + r" PROFILE=[a-z0-9-]+ <<< \"\$"
        + CREDENTIAL_VARIABLE
        + r"\"",
        _script(step),
    ), _script(step)
    assert _job(job).get("permissions", workflow.get("permissions")) == {
        "contents": "read"
    }, f"the token of {job} reads the repository and nothing else"


@pytest.mark.parametrize(("job", "profile"), SIGNING_JOBS)
def test_the_git_sign_in_is_made_once_in_a_job_for_its_first_profile_before_any_build(
    job: str, profile: str
) -> None:
    commands = [c for c in make_commands(WORKFLOW) if c.job == job]
    sign_in = _only(
        [c for c in commands if c.target == SIGN_IN_TARGET], f"sign-ins in {job}"
    )
    first_build = next(c for c in commands if c.target == "build")

    assert commands.index(sign_in) < commands.index(first_build)
    assert sign_in.variables["PROFILE"] == profile
    assert sorted(
        {c.job for c in make_commands(WORKFLOW) if c.target == SIGN_IN_TARGET}
    ) == sorted(name for name, _ in SIGNING_JOBS), (
        f"{WORKFLOW} signs git in in a job that builds nothing, or not in one that does"
    )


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


def test_the_secret_appears_only_as_the_environment_of_each_jobs_sign_in_step() -> None:
    holding = [
        (path, text)
        for path, text in _strings(load_workflow(WORKFLOW))
        if "secrets." in text
    ]

    assert sorted(path[1] for path, _ in holding) == sorted(
        job for job, _ in SIGNING_JOBS
    ), "a secret is named in a place that is not the sign-in of a job, or not in one"
    for path, text in holding:
        job, step = path[1], _steps(path[1])[int(path[3])]
        assert path[:4:2] == ("jobs", "steps")
        assert text == CREDENTIAL_EXPRESSION
        assert path[-2:] == ("env", CREDENTIAL_VARIABLE)
        assert step == _sign_in_step(job)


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


_IMAGE_REFERENCE = re.compile(r"[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9_][A-Za-z0-9_.-]*")
# The name of a variable a script sets, on a command (`BASE=value make ...`) as much as
# of its own.
_ASSIGNMENT = re.compile(r"(?:^|[\s(])([A-Za-z_][A-Za-z0-9_]*)=", re.MULTILINE)


def _ssh_sequence() -> list[tuple[str, dict[str, str], dict[str, Any]]]:
    """What the SSH job does for the profile while the forward is open: the one make
    command of each step between the two that bound it, and the step, in order."""
    steps = _steps(SSH_JOB)
    names = [str(step.get("name", "")) for step in steps]
    for name in (SSH_FORWARD_OPEN_AFTER, SSH_FORWARD_CLOSED_BY):
        assert name in names, f"{SSH_JOB} has no step {name!r}"
    between = steps[
        names.index(SSH_FORWARD_OPEN_AFTER) + 1 : names.index(SSH_FORWARD_CLOSED_BY)
    ]
    sequence = []
    for step in between:
        assert "run" in step, f"{SSH_JOB}: {step.get('name')} runs no command"
        target, variables, _line = _only(
            make_commands_in(step["run"]), f"make commands in {step.get('name')!r}"
        )
        sequence.append((target, variables, step))
    assert [target for target, _, _ in sequence] == list(SSH_PROFILE_TARGETS), (
        f"{SSH_JOB} does not prepare, build, verify, check and remove {SSH_PROFILE} "
        f"in that order between {SSH_FORWARD_OPEN_AFTER!r} and "
        f"{SSH_FORWARD_CLOSED_BY!r}"
    )
    return sequence


def test_the_ssh_job_runs_every_step_of_the_ci_ssh_profile_for_that_profile() -> None:
    for target, variables, _step in _ssh_sequence():
        assert ("PROFILE" in variables) == (target not in NO_PROFILE_TARGETS), target
        assert variables.get("PROFILE", SSH_PROFILE) == SSH_PROFILE, target


def test_every_step_of_the_ssh_profile_but_the_last_is_one_make_command() -> None:
    *steps, _last = [step for _target, _variables, step in _ssh_sequence()]

    not_make = [
        _script(step)
        for step in steps
        if _ONE_MAKE_COMMAND.fullmatch(_script(step)) is None
    ]
    assert not_make == [], f"every step of the profile in {SSH_JOB} is one make command"


def test_the_ssh_build_carries_its_own_override_and_removals_always_run() -> None:
    sequence = _ssh_sequence()

    for target, variables, step in sequence:
        assert "continue-on-error" not in step, step["name"]
        if target == "clean":
            assert variables.get("ALLOW_UNPUSHED") == "1"
            assert variables.get("CONFIRM") == "destroy"
            assert step.get("if") == "always()", (
                f"{step['name']} does not run when an earlier step failed"
            )
        else:
            assert "if" not in step, (
                f"{step['name']} is conditional, so the job could pass without it"
            )
    build = next(variables for target, variables, _ in sequence if target == "build")
    assert build.get("ALLOW_UNSAVED") == "1"
    assert "ALLOW_UNPUSHED" not in build, (
        "the build carries the override an unsaved profile needs, and not the "
        "destructive one"
    )
    assert [
        step.get("name") for step in _steps(SSH_JOB) if "continue-on-error" in step
    ] == []


def test_no_step_of_the_ssh_profile_names_an_image() -> None:
    for _target, _variables, step in _ssh_sequence():
        words = step["run"].split()
        assert "docker" not in words, step["name"]
        assert [w for w in words if _IMAGE_REFERENCE.fullmatch(w)] == [], step["name"]


def test_each_step_of_the_ssh_profile_holds_exactly_the_variables_it_needs() -> None:
    for target, variables, step in _ssh_sequence():
        make_variables, step_environment = SSH_STEP_NEEDS[target]
        name = step["name"]

        assert variables == make_variables, f"{name}: the variables of its command"
        assert _step_environment(SSH_JOB, step) == {
            **SSH_JOB_ENVIRONMENT,
            **step_environment,
        }, f"{name}: the workflow's, the job's and the step's environment"
        assert set(_ASSIGNMENT.findall(step["run"])) <= {*make_variables, "out"}, (
            f"{name} assigns a variable that its command does not take"
        )


# A stand-in `make` that prints what a removal printed on each stream, exits as it did,
# and keeps what it was asked.
_MAKE_STUB = """\
echo "make $*" >> "$STUB_LOG"
cat "$STUB_OUTPUT"
cat "$STUB_ERRORS" >&2
exit "${STUB_STATUS:-0}"
"""


def _run_last_ssh_step(
    tmp_path: Path, *, stdout: str, stderr: str = "", status: int = 0
) -> subprocess.CompletedProcess[str]:
    """The last step of the SSH job, run as Actions runs it over a `make` that prints
    `stdout` and `stderr` and exits with `status`.

    The `make` is asked for the removal of the profile and for nothing else.
    """
    *_, (_target, _variables, step) = _ssh_sequence()
    stubs = tmp_path / "stubs"
    write_stub(stubs, "make", _MAKE_STUB)
    home = tmp_path / "home"
    home.mkdir()
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    printed = tmp_path / "stdout"
    printed.write_text(stdout, encoding="utf-8")
    errors = tmp_path / "stderr"
    errors.write_text(stderr, encoding="utf-8")

    done = run_script(
        step,
        stubs=stubs,
        home=home,
        env={
            "STUB_LOG": str(log),
            "STUB_OUTPUT": str(printed),
            "STUB_ERRORS": str(errors),
            "STUB_STATUS": str(status),
        },
    )

    assert log.read_text(encoding="utf-8").splitlines() == [
        f"make clean PROFILE={SSH_PROFILE} CONFIRM=destroy ALLOW_UNPUSHED=1"
    ]
    return done


@pytest.mark.parametrize(
    ("output", "status"),
    [
        pytest.param("", 0, id="the-removal-says-nothing"),
        pytest.param("[ERROR] the engine does not answer\n", 1, id="the-removal-fails"),
        pytest.param(
            f"[DONE] {NOTHING_LEFT}\n", 1, id="the-removal-fails-after-its-line"
        ),
    ],
)
def test_the_last_ssh_step_fails_when_the_removal_fails_or_says_nothing(
    tmp_path: Path, output: str, status: int
) -> None:
    done = _run_last_ssh_step(tmp_path, stdout=output, status=status)

    assert done.returncode != 0, (done.stdout, done.stderr)
    assert output in done.stdout, "the step does not show what the removal printed"
    assert done.stderr, "a failure says so on standard error"


def _nothing_held(build: Build) -> None:
    """The engine holds no container and no volume of the profile, which is the case
    the stand-in docker answers with no rule."""


# What an engine can hold of the profile when the removal runs, and whether the removal
# then has nothing to remove: a container with its volumes, each of the profile's two
# volumes without one, and both.
_ENGINE_STATES = [
    pytest.param(_nothing_held, True, id="nothing-held"),
    pytest.param(a_container, False, id="a-container"),
    pytest.param(
        partial(orphan_volumes, claude=None), False, id="the-workspace-volume"
    ),
    pytest.param(
        partial(orphan_volumes, workspace=None), False, id="the-claude-volume"
    ),
    pytest.param(orphan_volumes, False, id="both-volumes"),
]


@pytest.mark.parametrize(("hold", "nothing_to_remove"), _ENGINE_STATES)
def test_the_real_removal_says_nothing_is_left_only_when_it_removed_nothing(
    tmp_path: Path, hold: Callable[[Build], None], nothing_to_remove: bool
) -> None:
    engine = tmp_path / "engine"
    engine.mkdir()
    build = Build(engine)
    hold(build)

    removal = build.make("clean", ALLOW_UNPUSHED="1")

    assert removal.returncode == 0, removal.stderr[-600:]
    assert (engine_changes(build.kit) == []) == nothing_to_remove, (
        "the stand-in engine does not hold what the case says it does"
    )
    assert (NOTHING_LEFT in removal.stdout + removal.stderr) == nothing_to_remove, (
        f"the removal's own words: {removal.stdout!r}"
    )

    done = _run_last_ssh_step(tmp_path, stdout=removal.stdout, stderr=removal.stderr)

    assert (done.returncode == 0) == nothing_to_remove, (done.stdout, done.stderr)


def test_the_line_the_last_ssh_step_looks_for_is_one_the_removal_prints() -> None:
    *_, (_target, _variables, step) = _ssh_sequence()

    looked_for = re.findall(r"grep -Fq '([^']+)'", step["run"])

    assert looked_for == [NOTHING_LEFT]
    assert f'rd_ok "{NOTHING_LEFT}"' in _shell_function("rdc_remove_orphans")


def test_the_ssh_job_still_lists_and_reports_status_with_no_profile_selected() -> None:
    environment = _step_environment(SSH_JOB, {})
    status = _command_of(SSH_JOB, "status")
    listing = _command_of(SSH_JOB, "list-containers")

    assert PROFILES_VARIABLE not in environment
    assert "PROFILE" not in status.variables
    assert "PROFILE" not in listing.variables


def test_the_profiles_document_says_what_the_ssh_job_runs_for_the_profile() -> None:
    document = (
        repo.find_root(Path(__file__).resolve().parent) / "docs" / "profiles.md"
    ).read_text(encoding="utf-8")
    section = collapse(
        document.split("\n## Building a profile in CI\n", 1)[1].split("\n## ", 1)[0]
    )

    for target in ("build", "verify-container", "check", "clean"):
        assert f"make {target} PROFILE={SSH_PROFILE}" in section, (
            f"the CI section of docs/profiles.md does not give make {target} for "
            f"{SSH_PROFILE}"
        )
    assert NOTHING_LEFT in section, (
        "the CI section does not say what the last step of the SSH job reads"
    )
    assert "It builds nothing on it" not in section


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
            "make build PROFILE=a ALLOW_UNSAVED=1",
            [("build", {"PROFILE": "a", "ALLOW_UNSAVED": "1"})],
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
