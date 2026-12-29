"""The lifecycle of a built container: check, reopen, clean, rebuild and the server
prune.

Every case runs the real `make` target over a disposable checkout
(`tests/build_support.py`), with stand-ins for `docker`, `devcontainer` and `code` first
on PATH (`tests/docker_stub.py`), so what is observed is what the target asked of an
engine and in which order. No engine, no image and no VS Code are reached.

What these cases pin, one target at a time:

- `check` runs the unpushed-work guard on the local engine as it does on a remote one.
  The guard is `devcontainer_config.workspace_guard` (`tests/test_workspace_guard.py`),
  run in the container from the program that plants this checkout's kit and guard
  beside each other, sent on standard input, so a local container is checked by this
  checkout's copy.
- `reopen` opens the window with `attached-container+`, by the container's name and the
  engine's context, on every engine.
- `rebuild` removes the workspace volume and keeps every volume labeled
  `devcontainer.persist`, the Claude state volume and the profile's two VS Code
  volumes; `clean` removes all three of those and says that it does, and keeps the
  unlabeled pair under `.vscode-server` that a container built before per-profile
  volumes mounts, because other profiles' containers may still mount it.
- A teardown whose image the engine no longer holds says so and finishes, and any
  other refusal to remove an image stops it.
- The prune of VS Code server builds leaves them alone while another container mounts
  the volume they are in.
"""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path

import pytest
from build_support import (
    CLAUDE_VOLUME,
    NO_SUCH_VOLUME,
    PERSIST_LABEL_FORMAT,
    PROFILE,
    PROJECT,
    TOOL_RESOLVE,
    WORKSPACE_VOLUME,
    Build,
    base_configuration,
    command_status,
    container_sh,
    engine_changes,
    head_of,
    make_invocation,
    remote_environment,
)
from conftest import _function_body
from docker_stub import Call, run
from gitfixtures import commit_text
from profile_select_support import git

_ROOT = Path(__file__).resolve().parents[1]
_CONTAINER_SH = _ROOT / ".devcontainer" / "remote-docker" / "container.sh"


def _container_guard_payload() -> str:
    """What `check` sends the container for the guard: the program `cli` builds from
    this checkout."""
    from devcontainer_config.cli import _container_guard_payload as built

    return built()


CONTAINER = "cid123"
CONTAINER_NAME = f"{PROJECT}-{PROFILE}"
IMAGE = "vsc-general-dev-image"
IMAGE_ID = "sha256:" + "0f3c" * 16
WORKSPACE = f"/workspaces/{PROJECT}"
# What an engine says when it cannot be reached, which a call it fails is refused for.
DAEMON_DOWN = "Cannot connect to the Docker daemon at unix:///var/run/docker.sock.\n"
CLAUDE_STATE = "/home/vscode/.claude-state"
SERVER_DIR = "/home/vscode/.vscode-server/bin"
EXTENSIONS_DIR = "/home/vscode/.vscode-server/extensionsCache"
# The profile's own VS Code volumes (issue #108), and the shared pair a container
# built before per-profile volumes mounts.
VSCODE_SERVER_VOLUME = f"vscode-server-{PROJECT}-{PROFILE}"
VSCODE_EXTENSIONS_VOLUME = f"vscode-extensions-cache-{PROJECT}-{PROFILE}"
RELEASE_SERVER_VOLUME = "vscode-server-general-dev"
RELEASE_EXTENSIONS_VOLUME = "vscode-extensions-cache-general-dev"

PROJECT_FILTER = f"label=devcontainer.project={PROJECT}"
PROFILE_FILTER = f"label=devcontainer.profile={PROFILE}"

# The templates the script asks docker with. A rule of the stand-in names the argument
# it answers.
STATE_FORMAT = "{{.State.Status}}"
NAME_FORMAT = "{{.Name}}"
IMAGE_FORMAT = "{{.Config.Image}}"

# The call that finds out whether the engine holds the image a container records: it
# resolves a name, an id or a digest as the removal does, and fails for one the engine
# lacks. A failure is told from an engine that is down by a second call, one that
# succeeds only when the engine answers.
IMAGE_PROBE = ("image", "inspect", IMAGE)
ENGINE_PROBE = ("version",)
MOUNTS_FORMAT = (
    r'{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} '
    r'{{.Destination}}{{"\n"}}{{end}}{{end}}'
)

# The deadline of the guard that a case gives the target: any positive whole number
# does.
GUARD_DEADLINE = "45"

# The most lines of its report that the guard prints, as a case gives it to the target.
GUARD_REPORT_LIMIT = "25"

# What the guard prints when it finds nothing, and when it finds work.
CLEAN_REPORT = f"every repository under {WORKSPACE} is clean and pushed (1 checked):\n"
FOUND_REPORT = (
    f"{WORKSPACE}/repos/other: 1 uncommitted change\n"
    "     M notes.txt\n"
    f"{WORKSPACE}: branch feature has no upstream\n"
)


# ---------------------------------------------------------------------------
# a container to act on
# ---------------------------------------------------------------------------


def a_container(
    build: Build,
    *,
    guard: tuple[int, str, str] = (0, CLEAN_REPORT, ""),
    mounts_claude: bool = True,
) -> None:
    """Answer as an engine does that holds the profile's container, running, with its
    volumes.

    The container is there until it is removed (`rm -f`), and the workspace volume is
    there until it is removed. The persist volume is labeled, and the guard answers as
    `guard` says: its status, what it prints and what it says on stderr. The Claude
    volume exists whether or not the container mounts it (`mounts_claude`).
    """
    docker = build.kit.docker
    docker.answer(
        "ps",
        "-aq",
        PROJECT_FILTER,
        PROFILE_FILTER,
        stdout=f"{CONTAINER}\n",
        until=("rm", "-f"),
    )
    docker.answer("inspect", CONTAINER, STATE_FORMAT, stdout="running\n")
    docker.answer("inspect", CONTAINER, NAME_FORMAT, stdout=f"/{CONTAINER_NAME}\n")
    docker.answer("inspect", CONTAINER, IMAGE_FORMAT, stdout=f"{IMAGE}\n")
    claude_mount = f"{CLAUDE_VOLUME} {CLAUDE_STATE}\n" if mounts_claude else ""
    mounts = (
        f"{WORKSPACE_VOLUME} /workspaces\n"
        f"{claude_mount}"
        f"{VSCODE_SERVER_VOLUME} {SERVER_DIR}\n"
        f"{VSCODE_EXTENSIONS_VOLUME} {EXTENSIONS_DIR}\n"
    )
    docker.answer("inspect", CONTAINER, MOUNTS_FORMAT, stdout=mounts)
    docker.answer(
        "volume", "inspect", WORKSPACE_VOLUME, until=("volume", "rm", WORKSPACE_VOLUME)
    )
    docker.answer("volume", "inspect", CLAUDE_VOLUME)
    docker.answer(
        "volume", "inspect", PERSIST_LABEL_FORMAT, CLAUDE_VOLUME, stdout="claude\n"
    )
    for volume in (VSCODE_SERVER_VOLUME, VSCODE_EXTENSIONS_VOLUME):
        docker.answer("volume", "inspect", volume, until=("volume", "rm", volume))
    docker.answer(
        "volume",
        "inspect",
        PERSIST_LABEL_FORMAT,
        VSCODE_SERVER_VOLUME,
        stdout="vscode-server\n",
    )
    docker.answer(
        "volume",
        "inspect",
        PERSIST_LABEL_FORMAT,
        VSCODE_EXTENSIONS_VOLUME,
        stdout="vscode-extensions-cache\n",
    )
    status, stdout, stderr = guard
    docker.answer("exec", "python3", stdout=stdout, stderr=stderr, returncode=status)


