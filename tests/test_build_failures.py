"""What a build that cannot finish leaves behind, and what it says.

A build that fails after it has made a volume leaves a volume the next build refuses, so
the checks that can be made before anything is created come first, and a failure after
the volume was made removes it. These cases run the real `make` over a disposable
checkout (`tests/build_support.py`) with stand-ins for `docker`, `devcontainer` and
`code` first on PATH (`tests/docker_stub.py`), so what they observe is what a build
asked of an engine, and in which order. No engine is reached.

- A local build with no `shell.env` is refused before it creates or seeds a volume, and
  so is a build whose configuration the devcontainer CLI cannot read (decision D21).
- A failed seed removes the volume it made, and says whether it could, naming the volume
  and the command that removes it when it could not.
- A build that ends before a container exists for the profile removes the volume it
  seeded, so its retry is accepted. One that ends with a container keeps the volume the
  container mounts and names the command that replaces both. The exit removes only a
  volume this build created (decision D27).
- A build whose `.devcontainer` has changes lists the paths git reports and offers each
  remedy, whatever the paths are (decision D20).
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from build_support import (
    CLAUDE_VOLUME,
    NO_SUCH_VOLUME,
    PROFILE,
    PROJECT,
    WORKSPACE_VOLUME,
    Build,
    engine_changes,
)
from superseded_terms import hits_in
from test_container_lifecycle import CONTAINER, a_container

# The profile's own VS Code volumes, which a build makes beside the Claude volume
# before it seeds the workspace volume.
SERVER_VOLUME = f"vscode-server-{PROJECT}-{PROFILE}"
EXTENSIONS_VOLUME = f"vscode-extensions-cache-{PROJECT}-{PROFILE}"


def _up_calls(build: Build) -> list[str]:
    """Every `devcontainer up` the run made."""
    return [
        call.line for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)
    ]


# ---------------------------------------------------------------------------
# D21. every check a build can make comes before the first volume is made
# ---------------------------------------------------------------------------


def test_a_local_build_with_no_shell_env_is_refused_before_a_volume_is_created(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    shell_env = build.root / "shell.env"
    shell_env.unlink()

    refused = build.make("build")

    assert refused.returncode != 0
    assert str(shell_env) in refused.stderr, refused.stderr
    assert "make init" in refused.stderr, "the way to make the file is named"
    assert engine_changes(build.kit) == [], "no volume was created, seeded or removed"
    assert _up_calls(build) == []

    shell_env.write_text("# back again\n", encoding="utf-8")
    retried = build.make("build")
    assert retried.returncode == 0, (
        "nothing was left behind for the retry to be refused for"
    )
    assert len(_up_calls(build)) == 1


@pytest.mark.skipif(
    os.geteuid() == 0, reason="root reads every file, so no mode makes one unreadable"
)
def test_local_build_with_an_unreadable_shell_env_is_refused_before_a_volume_is_created(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    (build.root / "shell.env").chmod(0)

    refused = build.make("build")

    assert refused.returncode != 0
    assert "shell.env" in refused.stderr, refused.stderr
    assert engine_changes(build.kit) == []


def test_a_build_whose_configuration_cannot_be_read_creates_no_volume(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    build.kit.devcontainer.answer(
        "read-configuration", returncode=1, stderr="the configuration is broken\n"
    )

    refused = build.make("build")

    assert refused.returncode != 0
    assert "could not read" in refused.stderr, refused.stderr
    assert engine_changes(build.kit) == [], (
        "the configuration is read before any volume is made"
    )
    assert _up_calls(build) == []


def test_a_claude_volume_that_cannot_be_given_to_vscode_leaves_no_workspace_volume(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer(
        "run", "chown", returncode=1, stderr="the engine cannot write it\n"
    )

    refused = build.make("build")

    assert refused.returncode != 0
    assert "could not be given to vscode" in refused.stderr, refused.stderr
    created = [
        line for line in engine_changes(build.kit) if line.startswith("volume create")
    ]
    assert [line.split()[-1] for line in created] == [CLAUDE_VOLUME], (
        "the workspace volume is made only once the Claude volume is ready, so a "
        "failure to prepare it leaves no half-built workspace volume for the retry to "
        "be refused for"
    )


# ---------------------------------------------------------------------------
# a seed that fails removes its volume, and says whether it could
# ---------------------------------------------------------------------------

# The two docker runs of a local seed that can fail after the volume was made, by the
# words that tell them apart: the clone reads its script from standard input, shell.env
# is written by `sh -c`.
SEED_STEPS = {
    "the clone": ("run", "sh", "-s"),
    "the write of shell.env": ("run", "sh", "-c"),
}


def _removals_of(build: Build) -> list[str]:
    """Every volume the run asked the engine to remove, in order."""
    return [
        line.split()[-1]
        for line in engine_changes(build.kit)
        if line.startswith("volume rm ")
    ]


@pytest.mark.parametrize("step", sorted(SEED_STEPS))
def test_a_seed_that_fails_and_cannot_remove_its_volume_says_so(
    tmp_path: Path, step: str
) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer(*SEED_STEPS[step], returncode=1, stderr="the seed failed\n")
    build.kit.docker.answer(
        "volume", "rm", returncode=1, stderr="Error: engine unreachable\n"
    )

    done = build.make("build")

    assert done.returncode != 0
    said = done.stdout + done.stderr
    assert "was removed" not in said, (
        "the volume is still there, so it is not said to be gone"
    )
    assert f"{WORKSPACE_VOLUME} could not be removed" in said, said
    assert f"docker volume rm {WORKSPACE_VOLUME}" in said, (
        "the command that removes it is named"
    )
    assert "engine unreachable" in said, "and so is what the engine said"
    assert _removals_of(build) == [WORKSPACE_VOLUME], "the removal was attempted, once"


@pytest.mark.parametrize("step", sorted(SEED_STEPS))
def test_a_seed_that_fails_removes_its_volume_and_says_it_did(
    tmp_path: Path, step: str
) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer(*SEED_STEPS[step], returncode=1, stderr="the seed failed\n")

    done = build.make("build")

    assert done.returncode != 0
    assert _removals_of(build) == [WORKSPACE_VOLUME]
    assert f"{WORKSPACE_VOLUME} was removed" in done.stdout + done.stderr
    assert "could not be removed" not in done.stdout + done.stderr


def test_a_build_that_finishes_removes_no_volume_when_the_script_ends(
    tmp_path: Path,
) -> None:
    """The volume is unfinished until the container is up, and then it is the
    container's."""
    build = Build(tmp_path)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-600:]
    assert _removals_of(build) == [], (
        "the volume the build made is the container's workspace"
    )
    assert "was removed" not in done.stdout + done.stderr
    assert "was kept" not in done.stdout + done.stderr, (
        "a build that finished has nothing to say"
    )


