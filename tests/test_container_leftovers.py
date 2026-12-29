"""What a checkout before profiles left on an engine, listed and removed.

Every container an engine holds that carries the project label and no profile
label, every container under another project name, and every branch-keyed
workspace volume no container mounts is invisible to the profile targets: a
listing that filtered on the pinned project label alone, and a removal that
never runs without a profile. This suite pins the two targets that answer it,
`make list-leftovers` and `make clean-leftovers`, over the stand-in engine
(`tests/docker_stub.py`) and a disposable checkout (`tests/build_support.py`),
so what is observed is what the target asked of an engine and in which order.
No engine, no image and no VS Code are reached.

What these cases pin:

- The listing names each leftover with the command that removes it, and a
  container of a profile, and the volumes a live profile's names select, are in
  no row: the profile label is the line between what the target may remove and
  what it may only name.
- The removal is gated twice, the way `make clean` is: nothing happens without
  `CONFIRM=destroy`, and the unpushed-work guard runs inside each leftover
  container before it goes. A branch-keyed volume no container mounts is work
  nothing has looked at, so it is removed only with `ALLOW_UNPUSHED=1`, the
  same semantic an orphaned workspace volume has always had.
- A container of another project name is listed and never removed: label
  evidence cannot prove it belongs to this project.

The upgrade documentation in `docs/environment-setup.md` points at both
targets; the last case pins that pointer.
"""

from __future__ import annotations

from pathlib import Path

from build_support import (
    CLAUDE_VOLUME,
    PERSIST_LABEL_FORMAT,
    PROFILE,
    PROJECT,
    WORKSPACE_VOLUME,
    Build,
    engine_changes,
)
from docker_stub import STUB_CONTEXT, Call

# The checkout the Makefile runs over is made by `Build`; the docs it holds are
# this repository's, read where they sit in the checkout under test.
_ROOT = Path(__file__).resolve().parents[1]
_RUNBOOK = _ROOT / "docs" / "environment-setup.md"

# The pinned project label value, and one that is not it.
OTHER_PROJECT = "acme"

# The old-style container: the project label of this project, no profile label,
# named for the branch it was built from, as the pre-profile release named them.
OLD_CONTAINER_ID = "oldcontainerid"
OLD_CONTAINER_NAME = f"{PROJECT}-main"
OLD_IMAGE = "old-image"

# The profile's container, on the same engine, that no leftover row may carry.
PROFILE_CONTAINER_ID = "profilecontainerid"
PROFILE_CONTAINER_NAME = f"{PROJECT}-{PROFILE}"

# The other project's container, listed but never removed.
OTHER_CONTAINER_ID = "othercontainerid"
OTHER_CONTAINER_NAME = f"{OTHER_PROJECT}-old"

# The branch-keyed volumes: one the old container mounts, so its teardown takes
# it, and one nothing mounts, which only the override removes.
MOUNTED_VOLUME = OLD_CONTAINER_NAME
ORPHAN_VOLUME = f"{PROJECT}-feature"

# The volumes of the live profile and the engine, which no leftover row names.
SERVER_VOLUME = "vscode-server-general-dev"

# The templates the script asks docker with.
STATE_FORMAT = "{{.State.Status}}"
NAME_FORMAT = "{{.Name}}"
IMAGE_FORMAT = "{{.Config.Image}}"
MOUNTS_FORMAT = (
    r'{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} '
    r'{{.Destination}}{{"\n"}}{{end}}{{end}}'
)

# What the guard prints when it finds nothing, and when it finds work.
CLEAN_REPORT = (
    f"every repository under /workspaces/{PROJECT} is clean and pushed (1 checked):\n"
)
FOUND_REPORT = (
    f"/workspaces/{PROJECT}/repos/other: 1 uncommitted change\n     M notes.txt\n"
)


# ---------------------------------------------------------------------------
# a fixture engine holding the leftovers
# ---------------------------------------------------------------------------


def leftover_lines(*containers: tuple[str, str, str, str, str]) -> str:
    """What `docker ps` answers for `containers`, one tab-separated line each.

    Each tuple is the id, the name, the state and the project label value; the
    profile label is the fifth field, empty for a container built before
    profiles.
    """
    return "".join(
        f"{cid}\t{name}\t{state}\t{project}\t{profile}\n"
        for cid, name, state, project, profile in containers
    )


