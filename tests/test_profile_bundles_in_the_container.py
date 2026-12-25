"""What `profile-diff`, `profile-push` and `verify-container` say of the bundles and the
tool ref.

A container records what it was built with in two environment variables, and a push
cannot change a variable of the environment, so a bundle or a ref that differs is a
thing only a rebuild fixes. The three commands share one function that picks those
entries, and they say the same two things of each: the name, and that a rebuild is the
remedy.

A container built before bundles were recorded records nothing. It is reported as
`(not recorded)` and told to be rebuilt once, and the absence of a record is never read
as any set of bundles: what the container holds is found by the second half of the
verification, a probe for the commands of every bundle, selected and not, in the
container user's login shell (the node feature puts the global npm tools on a PATH that
a plain exec does not have). A selected bundle whose commands are missing fails, and so
does an unselected bundle whose commands are there.

The container is a folder and the scripts are the real ones (`profile_push_support`).
Its login shell is a stand-in whose PATH is the folder of the commands a case installs,
so no command of the machine running the suite can make a bundle look present.
"""

from __future__ import annotations

import inspect
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest
from devcontainer_config.profile_state import ContainerRunner
from gd_kit.profile import Diff, Entry, Profile
from gd_kit.profile.bundles import (
    BUNDLE_COMMANDS,
    BUNDLES,
    BUNDLES_ENV,
    DEFAULT_BUNDLES,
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
UNRECORDED = (
    "the container was built before bundles were recorded, and only a rebuild records "
    "them"
)
NO_LOGIN_SHELL = "could not be checked: the container user has no login shell"
MATCHES = f"the container matches the profile {NAME}"

# What an item that is about the bundles or the ref begins with, which is what these
# cases read: `bundle <name>`, `no bundle <name>`, `bundles ...` and `tool ref`. The
# first word alone does not tell, since `no undeclared token in <file>` begins as
# `no bundle` does.
_ABOUT = ("bundle ", "bundles ", "no bundle ", "tool ")


def _is_about_the_bundles(item: str) -> bool:
    return item.startswith(_ABOUT)


def _world(
    tmp_path: Path,
    *,
    bundles: Sequence[str] | None = DEFAULT_BUNDLES,
    tool_ref: str = "",
    installed: Sequence[str] | None = None,
    exec_only: Sequence[str] = (),
    login_banner: str = "",
) -> tuple[FakeMac, FakeContainer]:
    """A Mac, and a container built with `bundles` and `tool_ref` that holds
    `installed`."""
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
    difference = push.diff_profile(
        profile, templates_dir=TEMPLATES, container=container
    )
    lines: tuple[str, ...] = push.diff_lines(profile.name, difference)
    return lines


def _about_the_bundles(lines: Sequence[str]) -> list[str]:
    """The lines of a diff that name the bundles or the ref."""
    return [line for line in lines if _is_about_the_bundles(line[2:])]


def _findings(profile: Profile, container: FakeContainer) -> list[tuple[str, str]]:
    """What `verify` found about the bundles and the ref, as (item, problem)."""
    report = verify_profile(profile, container)
    return [
        (finding.item, finding.problem)
        for finding in report.findings
        if _is_about_the_bundles(finding.item)
    ]


def _passes(profile: Profile, container: FakeContainer) -> list[str]:
    return [
        item
        for item in verify_profile(profile, container).passed
        if _is_about_the_bundles(item)
    ]


def _runner(returncode: int, stdout: str = "") -> ContainerRunner:
    """A container that answers every command the same way, for a check run on its
    own."""

    def run(
        argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), returncode, stdout, "")

    return run


# ---------------------------------------------------------------------------
# the two names
# ---------------------------------------------------------------------------