def guard_calls(build: Build) -> list[Call]:
    """Every `docker exec` of a python3 reading its program from standard input."""
    return [
        call
        for call in build.kit.docker.calls()
        if "exec" in call.argv and "python3" in call.argv and "-" in call.argv
    ]


def given_to_the_container(call: Call) -> list[str]:
    """Each `-e` of a `docker exec` before the container: the `NAME=value` it sets."""
    before_the_container = call.argv[: call.argv.index(CONTAINER)]
    return [
        before_the_container[at + 1]
        for at, word in enumerate(before_the_container)
        if word == "-e"
    ]


def removals(build: Build, noun: str) -> list[str]:
    """The names given to `docker <noun> rm`, in order."""
    names: list[str] = []
    for call in build.kit.docker.calls():
        argv = call.argv
        if noun in argv and "rm" in argv[argv.index(noun) :]:
            names.append(argv[-1])
    return names


def orphan_volumes(
    build: Build,
    profile: str = PROFILE,
    *,
    workspace: str | None = "",
    claude: str | None = "claude",
    server: str | None = None,
    extensions: str | None = None,
) -> None:
    """Answer as an engine does that holds the volumes of `profile` and no container of
    it.

    `workspace`, `claude`, `server` and `extensions` are the `devcontainer.persist`
    label each volume carries (an empty one is no label), or `None` for a volume the
    engine does not hold. A volume is there until it is removed (`volume rm`).
    """
    docker = build.kit.docker
    held = (
        (f"{PROJECT}-{profile}", workspace),
        (f"{PROJECT}-{profile}-claude", claude),
        (f"vscode-server-{PROJECT}-{profile}", server),
        (f"vscode-extensions-cache-{PROJECT}-{profile}", extensions),
    )
    for volume, label in held:
        if label is None:
            continue
        removed = ("volume", "rm", volume)
        docker.answer("volume", "inspect", volume, until=removed)
        docker.answer(
            "volume",
            "inspect",
            PERSIST_LABEL_FORMAT,
            volume,
            stdout=f"{label}\n",
            until=removed,
        )


def stages(build: Build) -> list[str]:
    """What the run did to the engine, in order, as the words of each call after the
    context."""
    return [line.removeprefix("--context stub-local ") for _, line in build.timeline()]


# ---------------------------------------------------------------------------
# 9. check runs on the local engine, and refuses what the guard finds
# ---------------------------------------------------------------------------


def test_check_runs_on_the_local_engine(tmp_path: Path) -> None:
    build = Build(tmp_path)
    a_container(build)

    done = build.make("check")

    assert done.returncode == 0, done.stderr[-600:]
    calls = guard_calls(build)
    assert len(calls) == 1, f"the guard ran once, in the container: {stages(build)!r}"
    assert calls[0].argv == (
        "exec",
        "-i",
        "-u",
        "vscode",
        CONTAINER,
        "python3",
        "-I",
        "-",
        WORKSPACE,
    )
    assert calls[0].stdin == _container_guard_payload(), (
        "the program carries this checkout's kit and guard, on standard input"
    )
    assert "clean and pushed" in done.stdout


def test_check_hands_the_guard_the_deadline_the_environment_holds(
    tmp_path: Path,
) -> None:
    """`docker exec` carries nothing of this machine's environment into the container
    unless it is given each variable with `-e`, so the target that the person runs
    with a variable set is what puts it in the guard's environment."""
    build = Build(tmp_path)
    a_container(build)

    done = build.make("check", WORKSPACE_GUARD_GIT_TIMEOUT_SECONDS=GUARD_DEADLINE)

    assert done.returncode == 0, done.stderr[-600:]
    (call,) = guard_calls(build)
    assert given_to_the_container(call) == [
        f"WORKSPACE_GUARD_GIT_TIMEOUT_SECONDS={GUARD_DEADLINE}"
    ]
    assert call.argv[call.argv.index(CONTAINER) :] == (
        CONTAINER,
        "python3",
        "-I",
        "-",
        WORKSPACE,
    )


def test_check_hands_the_guard_the_report_limit_the_environment_holds(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)

    done = build.make("check", WORKSPACE_GUARD_REPORT_LIMIT=GUARD_REPORT_LIMIT)

    assert done.returncode == 0, done.stderr[-600:]
    (call,) = guard_calls(build)
    assert given_to_the_container(call) == [
        f"WORKSPACE_GUARD_REPORT_LIMIT={GUARD_REPORT_LIMIT}"
    ]


def test_check_names_what_the_guard_found_and_fails(tmp_path: Path) -> None:
    build = Build(tmp_path)
    a_container(build, guard=(1, FOUND_REPORT, ""))

    done = build.make("check")

    assert done.returncode != 0
    assert len(guard_calls(build)) == 1
    assert f"{WORKSPACE}/repos/other: 1 uncommitted change" in done.stderr, done.stderr
    assert f"{WORKSPACE}: branch feature has no upstream" in done.stderr
    assert f"make clean PROFILE={PROFILE} ALLOW_UNPUSHED=1" in done.stderr, (
        "the way past it is named"
    )
    assert "ALLOW_UNSAVED" not in done.stderr, (
        "the refusal names the override that lifts it, and no other"
    )


@pytest.mark.parametrize("status", [2, 125])
def test_check_fails_when_the_guard_could_not_look(tmp_path: Path, status: int) -> None:
    build = Build(tmp_path)
    reason = f"the reason {uuid.uuid4().hex}"
    a_container(build, guard=(status, "", f"{reason}\n"))

    done = build.make("check")

    assert done.returncode != 0, (
        "a workspace that could not be looked at is not a clean one"
    )
    assert len(guard_calls(build)) == 1
    assert "could not be inspected" in done.stderr, done.stderr
    assert reason in done.stderr, "what the container said is not lost"
    assert "clean and pushed" not in done.stdout


def test_clean_stops_at_what_the_guard_found_and_removes_nothing(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build, guard=(1, FOUND_REPORT, ""))

    done = build.make("clean")

    assert done.returncode != 0
    assert len(guard_calls(build)) == 1, (
        "the local engine's teardown asks the guard first"
    )
    assert f"{WORKSPACE}/repos/other: 1 uncommitted change" in done.stderr, done.stderr
    assert removals(build, "volume") == [] and "rm -f" not in " ".join(stages(build))


