"""What `profile-diff`, `profile-push` and `verify-container` say of the bundles and the tool ref.

A container records what it was built with in two environment variables, and a push cannot change
a variable of the environment, so a bundle or a ref that differs is a thing only a rebuild fixes.
The three commands share one function that picks those entries, and they say the same two things
of each: the name, and that a rebuild is the remedy.

A container built before bundles were recorded (by any release before 2.0.0) records nothing. It is
reported as `(not recorded)` and told to be rebuilt once, and the absence of a record is never read
as "the four bundles of those releases": what the container holds is found by the second half of
the verification, a probe for the commands of every bundle, selected and not, in the container
user's login shell (the node feature puts the global npm tools on a PATH that a plain exec does
not have). A selected bundle whose commands are missing fails, and so does an unselected bundle
whose commands are there.

The container is a folder and the scripts are the real ones (`profile_push_support`). Its login
shell is a stand-in whose PATH is the folder of the commands a case installs, so no command of the
machine running the suite can make a bundle look present.
"""

from __future__ import annotations

import inspect
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest
from build_support import (
    REPO_CONFIG_DIR,
    WORKSPACES_ROOT,
    base_configuration,
    golden_features,
)
from devcontainer_config import override_config
from devcontainer_config.profile_state import ContainerRunner
from gd_kit.profile import Diff, Entry, Profile, load_profile
from gd_kit.profile.bundles import (
    BUNDLE_COMMANDS,
    BUNDLES,
    BUNDLES_ENV,
    DEFAULT_BUNDLES,
    LAYOUT_ENV,
    LEGACY_BUNDLES,
    LEGACY_LAYOUT,
    LEGACY_LAYOUT_COMMANDS,
    TOOL_REF_ENV,
)
from profile_push_support import (
    PROJECT,
    FakeContainer,
    FakeMac,
    a_container,
    a_mac,
    commands_of,
    module,
    nothing_observed,
    profile_of,
    push_profile,
    sentinel,
    verify_profile,
)
from profile_support import TEMPLATES

NAME = "demo"
REMEDY = f"(needs a rebuild: make rebuild PROFILE={NAME})"
DIFFERS = "differs from the container's environment, which only a rebuild changes"
UNRECORDED = "the container was built before bundles were recorded, and only a rebuild records them"
NO_LOGIN_SHELL = "could not be checked: the container user has no login shell"
MATCHES = f"the container matches the profile {NAME}"

# The first word of an item that is about the bundles or the ref, which is what these cases read.
_ABOUT = {"bundle", "bundles", "no", "tool"}

# What a container built from the content of release 1.0.0 holds, by the commands it puts on the
# path, which are not the commands of the four bundles: that release has no gate on its Dockerfile
# steps, so it installs gcloud in every container, and its Python feature installs the tools its
# `toolsToInstall` lists, whatever a profile selects. Release 1.0.1 has the same image definition.
# The commands of the features are what each feature puts on the path; the Dockerfile steps are
# `INSTALL_SESSION_MANAGER_PLUGIN` and `INSTALL_GOOGLE_CLOUD_SDK` of
# `git show devcontainer--v1.0.0:.devcontainer/Dockerfile`; the Python tools are read from the
# committed copy of that release's features block (`tests/data/devcontainer-v1.0.0-features.json`).
_RELEASE_1_0_0_FEATURE_COMMANDS = (
    "aws",  # ghcr.io/devcontainers/features/aws-cli
    "az",  # ghcr.io/devcontainers/features/azure-cli
    "kubectl",  # ghcr.io/devcontainers/features/kubectl-helm-minikube
    "helm",
    "terraform",  # ghcr.io/devcontainers/features/terraform
    "terragrunt",
    "tflint",
)
_RELEASE_1_0_0_DOCKERFILE_COMMANDS = ("session-manager-plugin", "gcloud")
_PYTHON_FEATURE_OF_1_0_0 = "ghcr.io/devcontainers/features/python:1"
CI_PINNED_PROFILE = (
    Path(__file__).resolve().parent / "data" / "profiles" / "ci-pinned" / "profile.json"
)