def test_the_variables_are_the_names_the_override_writes() -> None:
    """The names are the contract with the override, which writes the variables the
    collector reads, and they are spelled once, in gd-kit."""
    assert BUNDLES_ENV == "DEVCONTAINER_BUNDLES"
    assert TOOL_REF_ENV == "DEVCONTAINER_TOOL_REF"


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
            "devcontainer--v2.0.0",
            "",
            f"+ tool ref {REMEDY}",
            id="pinned, built unpinned",
        ),
        pytest.param(
            "",
            "devcontainer--v2.0.0",
            f"- tool ref {REMEDY}",
            id="unpinned, built pinned",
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


def test_a_container_recording_nothing_prints_not_recorded_and_says_to_rebuild(
    tmp_path: Path,
) -> None:
    _, container = _world(tmp_path, bundles=None, installed=DEFAULT_BUNDLES)

    lines = _diff_lines(profile_of(name=NAME), container)

    assert _about_the_bundles(lines) == [
        f"~ bundles (not recorded) (needs a rebuild: make rebuild PROFILE={NAME}, "
        "which records it)"
    ]
    assert not [
        line for line in lines if line.startswith(("+ bundles", "- bundles"))
    ], "the absence of a record is not read as any set of bundles"


def test_none_is_a_set_of_its_own_and_matches_a_profile_that_selects_none(
    tmp_path: Path,
) -> None:
    mac, container = _world(tmp_path, bundles=())
    profile = profile_of((("bundles",), []), name=NAME)
    push_profile(profile, container, mac)

    assert _diff_lines(profile, container) == (MATCHES,)


def test_none_is_not_the_default_set_and_each_default_bundle_is_added(
    tmp_path: Path,
) -> None:
    _, container = _world(tmp_path, bundles=())

    lines = _diff_lines(profile_of(name=NAME), container)

    assert _about_the_bundles(lines) == [
        f"+ bundles {name} {REMEDY}" for name in DEFAULT_BUNDLES
    ]


def test_a_container_built_as_the_profile_says_matches_once_pushed(
    tmp_path: Path,
) -> None:
    mac, container = _world(
        tmp_path, bundles=("aws", "terraform"), tool_ref="devcontainer--v2.0.0"
    )
    profile = profile_of(
        (("bundles",), ["terraform", "aws"]),
        (("tool_ref",), "devcontainer--v2.0.0"),
        name=NAME,
    )
    push_profile(profile, container, mac)

    assert _diff_lines(profile, container) == (MATCHES,)


def test_an_entry_that_is_not_about_the_environment_has_no_rebuild_remedy() -> None:
    lines = module("profile_push").diff_lines(
        NAME, Diff((Entry("secrets", "TOKEN"),), (), ())
    )

    assert lines == ("+ secrets TOKEN",)


# ---------------------------------------------------------------------------
# the one function that picks what needs a rebuild
# ---------------------------------------------------------------------------


def test_the_entries_needing_a_rebuild_are_those_of_the_environments_sections() -> None:
    difference = Diff(
        added=(
            Entry("bundles", "terraform"),
            Entry("secrets", "TOKEN"),
            Entry("tool", "ref"),
        ),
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
    """A stand-in for the function names an entry no rebuild is about, so only the
    function can make it one. If any of the three kept a copy of the choice, its output
    would not follow the stand-in."""
    push = module("profile_push")
    checks = module("profile_verify")
    marker = Entry("secrets", "MARKER")

    def only_the_marker(difference: Diff) -> tuple[Entry, ...]:
        return (marker,)

    holders = [
        holder for holder in (push, checks) if hasattr(holder, "rebuild_entries")
    ]
    assert push in holders, "the function lives in profile_push"
    for holder in holders:
        monkeypatch.setattr(holder, "rebuild_entries", only_the_marker)
    mac, container = _world(tmp_path)

    assert push.diff_lines(NAME, Diff((marker,), (), ())) == (
        f"+ secrets MARKER {REMEDY}",
    )
    planned = push.plan(profile_of(name=NAME), nothing_observed(), "{}\n", PROJECT)
    assert planned.rebuild == (marker,)
    report = push_profile(profile_of(name=NAME), container, mac)
    assert report.rebuild == (marker,)
    assert report.lines()[-1] == f"secrets MARKER: {DIFFERS}"
    verified = verify_profile(profile_of(name=NAME), container)
    assert ("secrets MARKER", DIFFERS) in [
        (f.item, f.problem) for f in verified.findings
    ]


# ---------------------------------------------------------------------------
# profile-push
# ---------------------------------------------------------------------------


def test_a_push_reports_the_bundles_it_cannot_change_and_writes_the_rest(
    tmp_path: Path,
) -> None:
    mac, container = _world(tmp_path, bundles=("aws", "azure"))

    report = push_profile(profile_of(name=NAME), container, mac)

    assert report.rebuild == (Entry("bundles", "k8s"), Entry("bundles", "terraform"))
    assert report.lines()[-2:] == (
        f"bundles k8s: {DIFFERS}",
        f"bundles terraform: {DIFFERS}",
    )
    assert report.written, "the rest of the profile is pushed"
    assert container.environment[BUNDLES_ENV] == "aws,azure", (
        "a push never writes the record"
    )
    assert BUNDLES_ENV not in "".join(call.stdin or "" for call in container.calls)


def test_a_push_does_not_probe_the_commands_of_the_bundles(tmp_path: Path) -> None:
    """The probe is the verification's. A push cannot install a tool, so a container
    that holds no command is pushed to like any other, and the verification is what says
    it does not hold them."""
    mac, container = _world(tmp_path, installed=())

    report = push_profile(profile_of(name=NAME), container, mac)

    assert report.rebuild == ()
    assert not [
        part for call in container.calls for part in call.argv if "getent" in part
    ]


def test_a_push_to_a_container_that_records_nothing_reports_the_missing_record(
    tmp_path: Path,
) -> None:
    mac, container = _world(tmp_path, bundles=None, installed=DEFAULT_BUNDLES)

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
        bundles=DEFAULT_BUNDLES,
        installed=("aws", "k8s", "terraform"),
    )
    profile = profile_of((("bundles",), ["aws", "k8s", "terraform"]), name=NAME)

    found = _findings(profile, container)

    assert found == [("bundles azure", DIFFERS)]


def test_a_different_ref_is_a_failure_and_the_value_is_in_no_line(
    tmp_path: Path,
) -> None:
    wanted = sentinel("wanted-ref")
    held = sentinel("held-ref")
    _, container = _world(tmp_path, tool_ref=held)
    profile = profile_of((("tool_ref",), wanted), name=NAME)

    report = verify_profile(profile, container)

    assert ("tool ref", DIFFERS) in [(f.item, f.problem) for f in report.findings]
    text = "\n".join(report.lines())
    assert wanted not in text and held not in text
    assert f"FAIL tool ref: {DIFFERS}" in report.lines()


def test_a_container_recording_nothing_fails_with_the_rebuild_remedy_and_assumes_no_set(
    tmp_path: Path,
) -> None:
    """A container built before bundles were recorded holds some set of bundles, and the
    probe finds out which: the record is what is missing, so the record is the failure,
    and the probe passes on what is there."""
    _, container = _world(tmp_path, bundles=None, installed=DEFAULT_BUNDLES)

    found = _findings(profile_of(name=NAME), container)

    assert found == [("bundles (not recorded)", UNRECORDED)]


def test_what_a_container_that_records_nothing_holds_is_found_by_the_probe_alone(
    tmp_path: Path,
) -> None:
    """The container records nothing and holds the four default bundles and gcloud. The
    profile selects `aws` only, so each bundle it leaves out that the container holds is
    a failure of the probe, whatever the record says, since the record says nothing."""
    _, values = a_mac()
    container = a_container(
        tmp_path,
        values,
        bundles=None,
        holding=(*commands_of(DEFAULT_BUNDLES), "gcloud"),
    )
    profile = profile_of((("bundles",), ["aws"]), name=NAME)

    found = _findings(profile, container)

    assert found == [
        (
            "no bundle azure",
            "'az' is in the container and the profile does not select the bundle",
        ),
        (
            "no bundle gcp",
            "'gcloud' is in the container and the profile does not select the bundle",
        ),
        (
            "no bundle k8s",
            "'kubectl', 'helm' are in the container and the profile does not select "
            "the bundle",
        ),
        (
            "no bundle terraform",
            "'terraform', 'terragrunt', 'tflint' are in the container and the profile "
            "does not select the bundle",
        ),
        ("bundles (not recorded)", UNRECORDED),
    ]


def test_a_default_bundles_container_holding_a_stray_gcloud_fails_no_bundle_gcp(
    tmp_path: Path,
) -> None:
    _, values = a_mac()
    container = a_container(
        tmp_path, values, holding=(*commands_of(DEFAULT_BUNDLES), "gcloud")
    )

    found = _findings(profile_of(name=NAME), container)

    assert found == [
        (
            "no bundle gcp",
            "'gcloud' is in the container and the profile does not select the bundle",
        )
    ]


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
    assert [item for item in report.passed if _is_about_the_bundles(item)] == [
        "bundle aws",
        "bundle azure",
        "no bundle gcp",
        "no bundle google-workspace",
        "bundle k8s",
        "no bundle node",
        "no bundle python",
        "bundle terraform",
    ]


def test_a_profile_that_selects_no_bundle_passes_when_no_command_is_there(
    tmp_path: Path,
) -> None:
    _, container = _world(tmp_path, bundles=())
    profile = profile_of((("bundles",), []), name=NAME)

    assert _findings(profile, container) == []
    assert _passes(profile, container) == [f"no bundle {name}" for name in BUNDLES]


def test_a_selected_bundle_whose_commands_are_missing_fails_naming_them(
    tmp_path: Path,
) -> None:
    _, container = _world(tmp_path, installed=("aws", "azure", "k8s"))

    found = _findings(profile_of(name=NAME), container)

    assert found == [
        (
            "bundle terraform",
            "'terraform', 'terragrunt', 'tflint' are not in the container and the "
            "profile selects the bundle",
        )
    ]


def test_one_missing_command_is_named_in_the_singular(tmp_path: Path) -> None:
    _, container = _world(tmp_path, installed=("aws", "k8s", "terraform"))

    found = _findings(profile_of(name=NAME), container)

    assert found == [
        (
            "bundle azure",
            "'az' is not in the container and the profile selects the bundle",
        )
    ]


def test_an_unselected_bundle_whose_commands_are_there_fails_with_the_exact_line(
    tmp_path: Path,
) -> None:
    _, container = _world(tmp_path, bundles=("aws",), installed=("aws", "azure"))
    profile = profile_of((("bundles",), ["aws"]), name=NAME)

    report = verify_profile(profile, container)

    assert (
        "FAIL no bundle azure: 'az' is in the container and the profile does not "
        "select the bundle" in report.lines()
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
            "'aws', 'session-manager-plugin', 'aws-sso-util' are not in the container "
            "and the profile selects the bundle",
        ),
        (
            "no bundle azure",
            "'az' is in the container and the profile does not select the bundle",
        ),
    ]