def test_allow_unpushed_is_the_only_way_past_the_guard(tmp_path: Path) -> None:
    build = Build(tmp_path)
    a_container(build, guard=(1, FOUND_REPORT, ""))

    done = build.make("clean", ALLOW_UNPUSHED="1")

    assert done.returncode == 0, done.stderr[-600:]
    assert guard_calls(build) == [], "ALLOW_UNPUSHED=1 does not ask the guard"
    assert "skipping the unpushed-work check" in done.stdout
    assert any(line.startswith("rm -f ") for line in stages(build)), stages(build)


def test_allow_unsaved_never_goes_past_the_workspace_guard(tmp_path: Path) -> None:
    """The override an unsaved profile is built with is not the destructive one: a
    clean given it asks the guard all the same."""
    build = Build(tmp_path)
    a_container(build, guard=(1, FOUND_REPORT, ""))

    done = build.make("clean", ALLOW_UNSAVED="1")

    assert done.returncode != 0
    assert len(guard_calls(build)) == 1, "the guard was asked"
    assert engine_changes(build.kit) == [], "nothing was removed"
    assert "skipping the unpushed-work check" not in done.stdout


# Every value of ALLOW_UNPUSHED that is not the digit 1: the guard is skipped by
# `ALLOW_UNPUSHED=1` and by no other.
NOT_ONE = ("0", "true", "yes", "")
NOT_ONE_IDS = ("0", "true", "yes", "empty")


@pytest.mark.parametrize("allow_unpushed", NOT_ONE, ids=NOT_ONE_IDS)
@pytest.mark.parametrize("target", ["clean", "rebuild"])
def test_no_value_of_allow_unpushed_but_1_goes_past_the_guard(
    tmp_path: Path, target: str, allow_unpushed: str
) -> None:
    build = Build(tmp_path)
    a_container(build, guard=(1, FOUND_REPORT, ""))

    done = build.make(target, ALLOW_UNPUSHED=allow_unpushed)

    assert done.returncode != 0, (
        f"ALLOW_UNPUSHED={allow_unpushed} is not ALLOW_UNPUSHED=1"
    )
    assert len(guard_calls(build)) == 1, (
        "the guard was asked, and what it found stopped the run"
    )
    assert engine_changes(build.kit) == [], "nothing was removed"
    assert "skipping the unpushed-work check" not in done.stdout


# ---------------------------------------------------------------------------
# 10. reopen attaches by name and context, on every engine
# ---------------------------------------------------------------------------


def authority_of(call: Call) -> tuple[str, str, str]:
    """The kind, the hex-encoded authority and the folder of the window a `code` call
    opens."""
    assert call.argv[0] == "--folder-uri", call.argv
    scheme, _, rest = call.argv[1].partition("://")
    assert scheme == "vscode-remote", call.argv
    authority, _, folder = rest.partition("/")
    kind, _, encoded = authority.partition("+")
    return kind, encoded, "/" + folder


def reopen_on(engine: str, tmp_path: Path) -> tuple[Build, str]:
    """A `reopen` run on `engine`, and the context that engine's docker answers to."""
    build = Build(tmp_path)
    a_container(build)
    build.kit.devcontainer.answer(
        "read-configuration",
        stdout=json.dumps(base_configuration(workspaceFolder=WORKSPACE)) + "\n",
    )
    if engine == "local":
        done = build.make("reopen", SKIP_VSCODE_SERVER_SEED="1")
        context = "stub-local"
    else:
        environment = remote_environment(
            tmp_path, build.kit, build.profiles, "ec2", SKIP_VSCODE_SERVER_SEED="1"
        )
        done = container_sh(build.root, "reopen", environment)
        context = "remote-engine-context"
    assert done.returncode == 0, done.stderr[-600:]
    return build, context


@pytest.mark.parametrize("engine", ["local", "remote"])
def test_reopen_uses_attached_container_on_every_engine(
    tmp_path: Path, engine: str
) -> None:
    build, context = reopen_on(engine, tmp_path)

    (opened,) = build.kit.code.calls()
    kind, encoded, folder = authority_of(opened)
    assert kind == "attached-container", (
        "the window attaches to the container by its name"
    )
    assert json.loads(bytes.fromhex(encoded).decode("utf-8")) == {
        "containerName": f"/{CONTAINER_NAME}",
        "settings": {"context": context},
    }
    assert folder == WORKSPACE


def test_what_the_local_branches_were_made_of_is_gone_from_the_script() -> None:
    text = _CONTAINER_SH.read_text(encoding="utf-8")

    reopen = _function_body("rdc_reopen", text=text)
    assert "rdc_backend" not in reopen, "reopen does not branch on the engine"
    assert "REPO_ROOT" not in reopen, (
        "the window is never opened for the folder of this checkout"
    )
    check = _function_body("rdc_check", text=text)
    assert "rdc_backend" not in check and "nothing to check" not in check, (
        "check does not return early for the local engine"
    )


# ---------------------------------------------------------------------------
# 11. rebuild keeps what a profile's state is made of
# ---------------------------------------------------------------------------


def test_rebuild_removes_the_workspace_volume_and_keeps_persist_volumes(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)

    done = build.make("rebuild")

    assert done.returncode == 0, done.stderr[-600:]
    assert removals(build, "volume") == [WORKSPACE_VOLUME], (
        "every volume labeled as state that outlives the container is not removed"
    )
    lines = stages(build)
    gone = next(
        at for at, line in enumerate(lines) if line == f"volume rm {WORKSPACE_VOLUME}"
    )
    built = next(at for at, line in enumerate(lines) if line.startswith("up "))
    assert gone < built, (
        "the workspace volume is removed before the container is built again"
    )
    assert [
        line for line in lines if "volume create" in line and "-claude" in line
    ] == [], "and the build that follows finds the volume it kept"
    assert f"keeping volume {CLAUDE_VOLUME}" in done.stdout
    for volume in (VSCODE_SERVER_VOLUME, VSCODE_EXTENSIONS_VOLUME):
        assert f"keeping volume {volume}" in done.stdout, (
            f"the build keeps {volume}, which holds this profile's editor state"
        )
        assert not any(
            line.startswith("volume create") and line.endswith(volume) for line in lines
        )


def test_a_volume_without_the_label_is_removed_by_a_rebuild(tmp_path: Path) -> None:
    build = Build(tmp_path)
    a_container(build)
    build.kit.docker.answer(
        "volume", "inspect", PERSIST_LABEL_FORMAT, CLAUDE_VOLUME, stdout="\n"
    )
    # The engine no longer holds the volume once the rebuild has removed it, so the
    # build that follows finds none and makes its own, labeled as Claude state.
    build.kit.docker.answer(
        "volume",
        "inspect",
        CLAUDE_VOLUME,
        returncode=1,
        stderr=NO_SUCH_VOLUME,
        after=("docker", "volume", "rm", CLAUDE_VOLUME),
    )

    done = build.make("rebuild")

    assert done.returncode == 0, done.stderr[-600:]
    assert WORKSPACE_VOLUME in removals(build, "volume")
    assert CLAUDE_VOLUME in removals(build, "volume"), (
        "what the label does not name is not kept"
    )
    created = [
        line
        for line in stages(build)
        if line.startswith("volume create") and line.endswith(CLAUDE_VOLUME)
    ]
    assert created == [
        f"volume create --label devcontainer.persist=claude {CLAUDE_VOLUME}"
    ], "and the build that follows makes the volume again, with the label"


