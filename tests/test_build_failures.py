"""What a build that cannot finish leaves behind, and what it says.

A build that fails after it has made a volume leaves a volume the next build refuses, so the
checks that can be made before anything is created come first, and a failure after the volume was
made removes it. These cases run the real `make` over a disposable checkout
(`tests/build_support.py`) with stand-ins for `docker`, `devcontainer` and `code` first on PATH
(`tests/docker_stub.py`), so what they observe is what a build asked of an engine, and in which
order. No engine is reached.

- A local build with no `shell.env` is refused before it creates or seeds a volume, and so is a
  build whose configuration the devcontainer CLI cannot read (decision D21).
- A failed seed removes the volume it made, and says whether it could, naming the volume and the
  command that removes it when it could not.
- A build whose `.devcontainer` has changes lists the paths git reports and offers each remedy,
  whatever the paths are (decision D20).
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from build_support import CLAUDE_VOLUME, PROFILE, WORKSPACE_VOLUME, Build, engine_changes
from superseded_terms import hits_in


def _up_calls(build: Build) -> list[str]:
    """Every `devcontainer up` the run made."""
    return [call.line for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)]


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
    assert retried.returncode == 0, "nothing was left behind for the retry to be refused for"
    assert len(_up_calls(build)) == 1


@pytest.mark.skipif(
    os.geteuid() == 0, reason="root reads every file, so no mode makes one unreadable"
)
def test_a_local_build_with_an_unreadable_shell_env_is_refused_before_a_volume_is_created(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    (build.root / "shell.env").chmod(0)

    refused = build.make("build")

    assert refused.returncode != 0
    assert "shell.env" in refused.stderr, refused.stderr
    assert engine_changes(build.kit) == []


def test_a_build_whose_configuration_cannot_be_read_creates_no_volume(tmp_path: Path) -> None:
    build = Build(tmp_path)
    build.kit.devcontainer.answer(
        "read-configuration", returncode=1, stderr="the configuration is broken\n"
    )

    refused = build.make("build")

    assert refused.returncode != 0
    assert "could not read" in refused.stderr, refused.stderr
    assert engine_changes(build.kit) == [], "the configuration is read before any volume is made"
    assert _up_calls(build) == []


def test_a_claude_volume_that_cannot_be_given_to_vscode_leaves_no_workspace_volume(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer("run", "chown", returncode=1, stderr="the engine cannot write it\n")

    refused = build.make("build")

    assert refused.returncode != 0
    assert "could not be given to vscode" in refused.stderr, refused.stderr
    created = [line for line in engine_changes(build.kit) if line.startswith("volume create")]
    assert [line.split()[-1] for line in created] == [CLAUDE_VOLUME], (
        "the workspace volume is made only once the Claude volume is ready, so a failure to "
        "prepare it leaves no half-built workspace volume for the retry to be refused for"
    )


# ---------------------------------------------------------------------------
# a seed that fails removes its volume, and says whether it could
# ---------------------------------------------------------------------------

# The two docker runs of a local seed that can fail after the volume was made, by the words that
# tell them apart: the clone reads its script from standard input, shell.env is written by `sh -c`.
SEED_STEPS = {
    "the clone": ("run", "sh", "-s"),
    "the write of shell.env": ("run", "sh", "-c"),
}


def _removals_of(build: Build) -> list[str]:
    """Every volume the run asked the engine to remove, in order."""
    return [line.split()[-1] for line in engine_changes(build.kit) if line.startswith("volume rm ")]


@pytest.mark.parametrize("step", sorted(SEED_STEPS))
def test_a_seed_that_fails_and_cannot_remove_its_volume_says_so(tmp_path: Path, step: str) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer(*SEED_STEPS[step], returncode=1, stderr="the seed failed\n")
    build.kit.docker.answer("volume", "rm", returncode=1, stderr="Error: engine unreachable\n")

    done = build.make("build")

    assert done.returncode != 0
    said = done.stdout + done.stderr
    assert "was removed" not in said, "the volume is still there, so it is not said to be gone"
    assert f"{WORKSPACE_VOLUME} could not be removed" in said, said
    assert f"docker volume rm {WORKSPACE_VOLUME}" in said, "the command that removes it is named"
    assert "engine unreachable" in said, "and so is what the engine said"
    assert _removals_of(build) == [WORKSPACE_VOLUME], "the removal was attempted, once"


@pytest.mark.parametrize("step", sorted(SEED_STEPS))
def test_a_seed_that_fails_removes_its_volume_and_says_it_did(tmp_path: Path, step: str) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer(*SEED_STEPS[step], returncode=1, stderr="the seed failed\n")

    done = build.make("build")

    assert done.returncode != 0
    assert _removals_of(build) == [WORKSPACE_VOLUME]
    assert f"{WORKSPACE_VOLUME} was removed" in done.stdout + done.stderr
    assert "could not be removed" not in done.stdout + done.stderr


def test_a_build_that_finishes_removes_no_volume_when_the_script_ends(tmp_path: Path) -> None:
    """The volume is unfinished only until the seed is done, and a finished one is the build's."""
    build = Build(tmp_path)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-600:]
    assert _removals_of(build) == [], "the volume the build made is the container's workspace"
    assert "was removed" not in done.stdout + done.stderr


# ---------------------------------------------------------------------------
# D20. a .devcontainer with changes names its paths and each remedy, whatever they are
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "names",
    [
        pytest.param(("left.json", "left-too.map"), id="two files an earlier release made"),
        pytest.param(("has a space.txt", "nested/inside.txt"), id="a space and a folder"),
    ],
)
def test_a_build_refused_for_untracked_files_lists_them_and_offers_commit_delete_and_force(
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
    assert f"make build PROFILE={PROFILE} FORCE=1" in text
    assert text.index("commit") < text.index("FORCE=1") and text.index("delete") < text.index(
        "FORCE=1"
    ), "the deliberate build is the last resort, after the two that leave the config as it is"
    assert hits_in(text) == [], "the message names nothing a profile superseded"
    assert engine_changes(build.kit) == [], "the refusal came before anything was made"


def test_deleting_what_the_refusal_listed_lets_the_build_through(tmp_path: Path) -> None:
    build = Build(tmp_path)
    leftover = build.root / ".devcontainer" / f"left-{uuid.uuid4().hex}.json"
    leftover.write_text("{}\n", encoding="utf-8")
    assert build.make("build").returncode != 0

    leftover.unlink()
    built = build.make("build")

    assert built.returncode == 0, built.stderr[-600:]