def _release_1_0_0_commands() -> tuple[str, ...]:
    """The commands a container built from release 1.0.0 puts on the path."""
    options = golden_features()[_PYTHON_FEATURE_OF_1_0_0]
    assert isinstance(options, dict)
    return (
        *_RELEASE_1_0_0_FEATURE_COMMANDS,
        *_RELEASE_1_0_0_DOCKERFILE_COMMANDS,
        *str(options["toolsToInstall"]).split(","),
    )


def _recorded_by_the_override(profile: Profile, config_dir: Path) -> dict[str, str]:
    """What the real override has a container of `profile` record of how it was built, when it
    builds from the config folder `config_dir`: the variables that begin `DEVCONTAINER_`.

    A folder with no `bundles` folder is one from before bundles, so its base configuration holds
    every feature of release 1.0.0, as `devcontainer read-configuration` prints it for one.
    """
    legacy = not (config_dir / "bundles").is_dir()
    base = base_configuration(**({"features": golden_features()} if legacy else {}))
    configuration = base["configuration"]
    assert isinstance(configuration, dict)
    override = override_config.build_override(
        {str(key): value for key, value in configuration.items()},
        profile=profile.name,
        profile_ref="a-ref",
        bundles=profile.bundles,
        tool_ref=profile.tool_ref,
        engine=override_config.EngineEnvironment(kind="local", values={}),
        config_dir=str(config_dir),
        workspaces_root=WORKSPACES_ROOT,
    )
    environment = override["containerEnv"]
    assert isinstance(environment, dict)
    return {
        str(name): str(value)
        for name, value in environment.items()
        if str(name).startswith("DEVCONTAINER_")
    }


def _built_from(
    tmp_path: Path, profile: Profile, config_dir: Path, holding: Sequence[str]
) -> tuple[FakeMac, FakeContainer]:
    """A container of `profile` whose environment is what the real override records for a build
    from `config_dir`, and which holds exactly the commands `holding`."""
    mac, values = a_mac(accounts=("github-actions",))
    container = a_container(
        tmp_path,
        values,
        bundles=None,
        environment=_recorded_by_the_override(profile, config_dir),
        holding=holding,
    )
    return mac, container


def _the_export_of_a_release_before_bundles(tmp_path: Path) -> Path:
    """The `.devcontainer` folder of an export of such a release: one with no `bundles` folder."""
    folder = tmp_path / "export" / ".devcontainer"
    folder.mkdir(parents=True)
    return folder


def _world(
    tmp_path: Path,
    *,
    bundles: Sequence[str] | None = DEFAULT_BUNDLES,
    tool_ref: str = "",
    installed: Sequence[str] | None = None,
    exec_only: Sequence[str] = (),
    login_banner: str = "",
) -> tuple[FakeMac, FakeContainer]:
    """A Mac, and a container built with `bundles` and `tool_ref` that holds `installed`."""
    mac, values = a_mac()
    container = a_container(
        tmp_path,
        values,
        bundles=bundles,
        tool_ref=tool_ref,
        installed=installed,
        exec_only=exec_only,
        login_banner=login_banner,
    )
    return mac, container


def _diff_lines(profile: Profile, container: FakeContainer) -> tuple[str, ...]:
    push = module("profile_push")
    difference = push.diff_profile(profile, templates_dir=TEMPLATES, container=container)
    lines: tuple[str, ...] = push.diff_lines(profile.name, difference)
    return lines


def _about_the_bundles(lines: Sequence[str]) -> list[str]:
    """The lines of a diff that name the bundles or the ref."""
    return [line for line in lines if line[2:].split(" ", 1)[0] in _ABOUT]


def _findings(profile: Profile, container: FakeContainer) -> list[tuple[str, str]]:
    """What `verify` found about the bundles and the ref, as (item, problem)."""
    report = verify_profile(profile, container)
    return [
        (finding.item, finding.problem)
        for finding in report.findings
        if finding.item.split(" ", 1)[0] in _ABOUT
    ]


def _passes(profile: Profile, container: FakeContainer) -> list[str]:
    return [
        item
        for item in verify_profile(profile, container).passed
        if item.split(" ", 1)[0] in _ABOUT
    ]