def test_rebuild_with_allow_unpushed_and_no_container_removes_the_orphaned_volume_only(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    orphan_volumes(build, server="vscode-server", extensions="vscode-extensions-cache")

    done = build.make("rebuild", ALLOW_UNPUSHED="1")

    assert done.returncode == 0, done.stderr[-600:]
    assert removals(build, "volume") == [WORKSPACE_VOLUME], (
        "a rebuild keeps every volume that holds the profile's state, however it was "
        "left"
    )


def test_a_clean_with_no_container_removes_the_orphaned_vscode_volumes_too(
    tmp_path: Path,
) -> None:
    """A profile whose container is gone still leaves its two VS Code volumes beside
    the workspace and Claude ones, and they hold the server builds and the cached
    packages, which are fetched again and nothing that exists nowhere else, so the
    clean takes them unasked with the Claude state volume and the inventory says so:
    nothing of the profile is left on the engine."""
    build = Build(tmp_path)
    orphan_volumes(build, server="vscode-server", extensions="vscode-extensions-cache")

    done = build.make("clean", ALLOW_UNPUSHED="1")

    assert done.returncode == 0, done.stderr[-600:]
    assert removals(build, "volume") == [
        WORKSPACE_VOLUME,
        CLAUDE_VOLUME,
        VSCODE_SERVER_VOLUME,
        VSCODE_EXTENSIONS_VOLUME,
    ]
    inventory = next(
        line
        for line in done.stdout.splitlines()
        if "removed the orphaned volumes" in line
    )
    for volume in (VSCODE_SERVER_VOLUME, VSCODE_EXTENSIONS_VOLUME):
        assert volume in inventory, f"the inventory names {volume}"


def test_a_clean_refuses_an_orphaned_vscode_volume_that_says_otherwise(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    orphan_volumes(build, server="workspace")

    done = build.make("clean", ALLOW_UNPUSHED="1")

    assert command_status(done) == 1, done.stderr[-800:]
    assert VSCODE_SERVER_VOLUME in done.stderr and "devcontainer.persist" in done.stderr
    assert removals(build, "volume") == [], (
        "every check comes before the first removal, so the volume that says "
        "otherwise leaves the others as they were"
    )


# ---------------------------------------------------------------------------
# D21. a rebuild checks everything a build needs before it removes anything
# ---------------------------------------------------------------------------


def assert_nothing_was_touched(
    build: Build, done: subprocess.CompletedProcess[str]
) -> None:
    """The rebuild failed, and it asked the engine to create, run in or remove
    nothing."""
    assert done.returncode != 0
    assert engine_changes(build.kit) == [], (
        "the container, its volumes and its image are all still there"
    )
    assert [
        call for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)
    ] == []


def test_a_rebuild_with_no_shell_env_removes_nothing(tmp_path: Path) -> None:
    build = Build(tmp_path)
    a_container(build)
    shell_env = build.root / "shell.env"
    shell_env.unlink()

    done = build.make("rebuild", ALLOW_UNPUSHED="1")

    assert_nothing_was_touched(build, done)
    assert str(shell_env) in done.stderr, done.stderr


@pytest.mark.skipif(
    os.geteuid() == 0, reason="root reads every file, so no mode hides one"
)
def test_a_rebuild_with_an_unreadable_shell_env_removes_nothing(tmp_path: Path) -> None:
    build = Build(tmp_path)
    a_container(build)
    (build.root / "shell.env").chmod(0)

    done = build.make("rebuild", ALLOW_UNPUSHED="1")

    assert_nothing_was_touched(build, done)
    assert "shell.env" in done.stderr, done.stderr


def test_a_rebuild_whose_configuration_cannot_be_read_removes_nothing(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)
    build.kit.devcontainer.answer(
        "read-configuration", returncode=1, stderr="the configuration is broken\n"
    )

    done = build.make("rebuild")

    assert_nothing_was_touched(build, done)
    assert "could not read" in done.stderr, done.stderr


def test_a_rebuild_of_an_unsaved_profile_is_refused_before_any_engine_call(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)
    commit_text(
        build.profiles, f"profiles/{PROFILE}/notes.txt", "unpushed\n", "a change"
    )

    done = build.make("rebuild")

    assert done.returncode != 0
    assert "not pushed" in done.stderr, done.stderr
    assert build.timeline() == [], (
        "the profile guard runs before the script that touches an engine"
    )


def test_a_rebuild_given_the_workspace_override_still_selects_guarded(
    tmp_path: Path,
) -> None:
    """The destructive override is not the profile guard's: a rebuild allowed to skip
    the unpushed-work guard is still refused for a profile that is not saved."""
    build = Build(tmp_path)
    a_container(build)
    commit_text(
        build.profiles, f"profiles/{PROFILE}/notes.txt", "unpushed\n", "a change"
    )

    done = build.make("rebuild", ALLOW_UNPUSHED="1")

    assert done.returncode != 0
    assert "not pushed" in done.stderr, done.stderr
    assert build.timeline() == [], (
        "the profile guard runs before the script that touches an engine"
    )


def test_a_rebuild_allowed_an_unsaved_profile_still_asks_the_workspace_guard(
    tmp_path: Path,
) -> None:
    """The chain the blanket made possible: an operator whose profile is not saved is
    told to repeat the build with `ALLOW_UNSAVED=1`, and a rebuild that carries it
    destroys nothing the unpushed-work guard would have refused to destroy. The
    destructive step does not inherit the build's override, and its refusal names
    `ALLOW_UNPUSHED` alone."""
    build = Build(tmp_path)
    a_container(build, guard=(1, FOUND_REPORT, ""))
    commit_text(
        build.profiles, f"profiles/{PROFILE}/notes.txt", "unpushed\n", "a change"
    )

    done = build.make("rebuild", ALLOW_UNSAVED="1")

    assert done.returncode != 0, done.stderr[-800:]
    assert len(guard_calls(build)) == 1, (
        "the destructive step asked the guard, though the build was allowed the "
        "unsaved profile"
    )
    assert engine_changes(build.kit) == [], "nothing was destroyed"
    assert removals(build, "volume") == []
    assert f"make clean PROFILE={PROFILE} ALLOW_UNPUSHED=1" in done.stderr, (
        "the way past the workspace guard is named"
    )
    assert "ALLOW_UNSAVED" not in done.stderr, (
        "the selection passed the unsaved profile, so nothing offers its override here"
    )


def test_a_remote_rebuild_with_no_credential_for_origin_removes_nothing(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)
    git(
        build.root,
        "remote",
        "add",
        "origin",
        "https://git.example.invalid/team/general-dev.git",
    )
    branch = git(build.root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    git(build.root, "update-ref", f"refs/remotes/origin/{branch}", head_of(build.root))
    environment = remote_environment(
        tmp_path, build.kit, build.profiles, "ec2", build.python
    )

    done = container_sh(build.root, "rebuild", environment)

    assert_nothing_was_touched(build, done)
    assert "no git credentials" in done.stderr, done.stderr


@pytest.mark.parametrize("label", ["", "other"], ids=["no label", "another label"])
def test_a_rebuild_refuses_a_claude_volume_it_cannot_keep_before_any_removal(
    tmp_path: Path, label: str
) -> None:
    build = Build(tmp_path)
    orphan_volumes(build, claude=label)

    done = build.make("rebuild", ALLOW_UNPUSHED="1")

    assert command_status(done) == 1, done.stderr[-800:]
    assert CLAUDE_VOLUME in done.stderr, done.stderr
    assert "devcontainer.persist" in done.stderr, done.stderr
    assert removals(build, "volume") == [], (
        "ALLOW_UNPUSHED=1 accepts the loss of the workspace volume, not that loss and "
        "then a "
        "refusal"
    )
    assert_nothing_was_touched(build, done)


@pytest.mark.parametrize(
    ("mounted", "label"),
    [
        pytest.param(True, "other", id="mounted, another label"),
        pytest.param(False, "", id="not mounted, no label"),
        pytest.param(False, "other", id="not mounted, another label"),
    ],
)
def test_a_rebuild_of_a_container_refuses_a_claude_volume_it_cannot_keep_first(
    tmp_path: Path, mounted: bool, label: str
) -> None:
    build = Build(tmp_path)
    a_container(build, mounts_claude=mounted)
    build.kit.docker.answer(
        "volume", "inspect", PERSIST_LABEL_FORMAT, CLAUDE_VOLUME, stdout=f"{label}\n"
    )

    done = build.make("rebuild", ALLOW_UNPUSHED="1")

    assert command_status(done) == 1, done.stderr[-800:]
    assert CLAUDE_VOLUME in done.stderr, done.stderr
    assert "devcontainer.persist" in done.stderr, done.stderr
    assert_nothing_was_touched(build, done)


def test_a_rebuild_whose_label_lookup_of_the_claude_volume_fails_removes_nothing(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)
    build.kit.docker.answer(
        "volume",
        "inspect",
        PERSIST_LABEL_FORMAT,
        CLAUDE_VOLUME,
        returncode=1,
        stderr=DAEMON_DOWN,
    )

    done = build.make("rebuild", ALLOW_UNPUSHED="1")

    assert command_status(done) == 1, done.stderr[-800:]
    assert "not reachable" in done.stderr, done.stderr
    assert_nothing_was_touched(build, done)


def test_a_rebuild_of_a_container_with_no_claude_volume_goes_on_and_makes_one(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build, mounts_claude=False)
    build.kit.docker.answer(
        "volume", "inspect", CLAUDE_VOLUME, returncode=1, stderr=NO_SUCH_VOLUME
    )

    done = build.make("rebuild")

    assert done.returncode == 0, done.stderr[-600:]
    assert removals(build, "volume") == [WORKSPACE_VOLUME], (
        "a volume the engine does not hold is not asked about, and not removed"
    )
    created = [
        line
        for line in stages(build)
        if line.startswith("volume create") and line.endswith(CLAUDE_VOLUME)
    ]
    assert created == [
        f"volume create --label devcontainer.persist=claude {CLAUDE_VOLUME}"
    ], "and the build that follows makes it, with the label"
    assert any(line.startswith("up ") for line in stages(build))


# ---------------------------------------------------------------------------
# 11b. a rebuild of a profile that pins its tooling resolves the ref before it
# destroys anything
# ---------------------------------------------------------------------------

# The release tag the profile pins, and what the resolver says when origin does not hold
# it.
TOOL_REF = "devcontainer--v2.0.0"
REFUSAL = (
    f"ERROR: tool_ref '{TOOL_REF}' is not on origin\nCheck the spelling, or push it.\n"
)


def test_a_pinned_rebuild_asks_the_resolver_once_and_before_it_removes_anything(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=TOOL_REF)
    a_container(build)

    done = build.make("rebuild")

    assert done.returncode == 0, done.stderr[-800:]
    resolutions = build.python.calls(TOOL_RESOLVE)
    assert len(resolutions) == 1, "the whole rebuild asks the resolver once"
    call = resolutions[0]
    assert engine_changes(build.kit, call.before) == [], (
        "the container, its volumes and its image were all still there when the ref "
        "was resolved"
    )
    assert removals(build, "volume") == [WORKSPACE_VOLUME], (
        "and the teardown that followed ran"
    )
    assert any(line.startswith("rm -f ") for line in stages(build)[call.before :])


def test_a_pinned_rebuild_whose_ref_cannot_be_resolved_removes_nothing(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=TOOL_REF)
    a_container(build)
    build.python.answer(TOOL_RESOLVE, returncode=1, stderr=REFUSAL)

    done = build.make("rebuild")

    assert_nothing_was_touched(build, done)
    assert REFUSAL in done.stderr, "the resolver's message is what is printed"
    assert guard_calls(build) == [], (
        "it stopped before the unpushed-work guard was asked"
    )
    assert removals(build, "volume") == []


# ---------------------------------------------------------------------------
# 12. clean removes both, and says so
# ---------------------------------------------------------------------------


def test_clean_removes_both_and_lists_the_persist_volume_in_its_inventory(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)

    done = build.make("clean")

    assert done.returncode == 0, done.stderr[-600:]
    assert removals(build, "volume") == [
        WORKSPACE_VOLUME,
        CLAUDE_VOLUME,
        VSCODE_SERVER_VOLUME,
        VSCODE_EXTENSIONS_VOLUME,
    ], "a clean removes the workspace, the Claude state and the profile's own two "
    "VS Code volumes, and leaves nothing of the profile behind"
    listed = [line for line in done.stdout.splitlines() if CLAUDE_VOLUME in line]
    assert any("devcontainer.persist" in line for line in listed), (
        "the volume that holds state outliving the container is named for what it holds"
    )
    inventory = next(line for line in done.stdout.splitlines() if "torn down" in line)
    for volume in (VSCODE_SERVER_VOLUME, VSCODE_EXTENSIONS_VOLUME):
        assert volume in inventory, (
            f"the inventory names {volume}: {done.stdout[-400:]!r}"
        )


def test_a_clean_of_a_container_built_before_per_profile_volumes_keeps_the_shared_pair(
    tmp_path: Path,
) -> None:
    """A container built by an earlier release mounts the two volumes every profile on
    the engine shared. They carry no `devcontainer.persist` label and are not this
    profile's to take: another profile's container may still mount them, so a clean
    leaves them, names them among what it kept, and the document that says what a
    clean removes says so."""
    build = Build(tmp_path)
    a_container(build)
    mounts = (
        f"{WORKSPACE_VOLUME} /workspaces\n"
        f"{CLAUDE_VOLUME} {CLAUDE_STATE}\n"
        f"{RELEASE_SERVER_VOLUME} {SERVER_DIR}\n"
        f"{RELEASE_EXTENSIONS_VOLUME} {EXTENSIONS_DIR}\n"
    )
    build.kit.docker.answer("inspect", CONTAINER, MOUNTS_FORMAT, stdout=mounts)
    # The shared pair carries no persist label, which the teardown reads to decide.
    for volume in (RELEASE_SERVER_VOLUME, RELEASE_EXTENSIONS_VOLUME):
        build.kit.docker.answer(
            "volume", "inspect", PERSIST_LABEL_FORMAT, volume, stdout="\n"
        )

    done = build.make("clean")

    assert done.returncode == 0, done.stderr[-600:]
    assert removals(build, "volume") == [WORKSPACE_VOLUME, CLAUDE_VOLUME]
    for volume in (RELEASE_SERVER_VOLUME, RELEASE_EXTENSIONS_VOLUME):
        assert volume not in removals(build, "volume"), (
            f"{volume} is the engine's shared pair, not this profile's to remove"
        )
        assert f"keeping volume {volume}" in done.stdout, (
            f"the run says what became of {volume}"
        )


# ---------------------------------------------------------------------------
# 12b. the image of a torn-down container goes only when no other container uses it
# ---------------------------------------------------------------------------

ANCESTOR_FILTER = f"ancestor={IMAGE}"


def removed_images(build: Build) -> list[str]:
    """The names given to `docker rmi`, in order."""
    return [call.argv[-1] for call in build.kit.docker.calls() if "rmi" in call.argv]


def test_the_image_of_a_torn_down_container_is_removed_when_no_other_container_uses_it(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)

    done = build.make("clean")

    assert done.returncode == 0, done.stderr[-600:]
    assert removed_images(build) == [IMAGE]
    lines = stages(build)
    removed = next(at for at, line in enumerate(lines) if line.startswith("rm -f "))
    asked = next(at for at, line in enumerate(lines) if ANCESTOR_FILTER in line)
    dropped = next(at for at, line in enumerate(lines) if line == f"rmi {IMAGE}")
    assert removed < asked < dropped, (
        "the probe comes after this container is gone, so it cannot count the "
        "container it is "
        "for, and before the removal it decides"
    )
    assert "the image was kept" not in done.stdout


def test_the_image_of_a_torn_down_container_is_kept_while_another_container_uses_it(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)
    build.kit.docker.answer("ps", "-aq", ANCESTOR_FILTER, stdout="sibling-id\n")

    done = build.make("clean")

    assert done.returncode == 0, done.stderr[-600:]
    assert removed_images(build) == [], (
        "docker is never asked to remove an image a sibling runs"
    )
    assert "the image was kept (another container still uses it)" in done.stdout
    assert any(line.startswith("rm -f ") for line in stages(build)), (
        "the container still went"
    )


def test_a_rebuild_keeps_the_image_a_sibling_uses_as_a_clean_does(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)
    build.kit.docker.answer("ps", "-aq", ANCESTOR_FILTER, stdout="sibling-id\n")

    done = build.make("rebuild")

    assert done.returncode == 0, done.stderr[-600:]
    assert removed_images(build) == []
    assert "the image was kept (another container still uses it)" in done.stdout


# What an engine says for an image it does not hold, which a name the container
# records can be: the tag was removed, or moved to another image, after it was made.
IMAGE_IN_USE = (
    f"Error response from daemon: conflict: unable to delete {IMAGE_ID} "
    "(cannot be forced) - image has dependent child images\n"
)


def no_such_image(image: str) -> str:
    """What an engine says for an image it does not hold."""
    return f"Error response from daemon: No such image: {image}\n"


def image_gone(build: Build, image: str = IMAGE) -> None:
    """Answer as an engine does that no longer holds the image the container records:
    the name resolves to nothing, and removing it is refused."""
    docker = build.kit.docker
    docker.answer("image", "inspect", image, returncode=1, stderr=no_such_image(image))
    docker.answer("rmi", image, returncode=1, stderr=no_such_image(image))


def recording_the_image_by_id(build: Build) -> None:
    """The container was made from an image that has since lost its tag, so it records
    the id."""
    a_container(build)
    build.kit.docker.answer("inspect", CONTAINER, IMAGE_FORMAT, stdout=f"{IMAGE_ID}\n")


def test_the_image_is_looked_for_before_the_container_is_removed(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)

    done = build.make("clean")

    assert done.returncode == 0, done.stderr[-600:]
    lines = stages(build)
    looked = next(
        (at for at, line in enumerate(lines) if line == " ".join(IMAGE_PROBE)), None
    )
    removed = next(at for at, line in enumerate(lines) if line.startswith("rm -f "))
    assert looked is not None, (
        "the image is asked for by the name the container records"
    )
    assert looked < removed, (
        "an engine that cannot answer is found out before the first removal"
    )


@pytest.mark.parametrize("target", ["clean", "rebuild"])
def test_an_engine_that_fails_to_look_for_the_image_is_not_taken_for_one_without_it(
    tmp_path: Path, target: str
) -> None:
    build = Build(tmp_path)
    a_container(build)
    build.kit.docker.answer(*IMAGE_PROBE, returncode=1, stderr=DAEMON_DOWN)
    build.kit.docker.answer(*ENGINE_PROBE, returncode=1, stderr=DAEMON_DOWN)

    done = build.make(target)

    assert command_status(done) == 1, done.stderr[-800:]
    assert "not reachable" in done.stderr, done.stderr
    assert "already gone" not in done.stdout, "a failed look is not an answer"
    assert_nothing_was_touched(build, done)


@pytest.mark.parametrize("target", ["clean", "rebuild"])
def test_a_teardown_whose_image_is_already_gone_says_so_and_completes(
    tmp_path: Path, target: str
) -> None:
    build = Build(tmp_path)
    a_container(build)
    image_gone(build)

    done = build.make(target)

    assert done.returncode == 0, done.stderr[-600:]
    assert f"image {IMAGE} is already gone" in done.stdout
    assert "the image was already gone" in done.stdout, (
        "the closing line says what became of the image"
    )
    assert removed_images(build) == [], "docker is not asked to remove what it lacks"
    assert not [line for line in stages(build) if ANCESTOR_FILTER in line], (
        "nor is it asked who else uses an image that is not there"
    )
    lines = stages(build)
    assert " ".join(IMAGE_PROBE) in lines, "the engine is asked for the image"
    looked = lines.index(" ".join(IMAGE_PROBE))
    answered = next(
        (at for at, line in enumerate(lines) if line.startswith("version ")), None
    )
    removed = next(at for at, line in enumerate(lines) if line.startswith("rm -f "))
    assert answered is not None, "a failed look is told from a failed engine"
    assert looked < answered < removed, "and that is settled before the first removal"
    assert WORKSPACE_VOLUME in removals(build, "volume"), "the volumes went as well"


def test_an_image_the_container_records_by_id_is_removed_when_the_engine_holds_it(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    recording_the_image_by_id(build)

    done = build.make("clean")

    assert done.returncode == 0, done.stderr[-600:]
    assert f"image inspect {IMAGE_ID}" in stages(build), "the id is resolved as it is"
    assert removed_images(build) == [IMAGE_ID]
    assert "already gone" not in done.stdout


def test_an_image_the_container_records_by_id_is_reported_gone_when_the_engine_lacks_it(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    recording_the_image_by_id(build)
    image_gone(build, IMAGE_ID)

    done = build.make("clean")

    assert done.returncode == 0, done.stderr[-600:]
    assert f"image {IMAGE_ID} is already gone" in done.stdout
    assert removed_images(build) == [], "docker is not asked to remove what it lacks"


def test_a_rebuild_whose_image_is_already_gone_goes_on_to_build(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)
    image_gone(build)

    done = build.make("rebuild")

    assert done.returncode == 0, done.stderr[-600:]
    lines = stages(build)
    gone = next(at for at, line in enumerate(lines) if line.startswith("rm -f "))
    built = next(at for at, line in enumerate(lines) if line.startswith("up "))
    assert gone < built, "the container is built again after the teardown"
    assert "container is up" in done.stdout


@pytest.mark.parametrize("target", ["clean", "rebuild"])
def test_any_other_refusal_to_remove_the_image_still_stops_the_teardown(
    tmp_path: Path, target: str
) -> None:
    build = Build(tmp_path)
    a_container(build)
    build.kit.docker.answer("rmi", IMAGE, returncode=1, stderr=IMAGE_IN_USE)

    done = build.make(target)

    assert command_status(done) == 1, done.stderr[-800:]
    assert "dependent child images" in done.stderr, "docker's own reason is shown"
    assert removed_images(build) == [IMAGE], "the image was held, so it was asked for"
    assert "already gone" not in done.stdout
    assert "torn down" not in done.stdout, (
        "a teardown that stopped is not reported done"
    )
    assert [
        call for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)
    ] == [], "and no build follows it"


SIBLING = "cid456"


def two_containers_on_one_image(build: Build) -> None:
    """Answer as an engine does that holds two containers of the project, of two
    profiles, made from one image.

    The second container is what the first finds when it asks who else uses the image,
    until it is removed.
    """
    docker = build.kit.docker
    containers = ((CONTAINER, "alpha"), (SIBLING, "beta"))
    docker.answer(
        "ps", "-aq", PROJECT_FILTER, stdout="".join(f"{c}\n" for c, _ in containers)
    )
    docker.answer(
        "ps", "-aq", ANCESTOR_FILTER, stdout=f"{SIBLING}\n", until=("rm", "-f", SIBLING)
    )
    for container, profile in containers:
        volume = f"{PROJECT}-{profile}"
        docker.answer("inspect", container, STATE_FORMAT, stdout="running\n")
        docker.answer("inspect", container, NAME_FORMAT, stdout=f"/{volume}\n")
        docker.answer("inspect", container, IMAGE_FORMAT, stdout=f"{IMAGE}\n")
        docker.answer(
            "inspect", container, MOUNTS_FORMAT, stdout=f"{volume} /workspaces\n"
        )
        docker.answer("volume", "inspect", PERSIST_LABEL_FORMAT, volume, stdout="\n")
    docker.answer("exec", "python3", stdout=CLEAN_REPORT)


def clean_every_container(build: Build) -> subprocess.CompletedProcess[str]:
    """`make clean ALL=1 CONFIRM=destroy` over the checkout."""
    argv, environment = make_invocation(
        build.kit, build.root, "clean", "ALL=1", "CONFIRM=destroy"
    )
    return run(argv, environment, cwd=build.root)


def test_a_fleet_clean_keeps_a_shared_image_until_the_last_container_using_it_goes(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    two_containers_on_one_image(build)

    done = clean_every_container(build)

    assert done.returncode == 0, done.stderr[-600:]
    assert removed_images(build) == [IMAGE], "the image is removed once"
    assert (
        done.stdout.count("the image was kept (another container still uses it)") == 1
    )
    lines = stages(build)
    assert lines.index(f"rm -f {SIBLING}") < lines.index(f"rmi {IMAGE}"), (
        "and after the container that still used it is gone"
    )


def test_a_fleet_clean_says_the_shared_image_is_gone_for_each_container_that_used_it(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    two_containers_on_one_image(build)
    image_gone(build)

    done = clean_every_container(build)

    assert done.returncode == 0, done.stderr[-600:]
    assert done.stdout.count(f"image {IMAGE} is already gone") == 2
    assert removed_images(build) == [], "docker is not asked to remove what it lacks"
    assert not [line for line in stages(build) if ANCESTOR_FILTER in line], (
        "nor who else uses it"
    )


def test_clean_with_allow_unpushed_and_no_container_removes_the_orphaned_volumes(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, "alpha", "beta")
    orphan_volumes(build, "alpha")
    orphan_volumes(build, "beta")

    done = build.make("clean", "alpha", ALLOW_UNPUSHED="1")

    assert done.returncode == 0, done.stderr[-600:]
    assert removals(build, "volume") == [f"{PROJECT}-alpha", f"{PROJECT}-alpha-claude"]
    closing = [line for line in done.stdout.splitlines() if "[DONE]" in line]
    assert len(closing) == 1, closing
    assert {f"{PROJECT}-alpha", f"{PROJECT}-alpha-claude"} <= set(closing[0].split()), (
        f"the closing line names what was removed, not that nothing was: {closing!r}"
    )
    assert f"{PROJECT}-beta" not in closing[0]


# ---------------------------------------------------------------------------
# 14. the orphaned workspace volume is the profile's
# ---------------------------------------------------------------------------


def test_orphan_workspace_volume_is_the_profile_volume(tmp_path: Path) -> None:
    build = Build(tmp_path, "alpha", "beta")
    orphan_volumes(build, "alpha", claude=None)
    orphan_volumes(build, "beta", claude=None)

    done = build.make("clean", "beta", ALLOW_UNPUSHED="1")

    assert done.returncode == 0, done.stderr[-600:]
    assert removals(build, "volume") == [f"{PROJECT}-beta"], (
        "the volume is the profile's, whatever branch the checkout is on"
    )
    assert "orphaned workspace volume" in done.stdout


# ---------------------------------------------------------------------------
# 14b. a volume with no container is removed only when nothing in it can be lost
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target", ["clean", "rebuild"])
def test_a_workspace_volume_with_no_container_is_refused_without_allow_unpushed(
    tmp_path: Path, target: str
) -> None:
    build = Build(tmp_path)
    orphan_volumes(build)

    done = build.make(target)

    assert done.returncode != 0, (
        "the guard cannot run without a container, so nothing is removed"
    )
    assert engine_changes(build.kit) == [], (
        "neither volume is removed, the Claude volume included"
    )
    assert [
        call for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)
    ] == []
    assert WORKSPACE_VOLUME in done.stderr, done.stderr
    assert "no container" in done.stderr and "guard" in done.stderr, done.stderr
    assert f"make {target} PROFILE={PROFILE} ALLOW_UNPUSHED=1" in done.stderr, (
        "the way past it is named"
    )
    assert "ALLOW_UNSAVED" not in done.stderr, (
        "the refusal names the override that lifts it, and no other"
    )
    assert "nothing left to remove" not in done.stdout


@pytest.mark.parametrize("allow_unpushed", NOT_ONE, ids=NOT_ONE_IDS)
@pytest.mark.parametrize("target", ["clean", "rebuild"])
def test_no_value_of_allow_unpushed_but_1_removes_an_orphaned_workspace_volume(
    tmp_path: Path, target: str, allow_unpushed: str
) -> None:
    build = Build(tmp_path)
    orphan_volumes(build)

    done = build.make(target, ALLOW_UNPUSHED=allow_unpushed)

    assert done.returncode != 0, (
        f"ALLOW_UNPUSHED={allow_unpushed} is not ALLOW_UNPUSHED=1"
    )
    assert WORKSPACE_VOLUME in done.stderr, done.stderr
    assert engine_changes(build.kit) == [], "neither volume was removed"


def test_allow_unpushed_removes_orphaned_workspace_volume_and_takes_claude_volume_too(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    orphan_volumes(build)

    done = build.make("clean", ALLOW_UNPUSHED="1")

    assert done.returncode == 0, done.stderr[-600:]
    assert removals(build, "volume") == [WORKSPACE_VOLUME, CLAUDE_VOLUME]


def test_an_orphaned_claude_volume_is_removed_without_an_override(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    orphan_volumes(build, workspace=None)

    done = build.make("clean")

    assert done.returncode == 0, done.stderr[-600:]
    assert removals(build, "volume") == [CLAUDE_VOLUME], (
        "a clean takes the Claude volume unasked"
    )
    removing = [
        line
        for line in done.stdout.splitlines()
        if "removing" in line and CLAUDE_VOLUME in line
    ]
    assert len(removing) == 1, done.stdout
    assert "login" in removing[0] and "history" in removing[0], (
        "the line the person reads while it goes says what it holds: " + removing[0]
    )
    assert "only the login" not in done.stdout + done.stderr


def test_nothing_to_remove_is_said_when_no_volume_exists(tmp_path: Path) -> None:
    build = Build(tmp_path)

    done = build.make("clean")

    assert done.returncode == 0, done.stderr[-600:]
    assert engine_changes(build.kit) == []
    assert "nothing left to remove" in done.stdout


@pytest.mark.parametrize(
    "override",
    ["ALLOW_UNSAVED", "ALLOW_UNPUSHED"],
    ids=["allow unsaved", "allow unpushed"],
)
@pytest.mark.parametrize(
    ("held", "refused", "label"),
    [
        pytest.param(
            {"claude": ""}, CLAUDE_VOLUME, "", id="a claude volume with no label"
        ),
        pytest.param(
            {"claude": "other"}, CLAUDE_VOLUME, "other", id="a claude volume labeled so"
        ),
        pytest.param(
            {"workspace": "claude"},
            WORKSPACE_VOLUME,
            "claude",
            id="a labeled workspace",
        ),
    ],
)
def test_a_volume_whose_label_is_not_what_the_removal_expects_is_never_removed(
    tmp_path: Path, held: dict[str, str], refused: str, label: str, override: str
) -> None:
    build = Build(tmp_path)
    orphan_volumes(build, **held)

    done = build.make("clean", **{override: "1"})

    assert done.returncode != 0, (
        "the label check is not a guard an override lifts, and no override removes it"
    )
    assert removals(build, "volume") == [], (
        "nothing is removed, the volume that is not refused too"
    )
    assert refused in done.stderr, done.stderr
    assert "devcontainer.persist" in done.stderr and label in done.stderr, done.stderr


# ---------------------------------------------------------------------------
# 13. the prune leaves a server build alone while another container mounts the volume
# ---------------------------------------------------------------------------

COMMIT = (uuid.uuid4().hex + uuid.uuid4().hex)[:40]
OLD_BUILD = (uuid.uuid4().hex + uuid.uuid4().hex)[:40]


def serving(build: Build, *others: str) -> None:
    """A container whose server volume holds an old build, and `others` mount the volume
    too."""
    docker = build.kit.docker
    build.kit.code.answer("--version", stdout=f"1.99.0\n{COMMIT}\narm64\n")
    docker.answer("exec", 'printf %s "$HOME"', stdout="/home/vscode")
    docker.answer(
        "exec",
        f"ls -1 '{SERVER_DIR}' 2> /dev/null || true",
        stdout=f"{OLD_BUILD}\n{COMMIT}\n",
    )
    docker.answer("exec", "pgrep", returncode=1)
    holders = "".join(f"{name}\n" for name in (CONTAINER_NAME, *others))
    docker.answer("ps", "-a", f"volume={VSCODE_SERVER_VOLUME}", stdout=holders)


def pruned(build: Build) -> list[str]:
    """The paths removed from the server volume, in order."""
    return [
        call.argv[-1]
        for call in build.kit.docker.calls()
        if call.argv[-3:-1] == ("rm", "-rf") and call.argv[-1].startswith(SERVER_DIR)
    ]


def test_prune_skips_while_another_container_mounts_the_volume(tmp_path: Path) -> None:
    build = Build(tmp_path)
    a_container(build)
    serving(build, f"{PROJECT}-other")

    done = build.make("vscode-server")

    assert done.returncode == 0, done.stderr[-600:]
    assert pruned(build) == [], (
        "a build another container may be running is not removed"
    )
    lines = stages(build)
    mount = next(
        at
        for at, line in enumerate(lines)
        if f"inspect {CONTAINER} --format" in line and "Mounts" in line
    )
    holders = [
        at
        for at, line in enumerate(lines)
        if line.startswith("ps ") and f"volume={VSCODE_SERVER_VOLUME}" in line
    ]
    assert len(holders) == 1, "docker is asked once which containers mount the volume"
    assert mount < holders[0], (
        "the volume is the one the container itself mounts at the server path"
    )
    assert f"{PROJECT}-other" in done.stdout, "the run says which container holds it"


def test_prune_removes_an_unused_build_when_no_other_container_mounts_the_volume(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)
    serving(build)

    done = build.make("vscode-server")

    assert done.returncode == 0, done.stderr[-600:]
    assert pruned(build) == [f"{SERVER_DIR}/{OLD_BUILD}"]


def test_a_server_path_with_no_named_volume_behind_it_is_not_pruned(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    a_container(build)
    serving(build)
    without_it = f"{WORKSPACE_VOLUME} /workspaces\n"
    build.kit.docker.answer("inspect", CONTAINER, MOUNTS_FORMAT, stdout=without_it)

    done = build.make("vscode-server")

    assert done.returncode == 0, done.stderr[-600:]
    assert pruned(build) == [], (
        "with no volume to name there is no telling who else uses the builds"
    )