# ---------------------------------------------------------------------------
# D27. a build that ends before a container exists removes the volume it seeded
# ---------------------------------------------------------------------------


def _workspace_volume_is_held_from_its_creation_to_its_removal(build: Build) -> None:
    """The engine holds the workspace volume from the call that creates it until the one
    that removes it, so a second run sees what the first left."""
    build.kit.docker.answer(
        "volume",
        "inspect",
        WORKSPACE_VOLUME,
        after=("docker", "volume", "create", WORKSPACE_VOLUME),
        until=("volume", "rm", WORKSPACE_VOLUME),
    )


def _the_first_up_fails(build: Build) -> None:
    """`devcontainer up` fails the first time it runs and succeeds every time after."""
    build.kit.devcontainer.answer(
        "up", returncode=1, stderr="the image build failed\n", until=("up",)
    )


@pytest.mark.parametrize("retry", ["build", "rebuild", "rebuild-no-cache"])
def test_build_whose_up_fails_before_a_container_exists_leaves_no_volume_and_retry_runs(
    tmp_path: Path, retry: str
) -> None:
    build = Build(tmp_path)
    _workspace_volume_is_held_from_its_creation_to_its_removal(build)
    _the_first_up_fails(build)

    failed = build.make("build")

    said = failed.stdout + failed.stderr
    assert failed.returncode != 0
    assert _removals_of(build) == [WORKSPACE_VOLUME], (
        "the seed this build made is removed"
    )
    assert f"{WORKSPACE_VOLUME} was removed" in said
    assert "could not be removed" not in said
    if retry != "build":
        assert f"make {retry} PROFILE={PROFILE}" in failed.stderr, (
            "the failure names the retry, and the retry is accepted from the state it "
            "leaves"
        )

    retried = build.make(retry)

    assert retried.returncode == 0, retried.stderr[-800:]
    assert len(_up_calls(build)) == 2, (
        "the retry built, and was not refused for a volume"
    )


