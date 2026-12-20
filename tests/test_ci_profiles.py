"""The CI profiles: small public profiles, valid as tracked, that the integration workflow builds.

The C1a fixture is the complete example of the schema, and it is not what a runner can build: it
declares keychain secrets and a `gh` sign-in a runner does not have, and it writes its AWS account
numbers as placeholders. So the repository tracks a profile for each engine the integration
workflow aims at, under `tests/data/profiles`, which is where `GD_PROFILES_DIR=tests/data` finds a
profile (`docs/profiles.md`):

- the workflow says which profiles it builds, in the `PROFILE=<name>` of its make commands, and
  which engine each job aims at, in the `INSTANCE=` or `ENGINE=` of the same commands, so nothing
  here repeats a name the workflow already holds;
- each of those profiles loads as tracked, with no placeholder swapped in, and declares the engine
  its job uses: the local engine for a job that names no instance, the instance a job names;
- each asks for nothing a runner lacks: one GitHub account to commit as, no secret, no AWS profile,
  no `gh` sign-in, no opencode provider and a Claude provider that signs in on its own;
- no profile the workflow does not use is tracked beside them, so a CI profile is never dead.
"""

from __future__ import annotations

import re
from pathlib import Path

from devcontainer_config import repo
from gd_kit.profile import Profile, load_profile
from gd_kit.profile.model import PROVIDER_BEDROCK, PROVIDER_SECRETS
from workflow_steps import make_commands

WORKFLOW = "integration.yml"
PROFILES_RELATIVE = Path("tests") / "data" / "profiles"

# What every CI profile is named for: the `ci-` folders under the profiles folder are the CI ones.
CI_PREFIX = "ci-"

# The make variables that aim a command at an engine instance.
ENGINE_VARIABLES = ("INSTANCE", "ENGINE")


def _profiles_folder() -> Path:
    return repo.find_root(Path(__file__).resolve().parent) / PROFILES_RELATIVE


def _engine_instances(job: str) -> set[str]:
    """The instances the make commands of `job` aim at, by `INSTANCE=` or `ENGINE=`."""
    return {
        command.variables[name]
        for command in make_commands(WORKFLOW)
        if command.job == job
        for name in ENGINE_VARIABLES
        if name in command.variables
    }


def _used() -> dict[str, str | None]:
    """Each profile the workflow builds, and the instance its job aims at (None for local).

    A job that names more than one instance gives no single engine to expect, so it is an error
    here rather than a guess.
    """
    used: dict[str, str | None] = {}
    for command in make_commands(WORKFLOW):
        if "PROFILE" not in command.variables:
            continue
        instances = _engine_instances(command.job)
        assert len(instances) <= 1, f"job {command.job} aims at more than one engine: {instances}"
        used[command.variables["PROFILE"]] = next(iter(instances), None)
    assert used, f"{WORKFLOW} names no PROFILE=<name>, so it builds no profile"
    return used


def _load(name: str) -> Profile:
    return load_profile(_profiles_folder() / name / "profile.json")


def test_ci_profiles_load_validate_and_declare_the_engine_the_workflow_uses() -> None:
    for name, instance in _used().items():
        profile = _load(name)

        assert profile.name == name
        assert profile.engine.instance == instance, (
            f"{name} declares the engine {profile.engine.instance!r} and the {WORKFLOW} job that "
            f"builds it aims at {instance!r}"
        )


def test_the_workflow_builds_a_local_profile_and_an_ssh_profile() -> None:
    engines = set(_used().values())

    assert None in engines, f"{WORKFLOW} builds no profile on the local engine"
    assert any(engine is not None for engine in engines), (
        f"{WORKFLOW} builds no profile on an instance"
    )


def test_each_ci_profile_asks_for_nothing_a_runner_does_not_have() -> None:
    for name in _used():
        profile = _load(name)

        assert len(profile.github.accounts) == 1, f"{name} must name exactly one account"
        assert profile.github.default == profile.github.accounts[0].username
        assert profile.github.orgs == ()
        assert profile.github.gh is False, f"{name} needs a gh sign-in the runner does not have"
        assert profile.secrets == (), f"{name} declares a keychain secret"
        assert profile.aws.profiles == ()
        assert profile.aws.export == ()
        assert profile.claude.provider not in PROVIDER_SECRETS
        assert profile.claude.provider != PROVIDER_BEDROCK
        assert profile.opencode.providers == ()


def test_every_ci_profile_tracked_is_one_the_workflow_builds() -> None:
    tracked = sorted(
        path.name for path in _profiles_folder().iterdir() if path.name.startswith(CI_PREFIX)
    )

    assert tracked == sorted(_used()), (
        f"the CI profiles tracked under {PROFILES_RELATIVE} are not the ones {WORKFLOW} builds"
    )


def test_the_profiles_document_names_each_ci_profile_and_the_job_that_builds_them() -> None:
    document = (repo.find_root(Path(__file__).resolve().parent) / "docs" / "profiles.md").read_text(
        encoding="utf-8"
    )
    section = document.split("\n## Building a profile in CI\n", 1)[1].split("\n## ", 1)[0]

    for name in _used():
        item = re.compile(rf"^- `{re.escape(name)}` ", re.MULTILINE)
        assert item.search(section), f"the CI section of docs/profiles.md has no item for {name}"
    for job in {command.job for command in make_commands(WORKFLOW)}:
        assert f"`{job}`" in section, f"the CI section of docs/profiles.md does not name {job}"