def _runner(returncode: int, stdout: str = "") -> ContainerRunner:
    """A container that answers every command the same way, for a check run on its own."""

    def run(
        argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), returncode, stdout, "")

    return run


# ---------------------------------------------------------------------------
# the two names
# ---------------------------------------------------------------------------


def test_the_variables_are_the_names_the_override_writes() -> None:
    """The names are the contract with the override, which writes the variables the collector
    reads, and they are spelled once, in gd-kit."""
    assert BUNDLES_ENV == "DEVCONTAINER_BUNDLES"
    assert TOOL_REF_ENV == "DEVCONTAINER_TOOL_REF"
    assert LAYOUT_ENV == "DEVCONTAINER_LAYOUT"
    assert LEGACY_LAYOUT == "legacy"


# ---------------------------------------------------------------------------
# profile-diff
# ---------------------------------------------------------------------------


def test_a_different_set_prints_a_plus_and_a_minus_each_with_the_rebuild_remedy(
    tmp_path: Path,
) -> None:
    _, container = _world(tmp_path, bundles=("aws", "azure"))
    profile = profile_of((("bundles",), ["aws", "terraform"]), name=NAME)

    lines = _diff_lines(profile, container)

    assert _about_the_bundles(lines) == [
        f"+ bundles terraform {REMEDY}",
        f"- bundles azure {REMEDY}",
    ]


def test_a_different_ref_prints_a_tilde_and_never_the_value(tmp_path: Path) -> None:
    wanted = sentinel("wanted-ref")
    held = sentinel("held-ref")
    _, container = _world(tmp_path, tool_ref=held)
    profile = profile_of((("tool_ref",), wanted), name=NAME)

    lines = _diff_lines(profile, container)

    assert _about_the_bundles(lines) == [f"~ tool ref {REMEDY}"]
    assert wanted not in "\n".join(lines) and held not in "\n".join(lines)


@pytest.mark.parametrize(
    ("wanted", "held", "line"),
    [
        pytest.param(
            "devcontainer--v2.0.0", "", f"+ tool ref {REMEDY}", id="pinned, built unpinned"
        ),
        pytest.param(
            "", "devcontainer--v2.0.0", f"- tool ref {REMEDY}", id="unpinned, built pinned"
        ),
    ],
)
def test_a_ref_only_one_side_has_is_a_plus_or_a_minus(
    tmp_path: Path, wanted: str, held: str, line: str
) -> None:
    _, container = _world(tmp_path, tool_ref=held)
    edits = ((("tool_ref",), wanted),) if wanted else ()
    profile = profile_of(*edits, name=NAME)

    assert _about_the_bundles(_diff_lines(profile, container)) == [line]


def test_a_container_that_records_nothing_prints_not_recorded_and_says_a_rebuild_records_it(
    tmp_path: Path,
) -> None:
    _, container = _world(tmp_path, bundles=None, installed=LEGACY_BUNDLES)

    lines = _diff_lines(profile_of(name=NAME), container)

    assert _about_the_bundles(lines) == [
        f"~ bundles (not recorded) (needs a rebuild: make rebuild PROFILE={NAME}, which records it)"
    ]
    assert not [line for line in lines if line.startswith(("+ bundles", "- bundles"))], (
        "the absence of a record is not read as any set of bundles"
    )


def test_none_is_a_set_of_its_own_and_matches_a_profile_that_selects_none(tmp_path: Path) -> None:
    mac, container = _world(tmp_path, bundles=())
    profile = profile_of((("bundles",), []), name=NAME)
    push_profile(profile, container, mac)

    assert _diff_lines(profile, container) == (MATCHES,)


def test_none_is_not_the_default_set_and_each_default_bundle_is_added(tmp_path: Path) -> None:
    _, container = _world(tmp_path, bundles=())

    lines = _diff_lines(profile_of(name=NAME), container)

    assert _about_the_bundles(lines) == [f"+ bundles {name} {REMEDY}" for name in DEFAULT_BUNDLES]