def test_build_whose_up_fails_after_the_container_exists_keeps_volume_and_names_rebuild(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    _workspace_volume_is_held_from_its_creation_to_its_removal(build)
    _the_first_up_fails(build)
    # The container `up` made before its post-create step failed is there until it is
    # removed.
    build.kit.docker.answer(
        "ps",
        "-aq",
        stdout=f"{CONTAINER}\n",
        after=("docker", "volume", "create", WORKSPACE_VOLUME),
        until=("rm", "-f"),
    )

    failed = build.make("build")

    said = failed.stdout + failed.stderr
    assert failed.returncode != 0
    assert _removals_of(build) == [], (
        "a volume a container mounts is not taken from under it"
    )
    assert f"{WORKSPACE_VOLUME} was kept" in said, said
    assert "could not be removed" not in said
    assert f"make rebuild PROFILE={PROFILE}" in said

    a_container(build)
    rebuilt = build.make("rebuild")

    assert rebuilt.returncode == 0, rebuilt.stderr[-800:]
    assert _removals_of(build) == [WORKSPACE_VOLUME], (
        "the command it named replaced both"
    )
    assert len(_up_calls(build)) == 2


@pytest.mark.parametrize("state", ["a container exists", "no container exists"])
def test_build_that_cannot_ask_if_its_container_exists_names_the_way_on_for_each_answer(
    tmp_path: Path, state: str
) -> None:
    """The engine did not answer, so the run does not know which of two states it left:
    a container of the profile that mounts the volume, or a seed that nothing mounts.
    The command that works differs, and the run names both. The case then runs the one
    its state calls for."""
    build = Build(tmp_path)
    _workspace_volume_is_held_from_its_creation_to_its_removal(build)
    _the_first_up_fails(build)
    # The engine stops answering once the volume exists, and answers again once it is
    # removed.
    volume_removed = ("volume", "rm", WORKSPACE_VOLUME)
    build.kit.docker.answer(
        "ps",
        "-aq",
        returncode=1,
        stderr="Cannot connect to the Docker daemon\n",
        after=("docker", "volume", "create", WORKSPACE_VOLUME),
        until=volume_removed,
    )

    failed = build.make("build")

    said = failed.stdout + failed.stderr
    assert failed.returncode != 0
    assert _removals_of(build) == [], (
        "with the engine not answering nothing is taken for gone"
    )
    assert (
        f"could not tell whether a container of profile '{PROFILE}' exists" in said
    ), said
    assert "Cannot connect to the Docker daemon" in said, (
        "what the engine said is not lost"
    )
    # The failed `devcontainer up` says its own retry above this, so each way on is
    # found by the words that tell it from the other, on a line of its own.
    with_a_container = [
        line
        for line in said.splitlines()
        if "a container of the profile exists" in line
    ]
    with_none = [line for line in said.splitlines() if "none exists" in line]
    assert len(with_a_container) == 1 and len(with_none) == 1, said
    assert f"make rebuild PROFILE={PROFILE}" in with_a_container[0]
    assert "ALLOW_UNPUSHED=1" not in with_a_container[0], (
        "a container is guarded, and the guard runs"
    )
    assert f"make rebuild PROFILE={PROFILE} ALLOW_UNPUSHED=1" in with_none[0]

    # The engine answers again, and holds no container until the first removal of the
    # volume.
    build.kit.docker.answer("ps", "-aq", until=volume_removed)
    if state == "a container exists":
        a_container(build)
        done = build.make("rebuild")
    else:
        refused = build.make("rebuild")
        assert refused.returncode != 0, (
            "the plain command is refused for a volume nothing mounts"
        )
        assert f"make rebuild PROFILE={PROFILE} ALLOW_UNPUSHED=1" in refused.stderr
        assert "ALLOW_UNSAVED" not in refused.stderr, (
            "the refusal names the override that lifts it, and no other"
        )
        done = build.make("rebuild", ALLOW_UNPUSHED="1")

    assert done.returncode == 0, done.stderr[-800:]
    assert _removals_of(build) == [WORKSPACE_VOLUME], (
        "the command the run named replaced both"
    )
    assert len(_up_calls(build)) == 2


def test_a_build_whose_push_fails_has_a_container_and_leaves_its_volume_alone(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    build.python.answer("profile-push", returncode=1, stderr="the push failed\n")

    done = build.make("build")

    said = done.stdout + done.stderr
    assert done.returncode != 0
    assert _removals_of(build) == [], (
        "the container is up, and the volume is its workspace"
    )
    assert "was removed" not in said and "was kept" not in said


# ---------------------------------------------------------------------------
# D27. the exit removes a volume this build created, and no other
# ---------------------------------------------------------------------------


def test_volume_that_appears_between_the_check_and_create_is_refused_and_not_removed(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    # The build finds no volume when it checks, and the volume is there by the time it
    # creates it: another build, or a hand, made it in between. The clone then fails, as
    # it does in a folder that is not empty.
    build.kit.docker.answer("volume", "inspect", WORKSPACE_VOLUME)
    build.kit.docker.answer(
        "volume",
        "inspect",
        WORKSPACE_VOLUME,
        returncode=1,
        stderr=NO_SUCH_VOLUME,
        until=("run", "chown"),
    )
    build.kit.docker.answer(
        *SEED_STEPS["the clone"], returncode=1, stderr="not an empty folder\n"
    )

    done = build.make("build")

    said = done.stdout + done.stderr
    assert done.returncode != 0
    assert _removals_of(build) == [], (
        "the volume was not made by this build, so it is not removed"
    )
    created = [
        line for line in engine_changes(build.kit) if line.startswith("volume create")
    ]
    assert [line.split()[-1] for line in created] == [
        CLAUDE_VOLUME,
        SERVER_VOLUME,
        EXTENSIONS_VOLUME,
    ], (
        "the workspace volume is refused before the build creates or fills it, and "
        "only the volumes a build makes before the seed are there"
    )
    assert f"volume '{WORKSPACE_VOLUME}' appeared" in said, said


def test_a_volume_create_that_fails_leaves_nothing_to_remove(tmp_path: Path) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer(
        "volume", "create", WORKSPACE_VOLUME, returncode=1, stderr="no space left\n"
    )

    done = build.make("build")

    assert done.returncode != 0
    assert _removals_of(build) == [], "a volume that was never made is not removed"
    assert "no space left" in done.stdout + done.stderr


# ---------------------------------------------------------------------------
# the override configuration is a temporary file of one run
# ---------------------------------------------------------------------------


def _override_files_in(folder: Path) -> list[str]:
    """The override configurations a run left in the folder it was given as `TMPDIR`."""
    return sorted(path.name for path in folder.glob("devcontainer-override.*"))


def _configuration_reads(build: Build) -> int:
    """How many times the run asked the devcontainer CLI to read the configuration."""
    calls = build.kit.devcontainer.calls()
    return len([call for call in calls if call.argv[:1] == ("read-configuration",)])


@pytest.mark.parametrize("target", ["build", "rebuild"])
def test_the_override_configuration_is_made_once_and_removed_when_the_run_ends(
    tmp_path: Path, target: str
) -> None:
    build = Build(tmp_path)
    temporary = tmp_path / "temporary"
    temporary.mkdir()

    done = build.make(target, TMPDIR=str(temporary))

    assert done.returncode == 0, done.stderr[-600:]
    assert _configuration_reads(build) == 1, (
        "a rebuild makes it ahead of its teardown, and the build that follows finds it "
        "made"
    )
    assert build.override(), "the file existed while devcontainer up ran"
    assert _override_files_in(temporary) == [], "and it is removed when the script ends"


def test_the_override_configuration_is_removed_when_the_build_fails(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer(
        *SEED_STEPS["the clone"], returncode=1, stderr="the seed failed\n"
    )
    temporary = tmp_path / "temporary"
    temporary.mkdir()

    done = build.make("build", TMPDIR=str(temporary))

    assert done.returncode != 0
    assert _configuration_reads(build) == 1, "the build got as far as the configuration"
    assert _override_files_in(temporary) == [], (
        "a failed build leaves no configuration behind"
    )


# ---------------------------------------------------------------------------
# D20. a .devcontainer with changes names its paths and each remedy, whatever they are
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "names",
    [
        pytest.param(
            ("left.json", "left-too.map"), id="two files an earlier release made"
        ),
        pytest.param(
            ("has a space.txt", "nested/inside.txt"), id="a space and a folder"
        ),
    ],
)
def test_build_refused_for_untracked_files_lists_them_and_offers_commit_delete_force(
    tmp_path: Path, names: tuple[str, ...]
) -> None:
    build = Build(tmp_path)
    sentinel = uuid.uuid4().hex
    for name in names:
        path = build.root / ".devcontainer" / f"{sentinel}-{name}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8")

    refused = build.make("build")

    assert refused.returncode != 0
    assert ".devcontainer has uncommitted changes" in refused.stderr, refused.stderr
    for name in names:
        assert f"{sentinel}-{name.split('/')[0]}" in refused.stderr, (
            f"the path git reports is printed as it is: {name}"
        )
    text = refused.stderr
    assert "commit" in text and "delete" in text, "both remedies are offered"
    assert f"make build PROFILE={PROFILE} ALLOW_UNSAVED=1" in text
    assert "ALLOW_UNPUSHED" not in text, (
        "the refusal names the override that lifts it, and no other"
    )
    assert text.index("commit") < text.index("ALLOW_UNSAVED=1") and text.index(
        "delete"
    ) < text.index("ALLOW_UNSAVED=1"), (
        "the deliberate build is the last resort, after the two that leave the config "
        "as it is"
    )
    assert hits_in(text) == [], "the message names nothing a profile superseded"
    assert engine_changes(build.kit) == [], "the refusal came before anything was made"


def test_deleting_what_the_refusal_listed_lets_the_build_through(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    leftover = build.root / ".devcontainer" / f"left-{uuid.uuid4().hex}.json"
    leftover.write_text("{}\n", encoding="utf-8")
    assert build.make("build").returncode != 0

    leftover.unlink()
    built = build.make("build")

    assert built.returncode == 0, built.stderr[-600:]
