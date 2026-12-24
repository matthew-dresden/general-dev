"""The targets that run the profile engine against a container, and the two places a
build and `up` run it: `make push-creds`, `make verify-container`, `make profile-diff`,
`make creds-init`.

Every case runs the real make target, or `container.sh` as make runs it, over a
disposable checkout (`tests/build_support.py`), with stand-ins for `docker`,
`devcontainer` and `code` first on PATH (`tests/docker_stub.py`) and a stand-in
`python3` (`tests/python_stand_in.py`) that records and answers the three profile
commands and `creds-init`. The engine behind those commands is covered by
`tests/test_profile_push_*.py` and `tests/test_profile_push_cli.py`; what these cases
pin is the wiring: which command a target runs, for which profile file, container and
user, on which engine, in what order relative to `devcontainer up`, and what the person
sees when it fails.

`make profile-diff` is the one target a case runs end to end, over a stand-in for the
collector that runs in the container, since that target prints what the engine decided
and nothing else.

What may be on a command line is the profile file, the container and the user. A value
never is: the exact argument list of every call is compared, not searched.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from build_support import (
    BUILT_CONTAINER,
    LOCAL_CONTEXT,
    PROFILE,
    PROFILE_COMMANDS,
    SHELL_ENV,
    Build,
    answer_a_build,
    checkout,
    container_sh,
    remote_environment,
)
from docker_stub import StubKit
from gd_kit.profile.bundles import DEFAULT_BUNDLES
from profile_select_support import profile_file, profiles_repo, pushed, valid_documents
from python_stand_in import StandInCall, StandInPython

CONTAINER = "cid-demo"
USER = "vscode"

# One line of a diff: a mark, a section, a name, and for a toggle what to do about it.
DIFF_LINE = re.compile(r"^[+~-] [a-z.]+ \S+( \(needs a rebuild: .+\))?$")


def a_running_container(build: Build) -> None:
    """Answer as an engine does that holds the profile's container, running."""
    build.kit.docker.answer("ps", "-aq", stdout=f"{CONTAINER}\n")
    build.kit.docker.answer(
        "inspect", CONTAINER, "{{.State.Status}}", stdout="running\n"
    )


def the_one(calls: list[StandInCall], what: str) -> StandInCall:
    """The only call there is, or a failure that says what was run instead."""
    assert len(calls) == 1, (
        f"expected one {what}, the run made: {[call.line for call in calls]}"
    )
    return calls[0]


def assert_ran_as(
    call: StandInCall, subcommand: str, profiles: Path, container: str = CONTAINER
) -> None:
    """`call` is `subcommand` with the profile file, the container and the user, and
    nothing else.

    The argument list is compared whole, so no value of a credential can be on it. The
    profile file is compared as a resolved path, since the checkout may sit where the
    machine's temporary folder is a link.
    """
    assert call.subcommand == subcommand
    assert call.argv[1] == "--profile-file", call.line
    assert Path(call.argv[2]).resolve() == profile_file(profiles, PROFILE).resolve(), (
        call.line
    )
    assert call.argv[3:] == ("--container", container, "--user", USER), call.line


# ---------------------------------------------------------------------------
# push-creds
# ---------------------------------------------------------------------------