def answer_a_leftover_container(
    build: Build, *, guard: tuple[int, str, str] = (0, CLEAN_REPORT, "")
) -> None:
    """Answer as an engine does that holds the old-style container, running.

    The container carries this project's label and no profile label, mounts the
    branch-keyed workspace volume of its branch, and answers the guard as
    `guard` says. The profile's container is on the engine too, and must come
    out of no row and no removal.
    """
    docker = build.kit.docker
    docker.answer(
        "ps",
        "-a",
        "--filter",
        "label=devcontainer.project",
        stdout=leftover_lines(
            (OLD_CONTAINER_ID, OLD_CONTAINER_NAME, "running", PROJECT, ""),
            (PROFILE_CONTAINER_ID, PROFILE_CONTAINER_NAME, "running", PROJECT, PROFILE),
        ),
    )
    docker.answer("inspect", OLD_CONTAINER_ID, STATE_FORMAT, stdout="running\n")
    docker.answer(
        "inspect", OLD_CONTAINER_ID, NAME_FORMAT, stdout=f"/{OLD_CONTAINER_NAME}\n"
    )
    docker.answer("inspect", OLD_CONTAINER_ID, IMAGE_FORMAT, stdout=f"{OLD_IMAGE}\n")
    mounts = (
        f"{MOUNTED_VOLUME} /workspaces\n"
        f"{SERVER_VOLUME} /home/vscode/.vscode-server/bin\n"
    )
    docker.answer("inspect", OLD_CONTAINER_ID, MOUNTS_FORMAT, stdout=mounts)
    docker.answer("volume", "inspect", PERSIST_LABEL_FORMAT, SERVER_VOLUME, stdout="\n")
    docker.answer("volume", "ls", stdout=f"{MOUNTED_VOLUME}\n{ORPHAN_VOLUME}\n")
    # The old container mounts the first volume, so it is not a leftover of its
    # own; the second nothing mounts, so the listing names it and the removal
    # refuses it without the override.
    docker.answer(
        "ps",
        "-aq",
        "--filter",
        f"volume={MOUNTED_VOLUME}",
        stdout=f"{OLD_CONTAINER_ID}\n",
    )
    docker.answer(
        "volume",
        "inspect",
        PERSIST_LABEL_FORMAT,
        MOUNTED_VOLUME,
        until=("volume", "rm", MOUNTED_VOLUME),
    )
    docker.answer("image", "inspect", OLD_IMAGE)
    status, stdout, stderr = guard
    docker.answer("exec", "python3", stdout=stdout, stderr=stderr, returncode=status)


def guard_calls(build: Build) -> list[Call]:
    """Every `docker exec` of a python3 reading its program from standard input."""
    return [
        call
        for call in build.kit.docker.calls()
        if "exec" in call.argv and "python3" in call.argv and "-" in call.argv
    ]


def removed_containers(build: Build) -> list[str]:
    """The ids given to `docker rm -f`, in order."""
    return [
        call.argv[-1]
        for call in build.kit.docker.calls()
        if "rm" in call.argv and "-f" in call.argv[call.argv.index("rm") :]
    ]


def removed_volumes(build: Build) -> list[str]:
    """The names given to `docker volume rm`, in order."""
    return [
        call.argv[-1]
        for call in build.kit.docker.calls()
        if "volume" in call.argv and "rm" in call.argv[call.argv.index("volume") :]
    ]


def stages(build: Build) -> list[str]:
    """What the run did to the engine, in order, as the words of each call after the
    context."""
    return [line.removeprefix("--context stub-local ") for _, line in build.timeline()]


def _upgrade_section() -> str:
    """The `Upgrading from before profiles` section of the runbook, as its text."""
    text = _RUNBOOK.read_text(encoding="utf-8")
    start = text.index("## Upgrading from before profiles")
    next_heading = text.find("\n## ", start + 1)
    return text[start : next_heading if next_heading != -1 else len(text)]


# ---------------------------------------------------------------------------
# the inventory
# ---------------------------------------------------------------------------