def test_a_container_built_as_the_profile_says_matches_once_pushed(tmp_path: Path) -> None:
    mac, container = _world(tmp_path, bundles=("aws", "terraform"), tool_ref="devcontainer--v2.0.0")
    profile = profile_of(
        (("bundles",), ["terraform", "aws"]), (("tool_ref",), "devcontainer--v2.0.0"), name=NAME
    )
    push_profile(profile, container, mac)

    assert _diff_lines(profile, container) == (MATCHES,)


def test_an_entry_that_is_not_about_the_environment_has_no_rebuild_remedy() -> None:
    lines = module("profile_push").diff_lines(NAME, Diff((Entry("secrets", "TOKEN"),), (), ()))

    assert lines == ("+ secrets TOKEN",)


# ---------------------------------------------------------------------------
# the one function that picks what needs a rebuild
# ---------------------------------------------------------------------------


def test_the_entries_that_need_a_rebuild_are_those_of_the_sections_the_environment_holds() -> None:
    difference = Diff(
        added=(Entry("bundles", "terraform"), Entry("secrets", "TOKEN"), Entry("tool", "ref")),
        changed=(Entry("claude", "provider"), Entry("bundles", "(not recorded)")),
        removed=(Entry("bundles", "azure"), Entry("files", ".aws/config")),
    )

    found = module("profile_push").rebuild_entries(difference)

    assert found == (
        Entry("bundles", "(not recorded)"),
        Entry("bundles", "azure"),
        Entry("bundles", "terraform"),
        Entry("tool", "ref"),
    )