def test_push_creds_pushes_the_profile_into_the_selected_container(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_running_container(build)

    done = build.make("push-creds")

    assert done.returncode == 0, done.stderr
    push = the_one(build.pushes(), "push")
    assert_ran_as(push, "profile-push", build.profiles)
    assert push.context == LOCAL_CONTEXT, (
        "the push is aimed at the engine the container is on"
    )
    assert build.python.calls("creds-init") == [], "a push does not ask for a value"


def test_push_creds_says_what_the_push_said_and_adds_no_closing_line_of_its_own(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_running_container(build)
    closing = "the closing line the push chose"
    build.python.answer(
        "profile-push", stdout=f"wrote secret EXAMPLE_API_TOKEN\n{closing}\n"
    )

    done = build.make("push-creds")

    assert done.returncode == 0, done.stderr
    assert done.stdout.rstrip().splitlines()[-2:] == [
        "wrote secret EXAMPLE_API_TOKEN",
        closing,
    ]
    assert "the profile is in the container" not in done.stdout


def test_push_creds_names_the_remedies_when_the_push_fails(tmp_path: Path) -> None:
    build = Build(tmp_path)
    a_running_container(build)
    build.python.answer(
        "profile-push",
        returncode=1,
        stderr="ERROR: secret EXAMPLE_API_TOKEN: cannot resolve it from the keychain\n",
    )

    done = build.make("push-creds")

    assert done.returncode != 0
    assert "secret EXAMPLE_API_TOKEN" in done.stderr, (
        "the engine's own message is shown"
    )
    assert f"make creds-init PROFILE={PROFILE}" in done.stderr
    assert f"make push-creds PROFILE={PROFILE}" in done.stderr


def test_push_creds_without_a_container_says_how_to_make_one_and_pushes_nothing(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)

    done = build.make("push-creds")

    assert done.returncode != 0
    assert f"No container for profile '{PROFILE}'" in done.stderr
    assert build.pushes() == []


@pytest.mark.parametrize("kind", ["ec2", "ssh"])
def test_push_creds_pushes_the_same_way_into_a_container_on_a_remote_engine(
    tmp_path: Path, kind: str
) -> None:
    kit = StubKit(tmp_path)
    python = StandInPython(tmp_path, PROFILE_COMMANDS, watching=kit.devcontainer.log)
    answer_a_build(kit)
    kit.docker.answer("ps", "-aq", stdout=f"{CONTAINER}\n")
    root = checkout(tmp_path, SHELL_ENV)
    profiles = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    environment = remote_environment(tmp_path, kit, profiles, kind, python)

    done = container_sh(root, "push-creds", environment)

    assert done.returncode == 0, done.stderr
    push = the_one(python.calls("profile-push"), "push")
    assert_ran_as(push, "profile-push", profiles)


# ---------------------------------------------------------------------------
# verify-container
# ---------------------------------------------------------------------------


def test_verify_container_checks_what_the_profile_declares_and_shows_each_result(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_running_container(build)
    build.python.answer(
        "profile-verify", stdout="PASS secret EXAMPLE_API_TOKEN\nPASS aws config\n"
    )

    done = build.make("verify-container")

    assert done.returncode == 0, done.stderr
    verify = the_one(build.python.calls("profile-verify"), "verify")
    assert_ran_as(verify, "profile-verify", build.profiles)
    passed = [line for line in done.stdout.splitlines() if line.startswith("PASS ")]
    assert passed == ["PASS secret EXAMPLE_API_TOKEN", "PASS aws config"]


def test_verify_container_fails_naming_each_failed_item(tmp_path: Path) -> None:
    build = Build(tmp_path)
    a_running_container(build)
    build.python.answer(
        "profile-verify",
        returncode=1,
        stdout="PASS aws config\n",
        stderr="FAIL secret EXAMPLE_API_TOKEN: is missing\nFAIL git include stanza: is "
        "missing\n",
    )

    done = build.make("verify-container")

    assert done.returncode != 0
    assert "FAIL secret EXAMPLE_API_TOKEN: is missing" in done.stderr
    assert "FAIL git include stanza: is missing" in done.stderr
    assert "named above, and what to run for it is under the count" in done.stderr, (
        "the footer sends the reader to the lines above it and to the remedy under the "
        "count"
    )
    assert f"make profile-diff PROFILE={PROFILE}" in done.stderr
    assert "make push-creds" not in done.stderr, (
        "which command fixes an item is the engine's to say, so the script names none "
        "of its own"
    )
    assert "make rebuild" not in done.stderr
    assert "push the profile again" not in done.stderr.lower(), (
        "nor does it tell the reader to push, which cannot fix every item"
    )


def test_verify_container_prints_the_remedy_the_engine_printed_and_adds_none(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_running_container(build)
    remedy = (
        "For bundle aws: only a rebuild applies it, then check again:\n"
        f"  make rebuild PROFILE={PROFILE}\n"
    )
    build.python.answer(
        "profile-verify",
        returncode=1,
        stderr="FAIL bundle aws: 'aws' is not in the container\n1 check "
        f"failed\n{remedy}",
    )

    done = build.make("verify-container")

    assert done.returncode != 0
    assert remedy in done.stderr, "the engine's own words reach the person unchanged"
    assert f"make push-creds PROFILE={PROFILE}" not in done.stderr


def test_verify_container_without_a_container_says_so_and_checks_nothing(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)

    done = build.make("verify-container")

    assert done.returncode != 0
    assert f"No container for profile '{PROFILE}'" in done.stderr
    assert build.python.calls("profile-verify") == []


# ---------------------------------------------------------------------------
# profile-diff
# ---------------------------------------------------------------------------


def test_profile_diff_prints_sections_and_names_over_a_stand_in_for_the_collector(
    tmp_path: Path,
) -> None:
    """The real command, the real engine, and an answer from the container as the
    collector gives it: one name per line, the bundles the container records and the
    tooling ref it was built from."""
    build = Build(tmp_path, answered=("profile-push", "profile-verify", "creds-init"))
    a_running_container(build)
    build.kit.docker.answer(
        "exec",
        "sh",
        "-s",
        stdout=(
            f"secret OLD_SECRET\nbundles {','.join(DEFAULT_BUNDLES)}\n"
            "tool devcontainer--v2.0.0\n"
        ),
    )

    done = build.make("profile-diff")

    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    entries = [line for line in lines if line[:1] in "+~-"]
    assert all(DIFF_LINE.match(line) for line in entries), entries
    assert "+ secrets EXAMPLE_API_TOKEN" in lines
    assert "+ secrets ZAI_API_KEY" in lines
    assert "+ files .git-credentials" in lines
    assert "- secrets OLD_SECRET" in lines
    assert f"- tool ref (needs a rebuild: make rebuild PROFILE={PROFILE})" in lines
    collector = [call for call in build.kit.docker.calls() if "sh" in call.argv]
    assert collector, "the collector was run in the container"
    assert collector[0].argv[:5] == ("exec", "-i", "-u", USER, CONTAINER)


def test_profile_diff_of_a_container_recording_no_bundles_says_a_rebuild_records_them(
    tmp_path: Path,
) -> None:
    """An answer with no `bundles` line is a container built before the record
    existed."""
    build = Build(tmp_path, answered=("profile-push", "profile-verify", "creds-init"))
    a_running_container(build)
    build.kit.docker.answer("exec", "sh", "-s", stdout="secret OLD_SECRET\n")

    done = build.make("profile-diff")

    assert done.returncode == 0, done.stderr
    assert (
        f"~ bundles (not recorded) (needs a rebuild: make rebuild PROFILE={PROFILE}, "
        "which records it)"
    ) in done.stdout.splitlines()


def test_profile_diff_without_a_container_says_so(tmp_path: Path) -> None:
    build = Build(tmp_path, answered=("profile-push", "profile-verify", "creds-init"))

    done = build.make("profile-diff")

    assert done.returncode != 0
    assert f"No container for profile '{PROFILE}'" in done.stderr


# ---------------------------------------------------------------------------
# the targets that read, and creds-init
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("target", "subcommand"),
    [
        ("verify-container", "profile-verify"),
        ("profile-diff", "profile-diff"),
        ("creds-init", "creds-init"),
    ],
)
def test_a_target_that_writes_nothing_to_the_container_accepts_an_unsaved_profile(
    tmp_path: Path, target: str, subcommand: str
) -> None:
    """Checking an edit before it is committed is what a person does with these
    three."""
    build = Build(tmp_path)
    a_running_container(build)
    path = profile_file(build.profiles)
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    done = build.make(target)

    assert done.returncode == 0, done.stderr
    assert len(build.python.calls(subcommand)) == 1


def test_creds_init_stores_what_the_selected_profile_declares(tmp_path: Path) -> None:
    build = Build(tmp_path)

    done = build.make("creds-init", CREDS_INIT_ARGS="--stdin EXAMPLE_API_TOKEN")

    assert done.returncode == 0, done.stderr
    init = the_one(build.python.calls("creds-init"), "init")
    assert (
        Path(init.value_of("--profile-file")).resolve()
        == profile_file(build.profiles).resolve()
    )
    assert init.value_of("--stdin") == "EXAMPLE_API_TOKEN", (
        "the caller's arguments pass through"
    )


# ---------------------------------------------------------------------------
# the build and `up`
# ---------------------------------------------------------------------------


def test_a_build_pushes_the_profile_once_after_the_container_is_up(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)

    done = build.make("build")

    assert done.returncode == 0, done.stderr
    push = the_one(build.pushes(), "push")
    assert_ran_as(push, "profile-push", build.profiles, BUILT_CONTAINER)
    assert push.seen.count("up") == 1, "the push came after the one `devcontainer up`"
    assert push.seen[-1] == "up", (
        "and after nothing the build runs on the engine but the up"
    )
    assert build.python.calls("profile-verify") == []


def test_a_build_that_could_not_bring_the_container_up_pushes_nothing(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    build.kit.devcontainer.answer(
        "up", returncode=1, stderr="the stand-in refuses to build\n"
    )

    done = build.make("build")

    assert done.returncode != 0
    assert build.pushes() == []


def test_a_build_whose_push_fails_fails_and_names_the_command_that_repeats_it(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    build.python.answer(
        "profile-push",
        returncode=1,
        stderr="ERROR: secret EXAMPLE_API_TOKEN: cannot resolve it from the keychain\n",
    )

    done = build.make("build")

    assert done.returncode != 0
    assert "secret EXAMPLE_API_TOKEN" in done.stderr
    assert f"make push-creds PROFILE={PROFILE}" in done.stderr, (
        "the container is up; push again"
    )
    assert f"make creds-init PROFILE={PROFILE}" in done.stderr


def test_up_on_a_container_that_exists_pushes_the_profile_and_builds_nothing(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_running_container(build)

    done = build.make("up", SKIP_VSCODE_SERVER_SEED="1")

    assert done.returncode == 0, done.stderr
    push = the_one(build.pushes(), "push")
    assert_ran_as(push, "profile-push", build.profiles)
    assert [
        call for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)
    ] == []


@pytest.mark.parametrize("command", ["push-creds", "verify", "profile-diff"])
def test_a_profile_command_run_without_the_selection_make_exports_is_refused(
    tmp_path: Path, command: str
) -> None:
    """The script is reached through make, which selects the profile. Run on its own it
    has none to push, check or diff, and says which command to run instead."""
    kit = StubKit(tmp_path)
    python = StandInPython(tmp_path, PROFILE_COMMANDS, watching=kit.devcontainer.log)
    answer_a_build(kit)
    kit.docker.answer("ps", "-aq", stdout=f"{CONTAINER}\n")
    root = checkout(tmp_path, SHELL_ENV)
    profiles = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    environment = remote_environment(tmp_path, kit, profiles, "ec2", python)
    for name in ("PROFILE", "PROFILE_FILE"):
        del environment[name]

    done = container_sh(root, command, environment)

    assert done.returncode != 0
    assert "PROFILE=<name>" in done.stderr
    assert python.calls() == []