def test_the_listing_names_each_leftover_with_the_command_that_removes_it(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    answer_a_leftover_container(build)

    done = build.make("list-leftovers")

    assert done.returncode == 0, done.stderr[-600:]
    stdout = done.stdout
    assert f"container {OLD_CONTAINER_NAME}" in stdout, stdout
    assert "no profile label" in stdout, stdout
    assert "make clean-leftovers CONFIRM=destroy" in stdout, stdout
    assert f"volume {ORPHAN_VOLUME}" in stdout, stdout
    assert "make clean-leftovers CONFIRM=destroy ALLOW_UNPUSHED=1" in stdout, stdout
    assert f"container {OTHER_CONTAINER_NAME}" not in stdout, stdout
    assert f"volume {MOUNTED_VOLUME}" not in stdout, (
        "a volume a container mounts goes with that container's teardown, so the "
        f"listing names the container and not it again: {stdout}"
    )
    assert engine_changes(build.kit) == [], "the inventory changes nothing"


def test_the_listing_holds_no_row_for_a_container_a_profile_owns(
    tmp_path: Path,
) -> None:
    """The profile label is the line: a container of a profile, and the volumes its
    profile's names select, are in no row."""
    build = Build(tmp_path)
    answer_a_leftover_container(build)

    done = build.make("list-leftovers")

    assert done.returncode == 0, done.stderr[-600:]
    stdout = done.stdout
    assert PROFILE_CONTAINER_NAME not in stdout, stdout
    assert WORKSPACE_VOLUME not in stdout, stdout
    assert CLAUDE_VOLUME not in stdout, stdout
    assert SERVER_VOLUME not in stdout, stdout


def test_the_listing_names_another_projects_container_with_its_own_command(
    tmp_path: Path,
) -> None:
    """A container under another project name is listed, with the docker command that
    removes it, and no command of this repository's targets."""
    build = Build(tmp_path)
    docker = build.kit.docker
    docker.answer(
        "ps",
        "-a",
        "--filter",
        "label=devcontainer.project",
        stdout=leftover_lines(
            (OTHER_CONTAINER_ID, OTHER_CONTAINER_NAME, "exited", OTHER_PROJECT, "")
        ),
    )
    docker.answer("volume", "ls")

    done = build.make("list-leftovers")

    assert done.returncode == 0, done.stderr[-600:]
    stdout = done.stdout
    assert f"container {OTHER_CONTAINER_NAME}" in stdout, stdout
    assert f"docker --context {STUB_CONTEXT} rm -f {OTHER_CONTAINER_NAME}" in stdout, (
        stdout
    )
    assert "make clean-leftovers" not in stdout, (
        f"no target of this repository removes a container of another project: {stdout}"
    )
    assert engine_changes(build.kit) == []


def test_the_listing_of_an_engine_with_no_leftovers_says_so(tmp_path: Path) -> None:
    build = Build(tmp_path)
    docker = build.kit.docker
    docker.answer("ps", "-a", "--filter", "label=devcontainer.project")
    docker.answer("volume", "ls")

    done = build.make("list-leftovers")

    assert done.returncode == 0, done.stderr[-600:]
    assert "none" in done.stdout, done.stdout
    assert engine_changes(build.kit) == []


# ---------------------------------------------------------------------------
# the removal and its two gates
# ---------------------------------------------------------------------------


def test_the_removal_refuses_without_the_confirmation_and_removes_nothing(
    tmp_path: Path,
) -> None:
    """The engine holds a removable container and no volume, so the only thing that
    can stop this run is the confirmation: without it the guarded teardown would
    proceed."""
    build = Build(tmp_path)
    answer_a_leftover_container(build)
    build.kit.docker.answer("volume", "ls")

    done = build.make("clean-leftovers")

    assert done.returncode != 0
    assert "needs CONFIRM=destroy" in done.stderr, done.stderr
    assert engine_changes(build.kit) == [], "nothing was removed"


def test_the_confirmed_removal_asks_the_guard_and_takes_the_container(
    tmp_path: Path,
) -> None:
    """A leftover container goes through the same guarded teardown a profile's does:
    the guard runs inside it, then the container, its private volumes and its
    image. The profile's container is never a candidate."""
    build = Build(tmp_path)
    answer_a_leftover_container(build)
    build.kit.docker.answer("volume", "ls", stdout=f"{MOUNTED_VOLUME}\n")

    done = build.make("clean-leftovers", CONFIRM="destroy")

    assert done.returncode == 0, done.stderr[-600:]
    calls = guard_calls(build)
    assert len(calls) == 1, f"the guard ran once, in the container: {stages(build)!r}"
    assert removed_containers(build) == [OLD_CONTAINER_ID], stages(build)
    assert removed_volumes(build) == [MOUNTED_VOLUME], stages(build)
    assert PROFILE_CONTAINER_ID not in removed_containers(build), stages(build)
    assert WORKSPACE_VOLUME not in removed_volumes(build), stages(build)


def test_the_guard_stops_the_removal_and_nothing_is_removed(tmp_path: Path) -> None:
    build = Build(tmp_path)
    answer_a_leftover_container(build, guard=(1, FOUND_REPORT, ""))
    build.kit.docker.answer("volume", "ls", stdout=f"{MOUNTED_VOLUME}\n")

    done = build.make("clean-leftovers", CONFIRM="destroy")

    assert done.returncode != 0
    assert len(guard_calls(build)) == 1, (
        "the removal asks the guard before it removes anything"
    )
    assert f"/workspaces/{PROJECT}/repos/other: 1 uncommitted change" in done.stderr, (
        done.stderr
    )
    assert engine_changes(build.kit) == [], "nothing was removed"


def test_an_orphan_branch_volume_is_removed_only_with_the_override(
    tmp_path: Path,
) -> None:
    """A branch-keyed volume nothing mounts is work nothing has looked at, so the run
    refuses it before it removes anything, unless ALLOW_UNPUSHED=1 names it."""
    build = Build(tmp_path)
    answer_a_leftover_container(build)

    done = build.make("clean-leftovers", CONFIRM="destroy")

    assert done.returncode != 0
    assert guard_calls(build) == [], "the refusal comes before any container is touched"
    assert engine_changes(build.kit) == [], "nothing was removed"
    assert ORPHAN_VOLUME in done.stderr, done.stderr
    assert "make clean-leftovers CONFIRM=destroy ALLOW_UNPUSHED=1" in done.stderr, (
        done.stderr
    )


def test_the_override_takes_the_orphan_volume_and_skips_the_guard(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    answer_a_leftover_container(build)

    done = build.make("clean-leftovers", CONFIRM="destroy", ALLOW_UNPUSHED="1")

    assert done.returncode == 0, done.stderr[-600:]
    assert guard_calls(build) == [], "ALLOW_UNPUSHED=1 does not ask the guard"
    assert "skipping the unpushed-work check" in done.stdout
    assert removed_containers(build) == [OLD_CONTAINER_ID], stages(build)
    assert removed_volumes(build) == [MOUNTED_VOLUME, ORPHAN_VOLUME], stages(build)


def test_a_container_of_another_project_is_never_removed(tmp_path: Path) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer(
        "ps",
        "-a",
        "--filter",
        "label=devcontainer.project",
        stdout=leftover_lines(
            (OTHER_CONTAINER_ID, OTHER_CONTAINER_NAME, "exited", OTHER_PROJECT, "")
        ),
    )
    build.kit.docker.answer("volume", "ls")

    done = build.make("clean-leftovers", CONFIRM="destroy", ALLOW_UNPUSHED="1")

    assert done.returncode == 0, done.stderr[-600:]
    assert removed_containers(build) == [], stages(build)
    assert removed_volumes(build) == [], stages(build)
    assert OTHER_CONTAINER_NAME in done.stdout, (
        "the run says what it left as it was: " + done.stdout
    )


def test_a_confirmed_removal_of_an_engine_with_no_leftovers_says_so(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer("ps", "-a", "--filter", "label=devcontainer.project")
    build.kit.docker.answer("volume", "ls")

    done = build.make("clean-leftovers", CONFIRM="destroy")

    assert done.returncode == 0, done.stderr[-600:]
    assert "none" in done.stdout, done.stdout
    assert engine_changes(build.kit) == []


# ---------------------------------------------------------------------------
# the documentation pointer
# ---------------------------------------------------------------------------


def test_the_upgrade_section_points_at_the_leftover_targets_and_the_lint_message(
    tmp_path: Path,
) -> None:
    section = _upgrade_section()

    assert "`make list-leftovers`" in section, section
    assert "`make clean-leftovers ALL=1 CONFIRM=destroy`" in section, section
    assert "CONFIRM=destroy" in section, section
    assert "ALLOW_UNPUSHED=1" in section, section
    assert "delete it" in section, (
        "the private-file message says what to do with the file, and the "
        f"section states it: {section}"
    )