def test_the_probe_runs_in_the_login_shell_and_a_plain_exec_does_not_count(
    tmp_path: Path,
) -> None:
    """The commands of `node` are on the PATH of an exec and not of a login in one
    container and the other way round in the second, and only the login's PATH
    decides."""
    profile = profile_of((("bundles",), ["node"]), name=NAME)
    _, plain = _world(
        tmp_path / "plain", bundles=("node",), installed=(), exec_only=("node",)
    )
    _, login = _world(tmp_path / "login", bundles=("node",), installed=("node",))

    assert _findings(profile, plain) == [
        (
            "bundle node",
            "'tsc', 'eslint' are not in the container and the profile selects the "
            "bundle",
        )
    ]
    assert _findings(profile, login) == []
    assert "bundle node" in _passes(profile, login)


def test_what_a_login_prints_is_not_taken_for_a_command(tmp_path: Path) -> None:
    """A message of the day or a notice from a profile script comes out of the login
    shell before the probe's own answer, and a word in it is no command."""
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
    checks = module("profile_checks").bundle_checks(profile_of(name=NAME))

    problems = {check.run(_runner(21)) for check in checks}

    assert len(checks) == len(BUNDLES)
    assert problems == {NO_LOGIN_SHELL}


def test_a_probe_that_ends_in_another_way_says_how() -> None:
    checks = module("profile_checks").bundle_checks(profile_of(name=NAME))

    problems = {check.run(_runner(5)) for check in checks}

    assert problems == {"could not be checked (the check exited 5)"}