def test_the_diff_the_push_report_and_verify_pick_those_entries_with_one_function(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stand-in for the function names an entry no rebuild is about, so only the function can make
    it one. If any of the three kept a copy of the choice, its output would not follow the
    stand-in."""
    push = module("profile_push")
    checks = module("profile_verify")
    marker = Entry("secrets", "MARKER")

    def only_the_marker(difference: Diff) -> tuple[Entry, ...]:
        return (marker,)

    holders = [holder for holder in (push, checks) if hasattr(holder, "rebuild_entries")]
    assert push in holders, "the function lives in profile_push"
    for holder in holders:
        monkeypatch.setattr(holder, "rebuild_entries", only_the_marker)
    mac, container = _world(tmp_path)

    assert push.diff_lines(NAME, Diff((marker,), (), ())) == (f"+ secrets MARKER {REMEDY}",)
    planned = push.plan(profile_of(name=NAME), nothing_observed(), "{}\n", PROJECT)
    assert planned.rebuild == (marker,)
    report = push_profile(profile_of(name=NAME), container, mac)
    assert report.rebuild == (marker,)
    assert report.lines()[-1] == f"secrets MARKER: {DIFFERS}"
    verified = verify_profile(profile_of(name=NAME), container)
    assert ("secrets MARKER", DIFFERS) in [(f.item, f.problem) for f in verified.findings]


# ---------------------------------------------------------------------------
# profile-push
# ---------------------------------------------------------------------------


def test_a_push_reports_the_bundles_it_cannot_change_and_writes_the_rest(tmp_path: Path) -> None:
    mac, container = _world(tmp_path, bundles=("aws", "azure"))

    report = push_profile(profile_of(name=NAME), container, mac)

    assert report.rebuild == (Entry("bundles", "k8s"), Entry("bundles", "terraform"))
    assert report.lines()[-2:] == (f"bundles k8s: {DIFFERS}", f"bundles terraform: {DIFFERS}")
    assert report.written, "the rest of the profile is pushed"
    assert container.environment[BUNDLES_ENV] == "aws,azure", "a push never writes the record"
    assert BUNDLES_ENV not in "".join(call.stdin or "" for call in container.calls)


def test_a_push_does_not_probe_the_commands_of_the_bundles(tmp_path: Path) -> None:
    """The probe is the verification's. A push cannot install a tool, so a container that holds no
    command is pushed to like any other, and the verification is what says it does not hold them."""
    mac, container = _world(tmp_path, installed=())

    report = push_profile(profile_of(name=NAME), container, mac)

    assert report.rebuild == ()
    assert not [part for call in container.calls for part in call.argv if "getent" in part]


def test_a_push_to_a_container_that_records_nothing_reports_the_missing_record(
    tmp_path: Path,
) -> None:
    mac, container = _world(tmp_path, bundles=None, installed=LEGACY_BUNDLES)

    report = push_profile(profile_of(name=NAME), container, mac)

    assert report.rebuild == (Entry("bundles", "(not recorded)"),)
    assert report.lines()[-1] == f"bundles (not recorded): {UNRECORDED}"


# ---------------------------------------------------------------------------
# verify-container: the record
# ---------------------------------------------------------------------------


def test_a_bundle_the_container_was_not_built_with_is_a_failure_with_the_rebuild_remedy(
    tmp_path: Path,
) -> None:
    _, container = _world(tmp_path, bundles=("aws", "azure"), installed=DEFAULT_BUNDLES)

    found = _findings(profile_of(name=NAME), container)

    assert found == [("bundles k8s", DIFFERS), ("bundles terraform", DIFFERS)]


def test_a_bundle_the_container_was_built_with_and_the_profile_dropped_is_a_failure_too(
    tmp_path: Path,
) -> None:
    _, container = _world(
        tmp_path,
        bundles=LEGACY_BUNDLES,
        installed=("aws", "k8s", "terraform"),
    )
    profile = profile_of((("bundles",), ["aws", "k8s", "terraform"]), name=NAME)

    found = _findings(profile, container)

    assert found == [("bundles azure", DIFFERS)]


def test_a_different_ref_is_a_failure_and_the_value_is_in_no_line(tmp_path: Path) -> None:
    wanted = sentinel("wanted-ref")
    held = sentinel("held-ref")
    _, container = _world(tmp_path, tool_ref=held)
    profile = profile_of((("tool_ref",), wanted), name=NAME)

    report = verify_profile(profile, container)

    assert ("tool ref", DIFFERS) in [(f.item, f.problem) for f in report.findings]
    text = "\n".join(report.lines())
    assert wanted not in text and held not in text
    assert f"FAIL tool ref: {DIFFERS}" in report.lines()


def test_a_container_that_records_nothing_fails_with_the_rebuild_remedy_and_is_not_assumed_legacy(
    tmp_path: Path,
) -> None:
    """A container built before bundles were recorded holds the four bundles, and the probe finds
    that out: the record is what is missing, so the record is the failure, and the probe passes on
    what is there."""
    _, container = _world(tmp_path, bundles=None, installed=LEGACY_BUNDLES)

    found = _findings(profile_of(name=NAME), container)

    assert found == [("bundles (not recorded)", UNRECORDED)]


def test_what_a_container_that_records_nothing_holds_is_found_by_the_probe_alone(
    tmp_path: Path,
) -> None:
    """The container is what release 1.0.0 builds: it records nothing, and it holds what that
    release installs, which is more than the four bundles. The profile selects `aws` only, so the
    bundles it leaves out that the container holds are failures of the probe, and each is a failure
    whatever the record says, since the record says nothing, so gcloud and the Python tools fail
    as the three more bundles of release 1.0.0 do."""
    _, values = a_mac()
    container = a_container(tmp_path, values, bundles=None, holding=_release_1_0_0_commands())
    profile = profile_of((("bundles",), ["aws"]), name=NAME)

    found = _findings(profile, container)

    assert found == [
        ("no bundle azure", "'az' is in the container and the profile does not select the bundle"),
        (
            "no bundle gcp",
            "'gcloud' is in the container and the profile does not select the bundle",
        ),
        (
            "no bundle k8s",
            "'kubectl', 'helm' are in the container and the profile does not select the bundle",
        ),
        (
            "no bundle python",
            "'mypy', 'pytest', 'bandit', 'pipenv', 'virtualenv' are in the container and the "
            "profile does not select the bundle",
        ),
        (
            "no bundle terraform",
            "'terraform', 'terragrunt', 'tflint' are in the container and the profile does not "
            "select the bundle",
        ),
        ("bundles (not recorded)", UNRECORDED),
    ]


def test_the_real_ci_pinned_profile_passes_against_a_container_built_from_release_1_0_0(
    tmp_path: Path,
) -> None:
    """`make verify-container PROFILE=ci-pinned` runs in the required `profile-build` check against
    a container built from the export of release 1.0.0, which holds gcloud and the Python tools
    that the profile's four bundles do not name. The container's environment is what the override
    records for that export."""
    profile = load_profile(CI_PINNED_PROFILE)
    folder = _the_export_of_a_release_before_bundles(tmp_path)
    mac, container = _built_from(tmp_path, profile, folder, _release_1_0_0_commands())
    push_profile(profile, container, mac)

    report = verify_profile(profile, container)

    assert report.ok, [(finding.item, finding.problem) for finding in report.findings]
    assert "bundle aws" in report.passed


def test_the_same_container_recorded_as_built_from_a_layout_with_bundles_fails_for_gcloud(
    tmp_path: Path,
) -> None:
    """The commands are release 1.0.0's and the record is what the override writes for the config
    of this checkout, which has a `bundles` folder: nothing says the image came from the layout
    that installs gcloud whatever is selected, so the container holds what the profile left out."""
    profile = load_profile(CI_PINNED_PROFILE)
    mac, container = _built_from(tmp_path, profile, REPO_CONFIG_DIR, _release_1_0_0_commands())
    push_profile(profile, container, mac)

    found = _findings(profile, container)

    assert found == [
        (
            "no bundle gcp",
            "'gcloud' is in the container and the profile does not select the bundle",
        ),
        (
            "no bundle python",
            "'mypy', 'pytest', 'bandit', 'pipenv', 'virtualenv' are in the container and the "
            "profile does not select the bundle",
        ),
    ]


def test_a_container_built_with_bundles_that_holds_a_stray_gcloud_still_fails_no_bundle_gcp(
    tmp_path: Path,
) -> None:
    profile = load_profile(CI_PINNED_PROFILE)
    mac, container = _built_from(
        tmp_path, profile, REPO_CONFIG_DIR, (*commands_of(LEGACY_BUNDLES), "gcloud")
    )
    push_profile(profile, container, mac)

    found = _findings(profile, container)

    assert found == [
        ("no bundle gcp", "'gcloud' is in the container and the profile does not select the bundle")
    ]


def test_a_bundle_a_profile_selects_is_still_expected_whole_in_a_container_from_before_bundles(
    tmp_path: Path,
) -> None:
    """The profile was edited after the build to select `python`, whose `ruff` release 1.0.0 does
    not install, so the selected half of the probe is not relaxed for that layout."""
    pinned = load_profile(CI_PINNED_PROFILE)
    folder = _the_export_of_a_release_before_bundles(tmp_path)
    mac, container = _built_from(tmp_path, pinned, folder, _release_1_0_0_commands())
    profile = profile_of(
        (("bundles",), ["aws", "azure", "k8s", "python", "terraform"]), name=pinned.name
    )
    push_profile(profile, container, mac)

    found = _findings(profile, container)

    assert (
        "bundle python",
        "'ruff' is not in the container and the profile selects the bundle",
    ) in found
    assert "no bundle gcp" not in [item for item, _ in found]


# ---------------------------------------------------------------------------
# verify-container: the probe
# ---------------------------------------------------------------------------


def test_every_bundle_is_probed_and_a_container_built_as_the_profile_says_passes(
    tmp_path: Path,
) -> None:
    mac, container = _world(tmp_path)
    profile = profile_of(name=NAME)
    push_profile(profile, container, mac)

    report = verify_profile(profile, container)

    assert report.ok, report.lines()
    assert [item for item in report.passed if item.split(" ", 1)[0] in _ABOUT] == [
        "bundle aws",
        "bundle azure",
        "no bundle gcp",
        "no bundle google-workspace",
        "bundle k8s",
        "no bundle node",
        "no bundle python",
        "bundle terraform",
    ]


def test_a_profile_that_selects_no_bundle_passes_when_no_command_is_there(tmp_path: Path) -> None:
    _, container = _world(tmp_path, bundles=())
    profile = profile_of((("bundles",), []), name=NAME)

    assert _findings(profile, container) == []
    assert _passes(profile, container) == [f"no bundle {name}" for name in BUNDLES]


def test_a_selected_bundle_whose_commands_are_missing_fails_naming_them(tmp_path: Path) -> None:
    _, container = _world(tmp_path, installed=("aws", "azure", "k8s"))

    found = _findings(profile_of(name=NAME), container)

    assert found == [
        (
            "bundle terraform",
            "'terraform', 'terragrunt', 'tflint' are not in the container and the profile "
            "selects the bundle",
        )
    ]


def test_one_missing_command_is_named_in_the_singular(tmp_path: Path) -> None:
    _, container = _world(tmp_path, installed=("aws", "k8s", "terraform"))

    found = _findings(profile_of(name=NAME), container)

    assert found == [
        ("bundle azure", "'az' is not in the container and the profile selects the bundle")
    ]


def test_an_unselected_bundle_whose_commands_are_there_fails_with_the_exact_line(
    tmp_path: Path,
) -> None:
    _, container = _world(tmp_path, bundles=("aws",), installed=("aws", "azure"))
    profile = profile_of((("bundles",), ["aws"]), name=NAME)

    report = verify_profile(profile, container)

    assert (
        "FAIL no bundle azure: 'az' is in the container and the profile does not select the bundle"
        in report.lines()
    )
    assert "bundle aws" in report.passed


def test_a_bundle_fails_each_way_in_one_report(tmp_path: Path) -> None:
    """`aws` is selected and not installed, `azure` is installed and not selected."""
    _, container = _world(tmp_path, bundles=("aws",), installed=("azure",))
    profile = profile_of((("bundles",), ["aws"]), name=NAME)

    found = _findings(profile, container)

    assert found == [
        (
            "bundle aws",
            "'aws', 'session-manager-plugin', 'aws-sso-util' are not in the container and the "
            "profile selects the bundle",
        ),
        ("no bundle azure", "'az' is in the container and the profile does not select the bundle"),
    ]


def test_the_probe_runs_in_the_login_shell_and_a_plain_exec_does_not_count(
    tmp_path: Path,
) -> None:
    """The commands of `node` are on the PATH of an exec and not of a login in one container
    and the other way round in the second, and only the login's PATH decides."""
    profile = profile_of((("bundles",), ["node"]), name=NAME)
    _, plain = _world(tmp_path / "plain", bundles=("node",), installed=(), exec_only=("node",))
    _, login = _world(tmp_path / "login", bundles=("node",), installed=("node",))

    assert _findings(profile, plain) == [
        (
            "bundle node",
            "'tsc', 'eslint' are not in the container and the profile selects the bundle",
        )
    ]
    assert _findings(profile, login) == []
    assert "bundle node" in _passes(profile, login)


def test_what_a_login_prints_is_not_taken_for_a_command(tmp_path: Path) -> None:
    """A message of the day or a notice from a profile script comes out of the login shell before
    the probe's own answer, and a word in it is no command."""
    _, container = _world(
        tmp_path,
        bundles=("aws",),
        installed=("aws",),
        login_banner="az\nkubectl terraform\nwelcome: eslint is not here",
    )
    profile = profile_of((("bundles",), ["aws"]), name=NAME)

    assert _findings(profile, container) == []
    assert "bundle aws" in _passes(profile, container)


def test_a_container_user_with_no_login_shell_is_one_problem_for_each_bundle() -> None:
    checks = module("profile_checks").bundle_checks(profile_of(name=NAME), nothing_observed())

    problems = {check.run(_runner(21)) for check in checks}

    assert len(checks) == len(BUNDLES)
    assert problems == {NO_LOGIN_SHELL}


def test_a_probe_that_ends_in_another_way_says_how() -> None:
    checks = module("profile_checks").bundle_checks(profile_of(name=NAME), nothing_observed())

    problems = {check.run(_runner(5)) for check in checks}

    assert problems == {"could not be checked (the check exited 5)"}


def test_the_probe_of_the_bundles_is_made_from_the_profile_alone() -> None:
    """What a container holds is found in the container, and a container has no state that the
    probe reads: it asks for every bundle whole, the selected ones present and the rest absent."""
    parameters = inspect.signature(module("profile_checks").bundle_checks).parameters

    assert list(parameters) == ["profile"]


def test_the_probe_asks_for_exactly_the_commands_of_its_bundle() -> None:
    """One call for each bundle, naming that bundle's commands and no other bundle's."""
    asked: list[tuple[str, ...]] = []

    def record(
        argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        asked.append(tuple(argv))
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    for check in module("profile_checks").bundle_checks(profile_of(name=NAME), nothing_observed()):
        check.run(record)

    for name, argv in zip(BUNDLES, asked, strict=True):
        assert set(BUNDLE_COMMANDS[name]) <= set(argv)
        others = {
            command for other in BUNDLES if other != name for command in BUNDLE_COMMANDS[other]
        }
        assert not others & set(argv)


# ---------------------------------------------------------------------------
# verify-container: a container built before bundles
# ---------------------------------------------------------------------------


def _asked_by(profile: Profile, *, legacy_layout: bool) -> dict[str, tuple[str, ...]]:
    """The commands each bundle's check asks for, by the name the check reports, when the
    container records the layout or does not."""
    asked: dict[str, tuple[str, ...]] = {}
    state = nothing_observed(legacy_layout=legacy_layout)
    for check in module("profile_checks").bundle_checks(profile, state):
        asked[check.item] = tuple(check.commands)
    return asked


def test_what_a_layout_from_before_bundles_installs_regardless_is_read_from_release_1_0_0() -> None:
    """The set is derived from the contents of release 1.0.0 (`_release_1_0_0_commands`): of the
    commands of the bundles that release did not select, those it installs anyway."""
    held = set(_release_1_0_0_commands())
    expected = {
        name: tuple(command for command in BUNDLE_COMMANDS[name] if command in held)
        for name in BUNDLES
        if name not in LEGACY_BUNDLES and held & set(BUNDLE_COMMANDS[name])
    }

    assert dict(LEGACY_LAYOUT_COMMANDS) == expected
    assert dict(LEGACY_LAYOUT_COMMANDS) == {
        "gcp": ("gcloud",),
        "python": ("mypy", "pytest", "bandit", "pipenv", "virtualenv"),
    }


def test_a_container_that_records_the_layout_is_not_asked_to_lack_what_it_installs() -> None:
    profile = profile_of((("bundles",), list(LEGACY_BUNDLES)), name=NAME)

    asked = _asked_by(profile, legacy_layout=True)

    assert "no bundle gcp" not in asked, "every command of gcp is installed by that layout"
    assert asked["no bundle python"] == ("ruff",), "the layout installs the rest, not ruff"
    assert asked["no bundle node"] == BUNDLE_COMMANDS["node"], "no command of node is installed"
    assert asked["no bundle google-workspace"] == BUNDLE_COMMANDS["google-workspace"]
    for name in LEGACY_BUNDLES:
        assert asked[f"bundle {name}"] == BUNDLE_COMMANDS[name], "a selected bundle is whole"


def test_a_selected_bundle_is_asked_whole_where_the_layout_installs_part_of_it() -> None:
    selected = [*LEGACY_BUNDLES, "gcp", "python"]
    profile = profile_of((("bundles",), selected), name=NAME)

    asked = _asked_by(profile, legacy_layout=True)

    for name in ("gcp", "python"):
        assert asked[f"bundle {name}"] == BUNDLE_COMMANDS[name]
        assert f"no bundle {name}" not in asked


def test_a_container_that_does_not_record_the_layout_is_asked_for_every_bundle_whole() -> None:
    profile = profile_of((("bundles",), list(LEGACY_BUNDLES)), name=NAME)

    asked = _asked_by(profile, legacy_layout=False)

    assert asked == {
        **{f"bundle {name}": BUNDLE_COMMANDS[name] for name in LEGACY_BUNDLES},
        **{
            f"no bundle {name}": BUNDLE_COMMANDS[name]
            for name in BUNDLES
            if name not in LEGACY_BUNDLES
        },
    }
