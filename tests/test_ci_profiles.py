"""The CI profiles: small public profiles, valid as tracked, that the integration
workflow builds.

The C1a fixture is the complete example of the schema, and it is not what a runner can
build: it declares keychain secrets and a `gh` sign-in a runner does not have, and it
writes its AWS account numbers as placeholders. So the repository tracks a profile for
each engine the integration workflow aims at, under `tests/data/profiles`, which is
where `GD_PROFILES_DIR=tests/data` finds a profile (`docs/profiles.md`):

- the workflow says which profiles it builds, in the `PROFILE=<name>` of its make
  commands, and which engine each job aims at, in the `INSTANCE=` or `ENGINE=` of the
  same commands, so nothing here repeats a name the workflow already holds;
- each of those profiles loads as tracked, with no placeholder swapped in, and declares
  the engine its job uses: the local engine for a job that names no instance, the
  instance a job names;
- each asks for nothing a runner lacks: one GitHub account to commit as, no secret, no
  AWS profile, no `gh` sign-in and a Claude provider that signs in on its own;
- no profile the workflow does not use is tracked beside them, so a CI profile is never
  dead;
- every bundle is selected by a profile the workflow builds from this checkout, so a
  bundle added to `gd_kit.profile.bundles` is built by CI or fails here;
- the profiles the workflow builds on the local engine each prove one kind of image:
  `ci-local` leaves the image to its defaults, so it builds this checkout's own
  `.devcontainer` with every default bundle; `ci-bundles` selects some of the bundles,
  every one the default lacks among them, so what those install is built and what the
  others install is shown to be absent; `ci-pinned` pins the first release whose Python
  feature the build does not refuse, with the default bundles listed. Each is
  `ci-local` and the keys that make it that kind, so a profile never differs in
  anything else.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable
from pathlib import Path

from build_support import lib_constant
from devcontainer_config import repo
from devcontainer_config.tool_ref import RELEASE_PREFIX
from gd_kit.profile import Profile, load_profile
from gd_kit.profile.bundles import BUNDLES, DEFAULT_BUNDLES
from gd_kit.profile.model import (
    PROVIDER_BEDROCK,
    PROVIDER_SECRETS,
    SCHEMA_VERSION,
    TOOL_REF_FLOOR,
)
from gd_kit.semver import version_of
from workflow_steps import make_commands

WORKFLOW = "integration.yml"
PROFILES_RELATIVE = Path("tests") / "data" / "profiles"

# What every CI profile is named for: the `ci-` folders under the profiles folder are
# the CI ones.
CI_PREFIX = "ci-"

# The profile that leaves the image to its defaults, and the two that each change it one
# way.
DEFAULT_PROFILE = "ci-local"
BUNDLES_PROFILE = "ci-bundles"
PINNED_PROFILE = "ci-pinned"

# The constant of `lib.sh` that names the first release whose Python feature is given a
# line the feature verifies.
FIRST_RELEASE_WITH_THE_PIN = "RD_FIRST_RELEASE_WITH_THE_PIN"

# The two keys that choose what the image holds, and so the only ones a CI profile adds.
IMAGE_KEYS = ("bundles", "tool_ref")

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
    """Each profile the workflow builds, and the instance its job aims at (None for
    local).

    A job that names more than one instance gives no single engine to expect, so it is
    an error here rather than a guess.
    """
    used: dict[str, str | None] = {}
    for command in make_commands(WORKFLOW):
        if "PROFILE" not in command.variables:
            continue
        instances = _engine_instances(command.job)
        assert len(instances) <= 1, (
            f"job {command.job} aims at more than one engine: {instances}"
        )
        used[command.variables["PROFILE"]] = next(iter(instances), None)
    assert used, f"{WORKFLOW} names no PROFILE=<name>, so it builds no profile"
    return used


def _load(name: str) -> Profile:
    return load_profile(_document_path(name))


def _document_path(name: str) -> Path:
    path = _profiles_folder() / name / "profile.json"
    assert path.is_file(), f"{PROFILES_RELATIVE / name / 'profile.json'} is not tracked"
    return path


def _document(name: str) -> dict[str, object]:
    """The JSON of the profile as it is tracked, which says which keys it writes and
    which not."""
    document: dict[str, object] = json.loads(
        _document_path(name).read_text(encoding="utf-8")
    )
    return document


def _without_the_image_keys(document: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in document.items() if key not in IMAGE_KEYS}


def test_ci_profiles_load_validate_and_declare_the_engine_the_workflow_uses() -> None:
    for name, instance in _used().items():
        profile = _load(name)

        assert profile.name == name
        assert profile.engine.instance == instance, (
            f"{name} declares the engine {profile.engine.instance!r} and the "
            f"{WORKFLOW} job that "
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

        assert len(profile.github.accounts) == 1, (
            f"{name} must name exactly one account"
        )
        assert profile.github.default == profile.github.accounts[0].username
        assert profile.github.orgs == ()
        assert profile.github.gh is False, (
            f"{name} needs a gh sign-in the runner does not have"
        )
        assert profile.secrets == (), f"{name} declares a keychain secret"
        assert profile.aws.profiles == ()
        assert profile.aws.export == ()
        assert profile.claude.provider not in PROVIDER_SECRETS
        assert profile.claude.provider != PROVIDER_BEDROCK


def test_default_profile_has_neither_image_key_and_builds_each_default_bundle() -> None:
    profile = _load(DEFAULT_PROFILE)

    assert [key for key in IMAGE_KEYS if key in _document(DEFAULT_PROFILE)] == []
    assert profile.bundles == DEFAULT_BUNDLES
    assert profile.tool_ref is None, (
        "a profile that pins a ref no longer builds this checkout"
    )


def test_workflow_builds_a_profile_that_selects_some_bundles_and_pins_nothing() -> None:
    document = _document(BUNDLES_PROFILE)
    profile = _load(BUNDLES_PROFILE)

    assert _without_the_image_keys(document) == _document(DEFAULT_PROFILE)
    assert "tool_ref" not in document, (
        "it builds this checkout's own bundles, not a release's"
    )
    assert profile.tool_ref is None
    assert profile.bundles != (), (
        "a core-only profile proves nothing of what a bundle installs"
    )
    assert set(profile.bundles) < set(BUNDLES), (
        f"{BUNDLES_PROFILE} must leave a bundle out, or the verification has no bundle "
        "to find absent, and select a bundle, or it proves nothing of what a bundle "
        "installs"
    )
    assert set(BUNDLES) - set(DEFAULT_BUNDLES) <= set(profile.bundles), (
        "a bundle that is not in the default is one whose pins and login-shell path no "
        "other "
        "profile builds, so this one has to"
    )
    assert set(DEFAULT_BUNDLES) - set(profile.bundles), (
        f"{BUNDLES_PROFILE} must leave a bundle of the default out, which a profile "
        "that selects "
        "nothing of the default would not"
    )


def _release(tag: str) -> tuple[int, int, int]:
    """The version a release tag names."""
    version = version_of(tag, RELEASE_PREFIX)
    assert version is not None, f"{tag!r} is not a release tag of {RELEASE_PREFIX}"
    return version


def test_the_release_that_carries_the_python_pin_is_not_older_than_the_floor() -> None:
    """A profile that names it must validate, which a ref older than the floor does
    not."""
    first = lib_constant(FIRST_RELEASE_WITH_THE_PIN)

    assert _release(first) >= _release(TOOL_REF_FLOOR[SCHEMA_VERSION])


def test_workflow_builds_a_profile_pinned_to_a_release_that_carries_the_pin() -> None:
    """The build refuses an image whose Python interpreter the feature did not verify,
    which the Python feature of every release before the pin is, so the profile that
    pins a release names one at or after the first release that holds the pin and not
    the floor."""
    document = _document(PINNED_PROFILE)
    profile = _load(PINNED_PROFILE)
    first = lib_constant(FIRST_RELEASE_WITH_THE_PIN)

    assert _without_the_image_keys(document) == _document(DEFAULT_PROFILE)
    assert profile.tool_ref is not None, f"{PINNED_PROFILE} pins no release"
    assert _release(profile.tool_ref) >= _release(first), (
        f"{PINNED_PROFILE} names {profile.tool_ref}, whose Python feature is at "
        f"`latest`, so a build of it is refused: name {first} or a later release"
    )
    assert profile.bundles == DEFAULT_BUNDLES
    assert document.get("bundles") == list(DEFAULT_BUNDLES), (
        "the profile lists the bundles the release it pins shipped files for, because "
        "the default is this checkout's and a later release may move it to a bundle "
        "that release lacks"
    )


def _unbuilt(
    bundles: Iterable[str], selections: Iterable[Collection[str]]
) -> list[str]:
    """The bundles that none of `selections` holds, in the order of `bundles`."""
    built: set[str] = set()
    for selection in selections:
        built |= set(selection)
    return [name for name in bundles if name not in built]


def _selected_from_this_checkout(
    profiles: Iterable[tuple[Collection[str], str | None]],
) -> list[Collection[str]]:
    """The bundles each profile selects of this checkout's: a profile that pins a ref
    builds that release's bundles and covers none of this checkout's, so only the
    profiles that pin nothing count. Each profile is its bundles and its `tool_ref`."""
    return [bundles for bundles, tool_ref in profiles if tool_ref is None]


def test_every_bundle_is_built_from_this_checkout_by_a_workflow_profile() -> None:
    profiles = [(_load(name).bundles, _load(name).tool_ref) for name in sorted(_used())]

    assert _unbuilt(BUNDLES, _selected_from_this_checkout(profiles)) == [], (
        f"these bundles are built by no profile of {WORKFLOW} that builds this "
        "checkout: select "
        f"them in a profile of {PROFILES_RELATIVE}"
    )


def test_a_profile_that_pins_a_ref_covers_no_bundle_of_this_checkout() -> None:
    profiles = [(("gcp",), TOOL_REF_FLOOR[SCHEMA_VERSION]), (("aws",), None)]

    selections = _selected_from_this_checkout(profiles)

    assert selections == [("aws",)]
    assert _unbuilt(("aws", "gcp"), selections) == ["gcp"]


def test_a_bundle_no_profile_selects_is_found() -> None:
    assert _unbuilt(("aws", "gcp", "node"), [("aws",), ("node",)]) == ["gcp"]


def test_a_bundle_that_any_one_profile_selects_is_built() -> None:
    assert _unbuilt(("aws", "gcp"), [("aws", "gcp"), ()]) == []


def test_a_profile_that_selects_the_core_only_builds_no_bundle() -> None:
    assert _unbuilt(("aws", "gcp"), [()]) == ["aws", "gcp"]


def test_every_ci_profile_tracked_is_one_the_workflow_builds() -> None:
    tracked = sorted(
        path.name
        for path in _profiles_folder().iterdir()
        if path.name.startswith(CI_PREFIX)
    )

    assert tracked == sorted(_used()), (
        f"the CI profiles tracked under {PROFILES_RELATIVE} are not the ones "
        f"{WORKFLOW} builds"
    )


def test_the_profiles_document_names_each_ci_profile_and_the_job_that_builds_them() -> (
    None
):
    document = (
        repo.find_root(Path(__file__).resolve().parent) / "docs" / "profiles.md"
    ).read_text(encoding="utf-8")
    section = document.split("\n## Building a profile in CI\n", 1)[1].split("\n## ", 1)[
        0
    ]

    for name in _used():
        item = re.compile(rf"^- `{re.escape(name)}` ", re.MULTILINE)
        assert item.search(section), (
            f"the CI section of docs/profiles.md has no item for {name}"
        )
    for job in {command.job for command in make_commands(WORKFLOW)}:
        assert f"`{job}`" in section, (
            f"the CI section of docs/profiles.md does not name {job}"
        )