def test_every_bundle_is_asked_for_whole_the_selected_present_the_rest_absent() -> None:
    profile = profile_of((("bundles",), list(DEFAULT_BUNDLES)), name=NAME)

    asked = {
        check.item: tuple(check.commands)
        for check in module("profile_checks").bundle_checks(profile)
    }

    assert asked == {
        **{f"bundle {name}": BUNDLE_COMMANDS[name] for name in DEFAULT_BUNDLES},
        **{
            f"no bundle {name}": BUNDLE_COMMANDS[name]
            for name in BUNDLES
            if name not in DEFAULT_BUNDLES
        },
    }


def test_the_probe_of_the_bundles_is_made_from_the_profile_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """What a container holds is found in the container, and the probe reads no state of
    the process either: it asks for every bundle whole, the selected ones present and
    the rest absent, whatever the environment says the container was built with."""
    profile = profile_of((("bundles",), ["aws"]), name=NAME)
    checks = module("profile_checks").bundle_checks

    def asked() -> dict[str, tuple[str, ...]]:
        return {check.item: tuple(check.commands) for check in checks(profile)}

    before = asked()
    monkeypatch.setenv(BUNDLES_ENV, ",".join(name for name in BUNDLES if name != "aws"))
    monkeypatch.setenv(TOOL_REF_ENV, "devcontainer--v9.9.9")
    monkeypatch.chdir(tmp_path)

    assert asked() == before
    assert before["bundle aws"] == BUNDLE_COMMANDS["aws"]
    assert [item for item in before if not item.startswith("no bundle ")] == [
        "bundle aws"
    ]
    assert list(inspect.signature(checks).parameters) == ["profile"]


def test_the_probe_asks_for_exactly_the_commands_of_its_bundle() -> None:
    """One call for each bundle, naming that bundle's commands and no other bundle's."""
    asked: list[tuple[str, ...]] = []

    def record(
        argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        asked.append(tuple(argv))
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    for check in module("profile_checks").bundle_checks(profile_of(name=NAME)):
        check.run(record)

    for name, argv in zip(BUNDLES, asked, strict=True):
        assert set(BUNDLE_COMMANDS[name]) <= set(argv)
        others = {
            command
            for other in BUNDLES
            if other != name
            for command in BUNDLE_COMMANDS[other]
        }
        assert not others & set(argv)
