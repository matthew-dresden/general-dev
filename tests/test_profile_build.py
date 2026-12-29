"""`make build PROFILE=<name>` builds the same way on every engine.

A build selects the profile, guards against a profile that is not saved, seeds the
workspace volume `general-dev-<name>`, the `-claude` volume and the profile's two
VS Code volumes, generates an override
configuration that carries the profile's names, labels and environment, and runs
`devcontainer up` from it. These cases run the real `make` over a disposable checkout of
this repository (`tests/build_support.py`), with stand-ins for `docker`, `devcontainer`
and `code` first on PATH (`tests/docker_stub.py`), so what they observe is what a build
asks of an engine, and in which order. No engine, no image and no network are reached.

The configuration the override carries is the subject of
`tests/test_override_config.py`; here it is read back from what the build handed
`devcontainer up`.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from build_support import (
    BUILT_CONTAINER,
    CLAUDE_VOLUME,
    LOCAL_CONTEXT,
    PERSIST_LABEL_FORMAT,
    PROFILE,
    PROJECT,
    SHELL_ENV,
    SHELL_ENV_VALUE,
    WORKSPACE_VOLUME,
    Build,
    answer_a_build,
    checkout,
    engine_changes,
    head_of,
)
from conftest import _function_body
from docker_stub import Call, StubKit, command_timeout
from gd_kit.executables import resolve_executable
from gitfixtures import commit_text, hermetic_git_env
from profile_select_support import git

_ROOT = Path(__file__).resolve().parents[1]
_CONTAINER_SH = _ROOT / ".devcontainer" / "remote-docker" / "container.sh"
_LIB_SH = _ROOT / ".devcontainer" / "remote-docker" / "lib.sh"
_GUARD_SCRIPTS = _ROOT / ".claude" / "plugins" / "devcontainer" / "scripts"

PROJECT_FILTER = f"label=devcontainer.project={PROJECT}"
UID_GID = "1000:1000"


def _index(timeline: list[tuple[str, str]], command: str, *fragments: str) -> int:
    """The position of the first call of `command` whose argv holds every fragment, in
    order."""
    for position, (name, line) in enumerate(timeline):
        if name != command:
            continue
        found = 0
        for fragment in fragments:
            found = line.find(fragment, found)
            if found < 0:
                break
            found += len(fragment)
        else:
            return position
    raise AssertionError(f"no {command} call holds {fragments!r}: {timeline!r}")


def _is_run(call: Call) -> bool:
    """Whether `call` is a `docker run`, with or without the global flags before the
    verb."""
    return "run" in call.argv[:3]


def _container_text() -> str:
    return _CONTAINER_SH.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 10. a build refuses a container of its own profile and no other
# ---------------------------------------------------------------------------


def test_build_refuses_only_a_container_of_the_same_profile(tmp_path: Path) -> None:
    build = Build(tmp_path, "alpha", "beta")
    # docker's filters narrow one another: a query for the project alone sees alpha's
    # container, and one that also names beta's profile sees nothing. The later rules
    # win, so the narrowest rule that matches a query is the one that answers it.
    build.kit.docker.answer("ps", "-aq", PROJECT_FILTER, stdout="id-alpha\n")
    build.kit.docker.answer(
        "ps",
        "-aq",
        PROJECT_FILTER,
        "label=devcontainer.profile=alpha",
        stdout="id-alpha\n",
    )
    # Beta has no container until its `devcontainer up` has succeeded, as in a first
    # build (`answer_a_build`), so the push that ends the build finds it.
    beta = (PROJECT_FILTER, "label=devcontainer.profile=beta")
    build.kit.docker.answer("ps", "-aq", *beta)
    build.kit.docker.answer(
        "ps", "-aq", *beta, stdout=f"{BUILT_CONTAINER}\n", after=("devcontainer", "up")
    )

    refused = build.make("build", "alpha")
    proceeded = build.make("build", "beta")

    assert refused.returncode != 0, refused.stdout[-300:]
    assert "alpha" in refused.stderr and "already exists" in refused.stderr, (
        refused.stderr
    )
    assert proceeded.returncode == 0, proceeded.stderr[-600:]
    timeline = build.timeline()
    assert _index(timeline, "docker", "volume create", f"{PROJECT}-beta") >= 0
    assert [line for _, line in timeline if f"{PROJECT}-alpha" in line] == [], (
        "the refused build touched nothing of alpha's: it stopped before any volume"
    )
    labels = [
        word
        for at, word in enumerate(build.up().argv)
        if build.up().argv[at - 1] == "--id-label"
    ]
    assert "devcontainer.profile=beta" in labels


# ---------------------------------------------------------------------------
# 11 and 12. the claude volume is made once, labeled, and given to vscode
# ---------------------------------------------------------------------------


def test_claude_volume_is_created_with_the_persist_label_and_given_to_vscode(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-600:]
    timeline = build.timeline()
    created = _index(
        timeline,
        "docker",
        "volume create --label devcontainer.persist=claude ",
        CLAUDE_VOLUME,
    )
    given = _index(timeline, "docker", "run ", f"{CLAUDE_VOLUME}:", f"chown {UID_GID} ")
    started = _index(timeline, "devcontainer", "up ")
    assert created < given < started, (
        "the volume exists and belongs to vscode before the container that mounts it "
        "is created"
    )
    (owner,) = [
        call
        for call in build.kit.docker.calls()
        if _is_run(call)
        and any(word.startswith(f"{CLAUDE_VOLUME}:") for word in call.argv)
    ]
    mount = next(word for word in owner.argv if word.startswith(f"{CLAUDE_VOLUME}:"))
    assert owner.argv[-3:] == ("chown", UID_GID, mount.split(":", 1)[1]), (
        "the seed container gives the mount to vscode, and nothing else is done in it"
    )


def test_an_existing_claude_volume_is_kept_not_recreated(tmp_path: Path) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer("volume", "inspect", CLAUDE_VOLUME)
    build.kit.docker.answer(
        "volume", "inspect", PERSIST_LABEL_FORMAT, CLAUDE_VOLUME, stdout="claude\n"
    )

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-600:]
    lines = [line for _, line in build.timeline()]
    assert [
        line for line in lines if "volume create" in line and "-claude" in line
    ] == [], "a volume that exists is kept with what it holds"
    assert any(
        "volume create" in line and WORKSPACE_VOLUME in line for line in lines
    ), "the build went on to make the workspace volume"
    assert build.up().argv[0] == "up", "and to create the container"


# The profile's own VS Code volumes (issue #108), which a build makes the way it makes
# the Claude state volume: labeled, before the container that mounts them exists, and
# never taken from another owner of the name.
SERVER_VOLUME = f"vscode-server-{PROJECT}-{PROFILE}"
EXTENSIONS_VOLUME = f"vscode-extensions-cache-{PROJECT}-{PROFILE}"


def test_the_vscode_volumes_are_created_with_their_labels_before_the_container_exists(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-600:]
    timeline = build.timeline()
    server = _index(
        timeline,
        "docker",
        "volume create --label devcontainer.persist=vscode-server ",
        SERVER_VOLUME,
    )
    extensions = _index(
        timeline,
        "docker",
        "volume create --label devcontainer.persist=vscode-extensions-cache ",
        EXTENSIONS_VOLUME,
    )
    started = _index(timeline, "devcontainer", "up ")
    assert server < started and extensions < started, (
        "both volumes exist, labeled for what they hold, before the container that "
        "mounts them is created"
    )
    assert [
        call
        for call in build.kit.docker.calls()
        if _is_run(call)
        and any(
            word.startswith(f"{SERVER_VOLUME}:")
            or word.startswith(f"{EXTENSIONS_VOLUME}:")
            for word in call.argv
        )
    ] == [], (
        "the image owns the directories they mount, so no seed container runs for "
        "either one"
    )


def test_an_existing_vscode_volume_is_kept_not_recreated(tmp_path: Path) -> None:
    build = Build(tmp_path)
    for volume, label in (
        (SERVER_VOLUME, "vscode-server"),
        (EXTENSIONS_VOLUME, "vscode-extensions-cache"),
    ):
        build.kit.docker.answer("volume", "inspect", volume)
        build.kit.docker.answer(
            "volume", "inspect", PERSIST_LABEL_FORMAT, volume, stdout=f"{label}\n"
        )

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-600:]
    lines = [line for _, line in build.timeline()]
    for volume in (SERVER_VOLUME, EXTENSIONS_VOLUME):
        assert [
            line for line in lines if "volume create" in line and line.endswith(volume)
        ] == [], f"a volume that exists is kept with what it holds: {volume}"
        assert f"keeping volume {volume}" in done.stdout, (
            f"the run says {volume} was kept"
        )
    assert build.up().argv[0] == "up", "and the build went on to create the container"


@pytest.mark.parametrize(
    ("volume", "wanted"),
    [
        pytest.param(SERVER_VOLUME, "vscode-server", id="the server volume"),
        pytest.param(
            EXTENSIONS_VOLUME, "vscode-extensions-cache", id="the extensions volume"
        ),
    ],
)
def test_a_volume_with_a_vscode_volume_name_that_is_not_labeled_so_is_refused(
    tmp_path: Path, volume: str, wanted: str
) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer("volume", "inspect", volume)
    build.kit.docker.answer(
        "volume", "inspect", PERSIST_LABEL_FORMAT, volume, stdout="workspace\n"
    )

    done = build.make("build")

    assert done.returncode != 0, (
        "a volume not marked as this profile's editor state is not taken for it"
    )
    assert volume in done.stderr and "devcontainer.persist" in done.stderr, done.stderr
    assert f"devcontainer.persist={wanted}" in done.stderr, (
        "it says what the label has to be"
    )
    assert f"docker volume rm {volume}" in done.stderr, (
        "and the command that removes it"
    )


@pytest.mark.parametrize(
    ("label", "found"),
    [
        pytest.param("", "no devcontainer.persist label", id="no label"),
        pytest.param("workspace", "devcontainer.persist=workspace", id="another label"),
    ],
)
def test_a_volume_with_the_claude_volume_name_that_is_not_labeled_so_is_refused(
    tmp_path: Path, label: str, found: str
) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer("volume", "inspect", CLAUDE_VOLUME)
    build.kit.docker.answer(
        "volume", "inspect", PERSIST_LABEL_FORMAT, CLAUDE_VOLUME, stdout=label
    )

    done = build.make("build")

    assert done.returncode != 0, (
        "a volume not marked as Claude state is not taken for it"
    )
    assert CLAUDE_VOLUME in done.stderr and found in done.stderr, done.stderr
    assert "devcontainer.persist=claude" in done.stderr, (
        "it says what the label has to be"
    )
    assert f"docker volume rm {CLAUDE_VOLUME}" in done.stderr, (
        "and the command that removes it"
    )
    assert engine_changes(build.kit) == [], (
        "nothing was handed to vscode, created or removed: the volume belongs to "
        "something else"
    )
    assert [
        call for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)
    ] == [], "and the build stopped before it built anything"


# ---------------------------------------------------------------------------
# 13. every engine builds from an override configuration, with no bind mount
# ---------------------------------------------------------------------------


def test_the_local_engine_uses_an_override_config_and_never_a_bind_mount(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-600:]
    up = build.up()
    assert "--override-config" in up.argv
    labels = [
        up.argv[at + 1] for at, word in enumerate(up.argv) if word == "--id-label"
    ]
    assert sorted(labels) == [
        f"devcontainer.profile={PROFILE}",
        f"devcontainer.project={PROJECT}",
    ]
    assert not any(
        "local_folder" in word or "config_file" in word for word in up.argv
    ), "VS Code is not told which folder this container is for: it attaches by name"
    override = build.override()
    assert (
        override["workspaceMount"]
        == f"source={WORKSPACE_VOLUME},target=/workspaces,type=volume"
    )
    assert "bind" not in json.dumps(override), (
        "nothing in the container is a bind of this checkout"
    )
    assert override["updateRemoteUserUID"] is False, (
        "the files of the volume belong to the image's user, whoever runs the CLI on a "
        "Linux host"
    )
    for call in build.kit.docker.calls():
        for word in call.argv:
            if word.startswith(f"{build.root}:"):
                assert word.endswith(":ro"), (
                    f"the checkout is only ever read by a seed: {call.line}"
                )


def test_what_a_local_build_was_made_of_is_gone_from_the_script() -> None:
    text = _container_text()

    assert "local_folder" not in text
    assert "config_file" not in text
    assert "vscode-remote://" not in _function_body("rdc_build", text=text), (
        "the build side names no VS Code folder URI (reopen is the lifecycle unit's)"
    )


# ---------------------------------------------------------------------------
# 14. the local engine carries shell.env in unchanged
# ---------------------------------------------------------------------------


def test_local_seeds_shell_env_unchanged(tmp_path: Path) -> None:
    build = Build(tmp_path)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-600:]
    seeds = [
        call
        for call in build.kit.docker.calls()
        if call.stdin == SHELL_ENV and f"{WORKSPACE_VOLUME}:" in " ".join(call.argv)
    ]
    assert len(seeds) == 1, (
        "shell.env reaches the workspace volume, byte for byte, on stdin"
    )
    assert _is_run(seeds[0])
    for command, stub in (
        ("docker", build.kit.docker),
        ("devcontainer", build.kit.devcontainer),
        ("code", build.kit.code),
    ):
        for call in stub.calls():
            assert SHELL_ENV_VALUE not in call.line, (
                f"a value of shell.env is in {command}'s argv"
            )
    assert SHELL_ENV_VALUE not in done.stdout + done.stderr


# ---------------------------------------------------------------------------
# 15. a build refuses a profile that is not saved
# ---------------------------------------------------------------------------


def test_build_refuses_an_unpushed_profile_unless_force(tmp_path: Path) -> None:
    build = Build(tmp_path)
    commit_text(
        build.profiles, f"profiles/{PROFILE}/notes.txt", "unpushed\n", "a change"
    )

    refused = build.make("build")
    assert build.timeline() == [], (
        "a profile that is not saved is refused before any engine call"
    )
    allowed = build.make("build", ALLOW_UNSAVED="1")

    assert refused.returncode != 0
    assert "not pushed" in refused.stderr and "ALLOW_UNSAVED=1" in refused.stderr, (
        refused.stderr
    )
    assert "ALLOW_UNPUSHED" not in refused.stderr, (
        "the refusal names the override that lifts it, and no other"
    )
    assert allowed.returncode == 0, allowed.stderr[-600:]
    assert [call.argv[0] for call in build.kit.devcontainer.calls()] == [
        "read-configuration",
        "up",
    ], "only the allowed build reached the devcontainer CLI, and it read and built once"


# ---------------------------------------------------------------------------
# 16. the project is named by the project, never by a folder or a variable
# ---------------------------------------------------------------------------


def test_project_name_is_not_derived_from_the_folder(tmp_path: Path) -> None:
    build = Build(tmp_path)

    done = build.make("build", PROJECT_NAME="some-other-project")

    assert done.returncode == 0, done.stderr[-600:]
    for command, line in build.timeline():
        assert "some-other-project" not in line, f"{command} {line}"
        assert build.root.name not in line.replace(str(build.root), ""), (
            f"{command} {line}"
        )
    assert any(
        PROJECT_FILTER in line
        for command, line in build.timeline()
        if command == "docker"
    ), "the containers are looked up by the pinned project label"

    text = _container_text()
    assert "basename" not in text.split("rdc_read_configuration()")[0], (
        "no name is made from the folder at the top of the script"
    )
    setter = _function_body(
        "rd_set_project_name", text=_LIB_SH.read_text(encoding="utf-8")
    )
    assert '-z "${PROJECT_NAME:-}"' not in setter, (
        "the environment cannot change the project name"
    )


def without_project_name(environment: dict[str, str]) -> dict[str, str]:
    """`environment` as a process that was given no name for the project would see
    it."""
    return {key: value for key, value in environment.items() if key != "PROJECT_NAME"}


@pytest.mark.parametrize("given", [{}, {"PROJECT_NAME": "named-by-the-environment"}])
def test_the_pinned_project_name_replaces_the_environments_and_reaches_every_child(
    given: dict[str, str],
) -> None:
    script = (
        f'source "{_LIB_SH}"\n'
        "rd_set_project_name\n"
        "printf '%s\\n' \"$PROJECT_NAME\"\n"
        'sh -c \'printf "%s\\n" "$PROJECT_NAME"\'\n'
    )

    done = subprocess.run(
        [resolve_executable("bash"), "-c", script],
        capture_output=True,
        text=True,
        env={**without_project_name(hermetic_git_env(os.environ)), **given},
        check=False,
        timeout=command_timeout(),
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [PROJECT, PROJECT], (
        "the setter's own process and a child it starts both see the pinned name"
    )


# ---------------------------------------------------------------------------
# the build is one path: seeded from the checkout, carried through the seam
# ---------------------------------------------------------------------------


def _seed_run(build: Build) -> Call:
    """The `docker run` that clones the checkout into the workspace volume."""
    seeds = [
        call
        for call in build.kit.docker.calls()
        if _is_run(call)
        and f"{WORKSPACE_VOLUME}:" in " ".join(call.argv)
        and call.stdin is not None
        and "clone" in call.stdin
    ]
    assert len(seeds) == 1, [call.line for call in build.kit.docker.calls()]
    return seeds[0]


def _seeded_clone(
    tmp_path: Path, build: Build, *, path_first: Path | None = None
) -> tuple[Path, Call]:
    """Build over `build`'s checkout, run the seed it handed the engine, return the
    clone and call.

    The seed is a script on the seed container's standard input. The stand-in docker
    cannot run it, so the case runs it itself, with the container's paths pointed at a
    sandbox. A folder given as `path_first` is searched for commands before the rest of
    PATH is.

    The script reaches `sh -s` as a file on its standard input, not through a pipe this
    process writes. A shell reads its script as it runs it, so a pipe write is stuck
    while the shell waits on `git clone`, and `git clone` waits on a stderr pipe this
    process drains only after the write. On macOS a new pipe can hold as little as 512
    bytes, and then the three wait on one another, and the timeout of `subprocess.run`
    cannot end a write.
    """
    sandbox = tmp_path / "sandbox"
    workspaces = sandbox / "workspaces"
    workspaces.mkdir(parents=True)
    done = build.make(
        "build",
        CONTAINER_WORKSPACES_ROOT=str(workspaces),
        CLONE_SOURCE_MOUNT=str(build.root),
        CONTAINER_UID_GID=f"{os.getuid()}:{os.getgid()}",
    )
    assert done.returncode == 0, done.stderr[-600:]

    seed = _seed_run(build)
    assert seed.stdin is not None
    path = os.environ["PATH"]
    if path_first is not None:
        path = f"{path_first}{os.pathsep}{path}"
    script = tmp_path / "seed.sh"
    script.write_text(seed.stdin, encoding="utf-8")
    # sh is looked up on the seed's own PATH (the one the seed run is given), the way
    # the child's exec would; nothing found is a failure, not a fall-back.
    sh = shutil.which("sh", path=path)
    if sh is None:
        raise FileNotFoundError(f"sh was not found on {path}")
    with script.open("rb") as script_on_stdin:
        ran = subprocess.run(
            [sh, "-s"],
            stdin=script_on_stdin,
            capture_output=True,
            text=True,
            env=hermetic_git_env({"PATH": path, "HOME": str(sandbox)}),
            check=False,
            timeout=command_timeout(),
        )
    assert ran.returncode == 0, ran.stderr[-600:]
    return workspaces / PROJECT, seed


def _with_origin(build: Build) -> tuple[str, str, str]:
    """Give the checkout an origin it last saw at its commit: the URL, the branch, that
    commit.

    The branch tracks its counterpart on origin, as a branch that was pushed with `-u`
    does.
    """
    origin = "https://git.example.invalid/team/general-dev.git"
    git(build.root, "remote", "add", "origin", origin)
    branch = git(build.root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    pushed_commit = head_of(build.root)
    git(build.root, "update-ref", f"refs/remotes/origin/{branch}", pushed_commit)
    git(build.root, "branch", f"--set-upstream-to=origin/{branch}", branch)
    return origin, branch, pushed_commit


def _branches(root: Path) -> list[str]:
    """The names of the local branches of the repository at `root`."""
    return git(root, "branch", "--list", "--format=%(refname:short)").split()


def test_the_local_workspace_is_cloned_from_the_checkout_so_an_unpushed_commit_travels(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    origin, branch, pushed_commit = _with_origin(build)
    commit_text(
        build.root, "work/unpushed.txt", "not on origin yet\n", "work in progress"
    )

    cloned, seed = _seeded_clone(tmp_path, build)

    assert (cloned / "work" / "unpushed.txt").read_text(
        encoding="utf-8"
    ) == "not on origin yet\n"
    assert git(cloned, "remote", "get-url", "origin").strip() == origin
    assert git(cloned, "rev-parse", f"origin/{branch}").strip() == pushed_commit, (
        "origin/<branch> is what the checkout last knew of the real origin, so the "
        "commit that is not on it still shows as not pushed"
    )
    assert git(cloned, "rev-list", "--count", f"origin/{branch}..HEAD").strip() == "1"
    assert git(cloned, "rev-parse", "--abbrev-ref", "HEAD").strip() == branch
    mounts = [word for word in seed.argv if word.startswith(f"{build.root}:")]
    assert mounts == [f"{build.root}:{build.root}:ro"], (
        "the checkout is mounted read-only"
    )


def _upstream_of(root: Path, branch: str) -> str | None:
    """The upstream `branch` of the repository at `root` tracks, or `None` when it
    tracks none."""
    done = subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "rev-parse",
            "--abbrev-ref",
            f"{branch}@{{upstream}}",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=command_timeout(),
    )
    return done.stdout.strip() if done.returncode == 0 else None


def _local_only_branch(build: Build, name: str) -> str:
    """A branch of the checkout with one commit nothing else holds, left checked out
    elsewhere."""
    current = git(build.root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    git(build.root, "checkout", "-q", "-b", name)
    commit = commit_text(
        build.root, f"work/{name}.txt", f"only on {name}\n", f"work on {name}"
    )
    git(build.root, "checkout", "-q", current)
    return commit


def _a_pushed_checkout_with_other_local_branches(build: Build) -> str:
    """A checkout whose branch is fully pushed and that has three other local branches.

    `stale-merged` has no upstream and every commit it holds is on origin, `renamed`
    tracks the branch under another name, and `feature-unpushed` is local only with a
    commit of its own: the branches an ordinary checkout has. Returns the name of the
    branch that is checked out.
    """
    _, branch, _ = _with_origin(build)
    commit_text(build.root, "work/one.txt", "one\n", "one")
    pushed = commit_text(build.root, "work/two.txt", "two\n", "two")
    git(build.root, "update-ref", f"refs/remotes/origin/{branch}", pushed)
    git(build.root, "branch", "--no-track", "stale-merged", "HEAD~1")
    git(build.root, "branch", "--track", "renamed", f"origin/{branch}")
    _local_only_branch(build, "feature-unpushed")
    return branch


def _guard_over(cloned: Path) -> subprocess.CompletedProcess[str]:
    """The unpushed-work guard run for real over the folder that holds the clone.

    It is the module the container runs, from this checkout
    (`devcontainer_config.workspace_guard`), started as a process with the folder as
    its one argument, over a clone the seed script made. Only the scripts directory is
    on the path, so the gd_kit it starts git through arrives by its own bootstrap.
    """
    environment = hermetic_git_env(
        {
            "PATH": os.environ["PATH"],
            "HOME": str(cloned.parent.parent),
            "PYTHONPATH": str(_GUARD_SCRIPTS),
        }
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "devcontainer_config.workspace_guard",
            str(cloned.parent),
        ],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
        timeout=command_timeout(),
    )


def test_the_clone_holds_the_branch_that_is_checked_out_and_no_other_local_branch(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    branch = _a_pushed_checkout_with_other_local_branches(build)

    cloned, _ = _seeded_clone(tmp_path, build)

    assert _branches(cloned) == [branch], (
        "the other branches of the checkout are not carried: what is not on origin "
        "stays work the Mac holds, and is not a branch the guard in the container "
        "reads as unpushed"
    )
    assert git(cloned, "rev-parse", "--abbrev-ref", "HEAD").strip() == branch
    assert _upstream_of(cloned, branch) == f"origin/{branch}"
    assert git(
        cloned, "for-each-ref", "--format=%(refname)", "refs/remotes/origin"
    ) == (f"refs/remotes/origin/{branch}\n"), (
        "the remote-tracking refs are the real origin's, not the branches of the "
        "checkout"
    )


def test_the_guard_finds_a_clone_of_a_pushed_checkout_clean_whatever_its_other_branches(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    _a_pushed_checkout_with_other_local_branches(build)
    cloned, _ = _seeded_clone(tmp_path, build)

    guarded = _guard_over(cloned)

    assert guarded.returncode == 0, (
        "a checkout with nothing unpushed on its branch makes a container whose guard "
        "is clean: " + guarded.stdout + guarded.stderr
    )


def test_a_checkout_with_no_origin_is_cloned_with_the_branch_that_is_out_and_no_other(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    branch = git(build.root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    _local_only_branch(build, "feature-unpushed")

    cloned, _ = _seeded_clone(tmp_path, build)

    assert _branches(cloned) == [branch]
    assert git(cloned, "remote").split() == [], "there is no remote to name, as before"


def test_an_unpushed_commit_on_the_checked_out_branch_is_work_the_guard_finds(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    _with_origin(build)
    commit_text(
        build.root, "work/unpushed.txt", "not on origin yet\n", "work in progress"
    )
    cloned, _ = _seeded_clone(tmp_path, build)

    guarded = _guard_over(cloned)

    assert guarded.returncode == 1, guarded.stdout + guarded.stderr
    assert "holds 1 commit(s) that no remote ref contains" in guarded.stdout, (
        guarded.stdout
    )


# ---------------------------------------------------------------------------
# D31. the checked-out branch has the upstream the checkout has, or none
# ---------------------------------------------------------------------------


def _checkout_branch(build: Build, name: str, *, own_commit: bool) -> None:
    """The checkout moves to a new branch made from the commit origin holds, that tracks
    nothing.

    With `own_commit` the branch also holds a commit that nothing else does.
    """
    git(build.root, "checkout", "-q", "--no-track", "-b", name)
    if own_commit:
        commit_text(
            build.root, f"work/{name}.txt", f"only on {name}\n", f"work on {name}"
        )


def _branch_line(root: Path, branch: str) -> str:
    """The line `git branch -vv` prints for `branch`: its commit and what it tracks, if
    anything."""
    lines = [
        line
        for line in git(root, "branch", "-vv").splitlines()
        if f" {branch} " in line
    ]
    assert len(lines) == 1, git(root, "branch", "-vv")
    return lines[0]


@pytest.mark.parametrize(
    "own_commit", [False, True], ids=["no commit of its own", "one commit"]
)
def test_a_checked_out_branch_never_pushed_has_no_upstream_and_the_guard_says_so(
    tmp_path: Path, own_commit: bool
) -> None:
    """The clone gives a branch an upstream of its own name, and the seed then replaces
    the refs that upstream names with the checkout's. A branch the checkout never pushed
    has none of its own, and a clone that names one reads as a branch that lost its
    upstream, which is false."""
    build = Build(tmp_path)
    _with_origin(build)
    _checkout_branch(build, "fresh-branch", own_commit=own_commit)

    cloned, _ = _seeded_clone(tmp_path, build)

    assert _upstream_of(cloned, "fresh-branch") is None
    assert "[" not in _branch_line(cloned, "fresh-branch"), git(cloned, "branch", "-vv")
    guarded = _guard_over(cloned)
    assert guarded.returncode == 1, (
        "a branch that was never pushed is work that is nowhere else"
    )
    assert "branch fresh-branch has no upstream" in guarded.stdout, guarded.stdout
    assert "no longer exists" not in guarded.stdout, guarded.stdout
    assert (
        "holds 1 commit(s) that no remote ref contains" in guarded.stdout
    ) is own_commit


def test_a_checked_out_branch_that_tracks_another_name_keeps_that_upstream(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    _, base, _ = _with_origin(build)
    git(build.root, "checkout", "-q", "--track", "-b", "renamed", f"origin/{base}")

    cloned, _ = _seeded_clone(tmp_path, build)

    assert _upstream_of(cloned, "renamed") == f"origin/{base}"
    assert _branch_line(cloned, "renamed").count(f"[origin/{base}]") == 1, _branch_line(
        cloned, "renamed"
    )
    guarded = _guard_over(cloned)
    assert guarded.returncode == 0, guarded.stdout + guarded.stderr


def test_a_pushed_checked_out_branch_has_its_own_upstream_and_the_guard_is_clean(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    _, branch, _ = _with_origin(build)

    cloned, _ = _seeded_clone(tmp_path, build)

    assert _upstream_of(cloned, branch) == f"origin/{branch}"
    assert f"[origin/{branch}]" in _branch_line(cloned, branch), git(
        cloned, "branch", "-vv"
    )
    guarded = _guard_over(cloned)
    assert guarded.returncode == 0, guarded.stdout + guarded.stderr


def _git_that_finds_the_checkout_owned_by_another_user(
    folder: Path, checkout: Path
) -> Path:
    """A folder whose `git` runs as if another user owned `checkout`, and the real git
    otherwise.

    The seed container reads the checkout through a read-only mount that its own user
    does not own, and git refuses to work in a repository like that unless
    `safe.directory` names it. Git treats every repository it opens as owned by someone
    else when `GIT_TEST_ASSUME_DIFFERENT_OWNER` is 1, which would refuse the seed's own
    clone too, so the stand-in sets it for a command that starts in the checkout
    (`-C <checkout>`), the seed's reads of the checkout's configuration.
    """
    real_git = shutil.which("git")
    assert real_git is not None, "git is on PATH"
    folder.mkdir()
    stand_in = folder / "git"
    stand_in.write_text(
        "#!/bin/sh\n"
        "previous=\n"
        'for word in "$@"; do\n'
        f'  if [ "$previous" = -C ] && [ "$word" = {shlex.quote(str(checkout))} ]; '
        "then\n"
        "    GIT_TEST_ASSUME_DIFFERENT_OWNER=1\n"
        "    export GIT_TEST_ASSUME_DIFFERENT_OWNER\n"
        "  fi\n"
        '  previous="$word"\n'
        "done\n"
        f'exec {shlex.quote(real_git)} "$@"\n',
        encoding="utf-8",
    )
    stand_in.chmod(0o755)
    return folder


def test_the_upstream_of_a_checkout_that_another_user_owns_is_still_read(
    tmp_path: Path,
) -> None:
    """Git answers `config --get` in a repository it will not trust with exit 1 and no
    text, which reads as a branch with no upstream: every pushed branch would lose its
    upstream in the seed container, where the checkout is a mount that another user
    owns. The reads carry `-c safe.directory`, and this is the case that fails when one
    of them does not."""
    build = Build(tmp_path)
    _, branch, _ = _with_origin(build)
    foreign = _git_that_finds_the_checkout_owned_by_another_user(
        tmp_path / "foreign", build.root
    )
    environment = hermetic_git_env({"PATH": os.environ["PATH"], "HOME": str(tmp_path)})
    key = f"branch.{branch}.remote"
    refused = subprocess.run(
        [str(foreign / "git"), "-C", str(build.root), "config", "--get", key],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
        timeout=command_timeout(),
    )
    trusted = subprocess.run(
        [str(foreign / "git"), "-c", f"safe.directory={build.root}"]
        + ["-C", str(build.root), "config", "--get", key],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
        timeout=command_timeout(),
    )
    assert (refused.returncode, refused.stdout) == (1, ""), (
        "this git does not treat the checkout as another user's, so the case proves "
        "nothing: " + refused.stderr
    )
    assert (trusted.returncode, trusted.stdout.strip()) == (0, "origin"), trusted.stderr

    cloned, _ = _seeded_clone(tmp_path, build, path_first=foreign)

    assert _upstream_of(cloned, branch) == f"origin/{branch}", git(
        cloned, "branch", "-vv"
    )
    assert f"[origin/{branch}]" in _branch_line(cloned, branch), git(
        cloned, "branch", "-vv"
    )
    guarded = _guard_over(cloned)
    assert guarded.returncode == 0, guarded.stdout + guarded.stderr


def _checkout_a_branch_a_tag_is_named_like(
    build: Build, name: str, *, tracks: str | None
) -> None:
    """The checkout moves to the branch `name`, and a tag of the same name points at its
    tip.

    Git writes the branch as `heads/<name>` wherever it shortens a ref the tag also
    matches. The branch tracks `tracks` on origin, or nothing when that is `None`.
    """
    if tracks is None:
        git(build.root, "checkout", "-q", "--no-track", "-b", name)
    else:
        git(build.root, "checkout", "-q", "--track", "-b", name, f"origin/{tracks}")
    git(build.root, "tag", name)


def test_a_branch_that_a_tag_is_named_like_and_that_was_never_pushed_has_no_upstream(
    tmp_path: Path,
) -> None:
    """`git symbolic-ref --short` prints `heads/<name>` for it, which no configuration
    key matches, so the seed skipped its upstream step and the clone kept an upstream
    that does not exist."""
    build = Build(tmp_path)
    _with_origin(build)
    _checkout_a_branch_a_tag_is_named_like(build, "fresh-tagged", tracks=None)

    cloned, _ = _seeded_clone(tmp_path, build)

    assert _upstream_of(cloned, "fresh-tagged") is None, git(cloned, "branch", "-vv")
    assert "[" not in _branch_line(cloned, "fresh-tagged"), git(cloned, "branch", "-vv")
    guarded = _guard_over(cloned)
    assert guarded.returncode == 1, (
        "a branch that was never pushed is work that is nowhere else"
    )
    assert "has no upstream" in guarded.stdout, guarded.stdout
    assert "no longer exists" not in guarded.stdout, guarded.stdout


def test_a_branch_named_like_a_tag_keeps_the_upstream_it_tracks_under_another_name(
    tmp_path: Path,
) -> None:
    """The branch is fully pushed, so a guard that exits 1 for it makes `check`, `clean`
    and `rebuild` refuse a checkout with nothing unpushed."""
    build = Build(tmp_path)
    _, base, _ = _with_origin(build)
    _checkout_a_branch_a_tag_is_named_like(build, "renamed-tagged", tracks=base)

    cloned, _ = _seeded_clone(tmp_path, build)

    assert _upstream_of(cloned, "renamed-tagged") == f"origin/{base}"
    assert _branch_line(cloned, "renamed-tagged").count(f"[origin/{base}]") == 1, (
        _branch_line(cloned, "renamed-tagged")
    )
    guarded = _guard_over(cloned)
    assert guarded.returncode == 0, guarded.stdout + guarded.stderr


def test_a_branch_that_a_tag_is_named_like_and_that_is_pushed_has_its_own_upstream(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    _, branch, _ = _with_origin(build)
    git(build.root, "tag", branch)

    cloned, _ = _seeded_clone(tmp_path, build)

    assert _upstream_of(cloned, branch) == f"origin/{branch}"
    assert _branch_line(cloned, branch).count(f"[origin/{branch}]") == 1, _branch_line(
        cloned, branch
    )
    guarded = _guard_over(cloned)
    assert guarded.returncode == 0, guarded.stdout + guarded.stderr


def test_a_checkout_on_a_detached_head_is_seeded_and_the_clone_is_detached_there(
    tmp_path: Path,
) -> None:
    """A pull request is checked out by `actions/checkout` as a commit on no branch,
    which is the checkout the integration workflow builds from. The seed reads a branch
    from HEAD, and there is none: it must carry on, and it must not give the clone a
    branch it never had."""
    build = Build(tmp_path)
    _with_origin(build)
    git(build.root, "checkout", "-q", "--detach")
    detached_commit = commit_text(
        build.root, "work/pull.txt", "a merge commit\n", "pull request"
    )

    cloned, _ = _seeded_clone(tmp_path, build)

    assert head_of(cloned) == detached_commit
    on_a_branch = subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(cloned),
            "symbolic-ref",
            "--quiet",
            "HEAD",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=command_timeout(),
    )
    assert on_a_branch.returncode != 0, (
        "the clone is on a detached HEAD, as the checkout is"
    )
    guarded = _guard_over(cloned)
    assert guarded.returncode == 1, (
        "a commit that no branch and no remote holds is work"
    )
    assert "HEAD is detached and holds 1 commit(s)" in guarded.stdout, guarded.stdout


def _as_actions_checkout_leaves_it(
    tmp_path: Path, build: Build, *, head_branch: bool
) -> None:
    """Replace the build's checkout with what `actions/checkout@v4` leaves on a runner.

    It is a clone with one commit, made by a `fetch --depth=1` from an origin that holds
    the commit on a branch. With `head_branch` it is the branch of the pull request,
    checked out as `-B <branch> refs/remotes/origin/<branch>`, which tracks its
    counterpart on origin. Without it, it is the merge commit of the pull request:
    fetched into `refs/remotes/pull/1/merge` and checked out detached, a ref the seed
    does not carry. The untracked `shell.env` is there too.
    """
    branch = git(build.root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    origin = tmp_path / "origin.git"
    subprocess.run(
        [resolve_executable("git"), "init", "-q", "--bare", str(origin)],
        check=True,
        capture_output=True,
        timeout=command_timeout(),
    )
    git(build.root, "push", "-q", str(origin), f"HEAD:refs/heads/{branch}")
    git(build.root, "push", "-q", str(origin), "HEAD:refs/pull/1/merge")
    runner = tmp_path / "runner"
    subprocess.run(
        [resolve_executable("git"), "init", "-q", str(runner)],
        check=True,
        capture_output=True,
        timeout=command_timeout(),
    )
    git(runner, "remote", "add", "origin", origin.as_uri())
    if head_branch:
        git(
            runner,
            "fetch",
            "-q",
            "--no-tags",
            "--depth=1",
            "origin",
            _branch_refspec(branch),
        )
        git(
            runner,
            "checkout",
            "-q",
            "--force",
            "-B",
            branch,
            f"refs/remotes/origin/{branch}",
        )
    else:
        git(runner, "fetch", "-q", "--no-tags", "--depth=1", "origin", _merge_refspec())
        git(runner, "checkout", "-q", "--force", "refs/remotes/pull/1/merge")
    assert git(runner, "rev-parse", "--is-shallow-repository").strip() == "true"
    (runner / "shell.env").write_text(SHELL_ENV, encoding="utf-8")
    build.root = runner


def _branch_refspec(branch: str) -> str:
    return f"+refs/heads/{branch}*:refs/remotes/origin/{branch}*"


def _merge_refspec() -> str:
    return "+refs/pull/1/merge:refs/remotes/pull/1/merge"


@pytest.mark.parametrize(
    ("head_branch", "guard_exit", "finding"),
    [
        (True, 0, None),
        (
            False,
            1,
            "HEAD is detached and holds 1 commit(s) that no branch or remote ref "
            "contains",
        ),
    ],
    ids=["the head branch of the pull request", "the detached merge commit"],
)
def test_a_runner_checkout_clone_is_clean_for_a_branch_and_unpushed_when_detached(
    tmp_path: Path, head_branch: bool, guard_exit: int, finding: str | None
) -> None:
    """`make check` runs the guard over the clone the seed made. The default checkout of
    a pull request is a merge commit on no branch that no remote ref of the clone holds,
    so the guard calls it unpushed work and exits 1; the head branch, with its upstream
    on origin, is pushed."""
    build = Build(tmp_path)
    _as_actions_checkout_leaves_it(tmp_path, build, head_branch=head_branch)

    cloned, _ = _seeded_clone(tmp_path, build)

    guarded = _guard_over(cloned)
    assert guarded.returncode == guard_exit, guarded.stdout + guarded.stderr
    if finding is None:
        branch = git(cloned, "rev-parse", "--abbrev-ref", "HEAD").strip()
        assert _upstream_of(cloned, branch) == f"origin/{branch}", git(
            cloned, "branch", "-vv"
        )
    else:
        assert finding in guarded.stdout, guarded.stdout


def test_a_pushed_branch_with_a_slash_in_its_name_keeps_its_upstream(
    tmp_path: Path,
) -> None:
    """The upstream is the whole name after `refs/heads/`, slash included."""
    build = Build(tmp_path)
    slashed = "feature/pushed-slash"
    git(build.root, "branch", "--move", slashed)
    _, branch, _ = _with_origin(build)
    assert branch == slashed

    cloned, _ = _seeded_clone(tmp_path, build)

    assert _upstream_of(cloned, branch) == f"origin/{branch}", git(
        cloned, "branch", "-vv"
    )
    assert f"[origin/{branch}]" in _branch_line(cloned, branch), git(
        cloned, "branch", "-vv"
    )
    guarded = _guard_over(cloned)
    assert guarded.returncode == 0, guarded.stdout + guarded.stderr


def test_a_branch_with_a_remote_and_no_merge_has_no_upstream(tmp_path: Path) -> None:
    """`branch.<b>.remote` is origin and `branch.<b>.merge` is not set, so the
    checkout's branch follows no branch of origin, and the clone must not invent one of
    its own name, although the remote-tracking ref of that name is there."""
    build = Build(tmp_path)
    _, branch, _ = _with_origin(build)
    git(build.root, "config", "--unset", f"branch.{branch}.merge")
    assert (
        git(build.root, "config", "--get", f"branch.{branch}.remote").strip()
        == "origin"
    )

    cloned, _ = _seeded_clone(tmp_path, build)

    assert git(cloned, "rev-parse", "--verify", f"refs/remotes/origin/{branch}").strip()
    assert _upstream_of(cloned, branch) is None, git(cloned, "branch", "-vv")
    assert "[" not in _branch_line(cloned, branch), git(cloned, "branch", "-vv")
    guarded = _guard_over(cloned)
    assert guarded.returncode == 1, (
        "a branch that follows nothing is work that is nowhere else"
    )
    assert f"branch {branch} has no upstream" in guarded.stdout, guarded.stdout


def _tracking_a_ref_the_clone_cannot_hold(build: Build, branch: str) -> None:
    """The checkout's branch names an upstream on origin whose remote-tracking ref is
    gone."""
    git(build.root, "update-ref", "-d", f"refs/remotes/origin/{branch}")


def _tracking_a_local_branch(build: Build, branch: str) -> None:
    """The checkout's branch tracks a branch of the checkout itself, not one on
    origin."""
    git(build.root, "branch", "--no-track", "parent", "HEAD")
    git(build.root, "branch", "--set-upstream-to=parent", branch)


def _tracking_another_remote(build: Build, branch: str) -> None:
    """The checkout's branch tracks a remote that is not origin, whose ref the checkout
    holds."""
    git(
        build.root,
        "remote",
        "add",
        "second",
        "https://git.example.invalid/team/second.git",
    )
    git(build.root, "update-ref", f"refs/remotes/second/{branch}", head_of(build.root))
    git(build.root, "branch", f"--set-upstream-to=second/{branch}", branch)


_UPSTREAMS_THE_CLONE_CANNOT_KEEP = {
    "a branch on origin that is not there": _tracking_a_ref_the_clone_cannot_hold,
    "a branch of the checkout": _tracking_a_local_branch,
    "a remote that is not origin": _tracking_another_remote,
}


@pytest.mark.parametrize(
    "tracking",
    list(_UPSTREAMS_THE_CLONE_CANNOT_KEEP.values()),
    ids=list(_UPSTREAMS_THE_CLONE_CANNOT_KEEP),
)
def test_a_checked_out_branch_whose_upstream_the_clone_cannot_hold_has_none(
    tmp_path: Path, tracking: Callable[[Build, str], None]
) -> None:
    """Whatever else the checkout's branch tracks, the clone has no upstream for it: an
    upstream the clone names must be one it holds, on origin, since one that does not
    exist reads as one that was lost."""
    build = Build(tmp_path)
    _, branch, _ = _with_origin(build)
    tracking(build, branch)

    cloned, _ = _seeded_clone(tmp_path, build)

    assert _upstream_of(cloned, branch) is None, git(cloned, "branch", "-vv")
    assert "[" not in _branch_line(cloned, branch), git(cloned, "branch", "-vv")
    assert "no longer exists" not in _guard_over(cloned).stdout


def test_the_build_ends_with_the_profile_push_after_the_container_is_up() -> None:
    body = _function_body("rdc_build", text=_container_text())

    for step in ("rdc_ensure_claude_volume", "rd_devcontainer_up", "rdc_push_profile"):
        assert step in body, f"rdc_build does not run {step}"
    prepare = body.index("rdc_ensure_claude_volume")
    start = body.index("rd_devcontainer_up")
    seam = body.index("rdc_push_profile")
    assert prepare < start < seam, (
        "the push comes last: the container is up and owned first"
    )
    tail = [line.strip() for line in body[seam:].splitlines()[1:] if line.strip()]
    assert tail == ['rd_ok "container is up"', "rdc_status"], (
        "only the report follows the push"
    )


def test_a_workspace_volume_that_exists_is_refused_naming_the_clean(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer("volume", "inspect", WORKSPACE_VOLUME)

    done = build.make("build")

    assert done.returncode != 0
    assert f"volume '{WORKSPACE_VOLUME}' already exists" in done.stdout + done.stderr
    assert f"make clean PROFILE={PROFILE}" in done.stdout + done.stderr
    assert [line for _, line in build.timeline() if "volume create" in line] == []


@pytest.mark.parametrize(
    ("target", "no_cache"),
    [
        ("build", False),
        ("rebuild", False),
        ("build-no-cache", True),
        ("rebuild-no-cache", True),
    ],
)
def test_build_and_rebuild_take_one_path(
    tmp_path: Path, target: str, no_cache: bool
) -> None:
    build = Build(tmp_path)

    done = build.make(target)

    assert done.returncode == 0, done.stderr[-600:]
    up = build.up()
    assert ("--build-no-cache" in up.argv) is no_cache
    assert "--override-config" in up.argv
    assert build.override()["workspaceMount"] == (
        f"source={WORKSPACE_VOLUME},target=/workspaces,type=volume"
    )


def test_a_build_run_without_its_selection_fails_naming_make_build(
    tmp_path: Path,
) -> None:
    kit = StubKit(tmp_path)
    answer_a_build(kit)
    root = checkout(tmp_path)

    done = subprocess.run(
        [
            resolve_executable("bash"),
            str(root / ".devcontainer" / "remote-docker" / "container.sh"),
            "build",
        ],
        capture_output=True,
        text=True,
        env=kit.environment(
            LOCAL_DOCKER_CONTEXT=LOCAL_CONTEXT, REPO_SHELL_ENV=str(tmp_path / "x")
        ),
        cwd=root,
        check=False,
        timeout=command_timeout(),
    )

    assert done.returncode != 0
    assert "make build PROFILE=<name>" in done.stderr, done.stderr
    assert "WORKSPACE_VOLUME" in done.stderr, (
        "it says which part of the selection is missing"
    )
    assert all("volume" not in line for line in kit.docker.lines()), kit.docker.lines()
    assert kit.devcontainer.calls() == [], (
        "it stops before the devcontainer CLI is reached"
    )


@pytest.mark.parametrize(
    "allow_unsaved", ["0", "true", "yes", ""], ids=["0", "true", "yes", "empty"]
)
def test_no_value_of_allow_unsaved_but_1_builds_a_configuration_that_is_not_committed(
    tmp_path: Path, allow_unsaved: str
) -> None:
    build = Build(tmp_path)
    dockerfile = build.root / ".devcontainer" / "Dockerfile"
    dockerfile.write_text(
        dockerfile.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8"
    )

    refused = build.make("build", ALLOW_UNSAVED=allow_unsaved)

    assert refused.returncode != 0, (
        f"ALLOW_UNSAVED={allow_unsaved} is not ALLOW_UNSAVED=1"
    )
    assert ".devcontainer has uncommitted changes" in refused.stderr, refused.stderr
    assert build.kit.devcontainer.calls() == []


def test_a_configuration_that_is_not_committed_is_refused_on_every_engine(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    dockerfile = build.root / ".devcontainer" / "Dockerfile"
    dockerfile.write_text(
        dockerfile.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8"
    )

    refused = build.make("build")

    assert refused.returncode != 0
    assert ".devcontainer has uncommitted changes" in refused.stderr, refused.stderr
    assert "ALLOW_UNSAVED=1" in refused.stderr
    assert "ALLOW_UNPUSHED" not in refused.stderr, (
        "the refusal names the override that lifts it, and no other"
    )
    assert build.kit.devcontainer.calls() == [], (
        "it stopped before anything was read or built"
    )


# ---------------------------------------------------------------------------
# the seeds are private while they run and end by handing the volumes to the
# container user
# ---------------------------------------------------------------------------

# What the seed is asked to hand the container user, and the folder it works in: values
# no default holds, so a case shows the variable is what the script uses. The hand-over
# of the Claude volume is pinned by
# `test_claude_volume_is_created_with_the_persist_label_and_given_to_vscode`.
SEED_UID_GID = "4242:4343"
SEED_ROOT = "/seed-root"


def test_the_local_seed_runs_private_then_hands_the_volume_to_the_container_user(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)

    done = build.make(
        "build",
        CONTAINER_UID_GID=SEED_UID_GID,
        CONTAINER_WORKSPACES_ROOT=SEED_ROOT,
    )

    assert done.returncode == 0, done.stderr[-600:]
    lines = (_seed_run(build).stdin or "").splitlines()
    clone = next(
        number for number, line in enumerate(lines) if " clone " in f" {line} "
    )
    assert lines[:2] == ["set -e", "umask 077"], (
        "the clone is made under a mask that keeps it private"
    )
    assert clone > 1, "the clone comes after the mask is set"
    assert lines[-1] == f"chown -R {SEED_UID_GID} '{SEED_ROOT}'", (
        "the last step hands the clone to the container user, so it can write in it: "
        + lines[-1]
    )
