"""`make build PROFILE=<name>` builds the same way on every engine.

A build selects the profile, guards against a profile that is not saved, seeds the workspace volume
`general-dev-<name>` and the `-claude` volume, generates an override configuration that carries the
profile's names, labels and environment, and runs `devcontainer up` from it. These cases run the
real `make` over a disposable checkout of this repository (`tests/build_support.py`), with
stand-ins for `docker`, `devcontainer` and `code` first on PATH (`tests/docker_stub.py`), so what
they observe is what a build asks of an engine, and in which order. No engine, no image and no
network are reached.

The configuration the override carries is the subject of `tests/test_override_config.py`; here it is
read back from what the build handed `devcontainer up`.
"""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path

import pytest
from build_support import (
    LOCAL_CONTEXT,
    PROJECT,
    answer_a_build,
    checkout,
    head_of,
    make_in,
)
from conftest import _function_body
from docker_stub import Call, StubKit
from gitfixtures import commit_text, hermetic_git_env
from profile_select_support import git, profiles_repo, pushed, valid_documents

_ROOT = Path(__file__).resolve().parents[1]
_CONTAINER_SH = _ROOT / ".devcontainer" / "remote-docker" / "container.sh"
_LIB_SH = _ROOT / ".devcontainer" / "remote-docker" / "lib.sh"

PROFILE = "demo"
WORKSPACE_VOLUME = f"{PROJECT}-{PROFILE}"
CLAUDE_VOLUME = f"{PROJECT}-{PROFILE}-claude"

PROJECT_FILTER = f"label=devcontainer.project={PROJECT}"
UID_GID = "1000:1000"

# A shell.env as a developer keeps it: comments, a proxy, a host-specific PATH. The remote transform
# drops every one of these lines, and the local seed is to leave all of them as they are.
SHELL_ENV_VALUE = f"seed-sentinel-{uuid.uuid4().hex}"
SHELL_ENV = (
    "# the developer's own file\n"
    "export HOST_PROXY='true'\n"
    "export HTTP_PROXY='http://host.docker.internal:3128'\n"
    'export PATH="$HOME/.asdf/shims:$PATH"\n'
    f"export SEED_SENTINEL='{SHELL_ENV_VALUE}'\n"
    "\n"
    "export KEPT_LAST='yes'\n"
)


# ---------------------------------------------------------------------------
# a build to run
# ---------------------------------------------------------------------------


class Build:
    """A checkout, a profiles repository holding `names`, and the answers of a first build."""

    def __init__(self, tmp_path: Path, *names: str, shell_env: str = SHELL_ENV) -> None:
        self.tmp_path = tmp_path
        self.kit = StubKit(tmp_path)
        answer_a_build(self.kit)
        self.root = checkout(tmp_path, shell_env)
        self.profiles = pushed(profiles_repo(tmp_path, valid_documents(*(names or (PROFILE,)))))

    def make(
        self, target: str, profile: str = PROFILE, **env: str
    ) -> subprocess.CompletedProcess[str]:
        """`make <target> PROFILE=<profile>` over the checkout."""
        return make_in(
            self.kit,
            self.root,
            target,
            f"PROFILE={profile}",
            GD_PROFILES_DIR=str(self.profiles),
            **env,
        )

    def timeline(self) -> list[tuple[str, str]]:
        """Every call of the stand-ins, in order, as the command and the argv joined by spaces."""
        return [(command, call.line) for command, call in self.kit.timeline()]

    def up(self) -> Call:
        """The one `devcontainer up` the build ran."""
        ups = [call for call in self.kit.devcontainer.calls() if call.argv[:1] == ("up",)]
        assert len(ups) == 1, f"a build runs devcontainer up once: {self.timeline()!r}"
        return ups[0]

    def override(self) -> dict[str, object]:
        """The override configuration the build handed `devcontainer up`."""
        kept = self.up().files["--override-config"]
        document = json.loads(kept)
        assert isinstance(document, dict)
        return {str(key): value for key, value in document.items()}


def _index(timeline: list[tuple[str, str]], command: str, *fragments: str) -> int:
    """The position of the first call of `command` whose argv holds every fragment, in order."""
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
    """Whether `call` is a `docker run`, with or without the global flags before the verb."""
    return "run" in call.argv[:3]


def _container_text() -> str:
    return _CONTAINER_SH.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 10. a build refuses a container of its own profile and no other
# ---------------------------------------------------------------------------


def test_build_refuses_only_a_container_of_the_same_profile(tmp_path: Path) -> None:
    build = Build(tmp_path, "alpha", "beta")
    # docker's filters narrow one another: a query for the project alone sees alpha's container,
    # and one that also names beta's profile sees nothing. The later rules win, so the narrowest
    # rule that matches a query is the one that answers it.
    build.kit.docker.answer("ps", "-aq", PROJECT_FILTER, stdout="id-alpha\n")
    build.kit.docker.answer(
        "ps", "-aq", PROJECT_FILTER, "label=devcontainer.profile=alpha", stdout="id-alpha\n"
    )
    build.kit.docker.answer("ps", "-aq", PROJECT_FILTER, "label=devcontainer.profile=beta")

    refused = build.make("build", "alpha")
    proceeded = build.make("build", "beta")

    assert refused.returncode != 0, refused.stdout[-300:]
    assert "alpha" in refused.stderr and "already exists" in refused.stderr, refused.stderr
    assert proceeded.returncode == 0, proceeded.stderr[-600:]
    timeline = build.timeline()
    assert _index(timeline, "docker", "volume create", f"{PROJECT}-beta") >= 0
    assert [line for _, line in timeline if f"{PROJECT}-alpha" in line] == [], (
        "the refused build touched nothing of alpha's: it stopped before any volume"
    )
    labels = [
        word for at, word in enumerate(build.up().argv) if build.up().argv[at - 1] == "--id-label"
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
        "the volume exists and belongs to vscode before the container that mounts it is created"
    )
    (owner,) = [
        call
        for call in build.kit.docker.calls()
        if _is_run(call) and any(word.startswith(f"{CLAUDE_VOLUME}:") for word in call.argv)
    ]
    mount = next(word for word in owner.argv if word.startswith(f"{CLAUDE_VOLUME}:"))
    assert owner.argv[-3:] == ("chown", UID_GID, mount.split(":", 1)[1]), (
        "the seed container gives the mount to vscode, and nothing else is done in it"
    )


def test_an_existing_claude_volume_is_kept_not_recreated(tmp_path: Path) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer("volume", "inspect", CLAUDE_VOLUME)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-600:]
    lines = [line for _, line in build.timeline()]
    assert [line for line in lines if "volume create" in line and "-claude" in line] == [], (
        "a volume that exists is kept with what it holds"
    )
    assert any("volume create" in line and WORKSPACE_VOLUME in line for line in lines), (
        "the build went on to make the workspace volume"
    )
    assert build.up().argv[0] == "up", "and to create the container"


# ---------------------------------------------------------------------------
# 13. every engine builds from an override configuration, with no bind mount
# ---------------------------------------------------------------------------


def test_the_local_engine_uses_an_override_config_and_never_a_bind_mount(tmp_path: Path) -> None:
    build = Build(tmp_path)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-600:]
    up = build.up()
    assert "--override-config" in up.argv
    labels = [up.argv[at + 1] for at, word in enumerate(up.argv) if word == "--id-label"]
    assert sorted(labels) == [f"devcontainer.profile={PROFILE}", f"devcontainer.project={PROJECT}"]
    assert not any("local_folder" in word or "config_file" in word for word in up.argv), (
        "VS Code is not told which folder this container is for: it attaches by name"
    )
    override = build.override()
    assert override["workspaceMount"] == f"source={WORKSPACE_VOLUME},target=/workspaces,type=volume"
    assert "bind" not in json.dumps(override), "nothing in the container is a bind of this checkout"
    for call in build.kit.docker.calls():
        for word in call.argv:
            if word.startswith(f"{build.root}:"):
                assert word.endswith(":ro"), (
                    f"the checkout is only ever read by a seed: {call.line}"
                )


def test_what_a_local_build_was_made_of_is_gone_from_the_script() -> None:
    text = _container_text()

    assert "rdc_build_local" not in text
    assert "local_folder" not in text
    assert "config_file" not in text
    assert "dev-container+" not in _function_body("rdc_build", text=text), (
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
    assert len(seeds) == 1, "shell.env reaches the workspace volume, byte for byte, on stdin"
    assert _is_run(seeds[0])
    for command, stub in (
        ("docker", build.kit.docker),
        ("devcontainer", build.kit.devcontainer),
        ("code", build.kit.code),
    ):
        for call in stub.calls():
            assert SHELL_ENV_VALUE not in call.line, f"a value of shell.env is in {command}'s argv"
    assert SHELL_ENV_VALUE not in done.stdout + done.stderr


# ---------------------------------------------------------------------------
# 15. a build refuses a profile that is not saved
# ---------------------------------------------------------------------------


def test_build_refuses_an_unpushed_profile_unless_force(tmp_path: Path) -> None:
    build = Build(tmp_path)
    commit_text(build.profiles, f"profiles/{PROFILE}/notes.txt", "unpushed\n", "a change")

    refused = build.make("build")
    assert build.timeline() == [], "a profile that is not saved is refused before any engine call"
    forced = build.make("build", FORCE="1")

    assert refused.returncode != 0
    assert "not pushed" in refused.stderr and "FORCE=1" in refused.stderr, refused.stderr
    assert forced.returncode == 0, forced.stderr[-600:]
    assert [call.argv[0] for call in build.kit.devcontainer.calls()] == [
        "read-configuration",
        "up",
    ], "only the forced build reached the devcontainer CLI, and it read and built once"


# ---------------------------------------------------------------------------
# 16. the project is named by the project, never by a folder or a variable
# ---------------------------------------------------------------------------


def test_project_name_is_not_derived_from_the_folder(tmp_path: Path) -> None:
    build = Build(tmp_path)

    done = build.make("build", PROJECT_NAME="some-other-project")

    assert done.returncode == 0, done.stderr[-600:]
    for command, line in build.timeline():
        assert "some-other-project" not in line, f"{command} {line}"
        assert build.root.name not in line.replace(str(build.root), ""), f"{command} {line}"
    assert any(
        PROJECT_FILTER in line for command, line in build.timeline() if command == "docker"
    ), "the containers are looked up by the pinned project label"

    text = _container_text()
    assert "basename" not in text.split("rdc_read_configuration()")[0], (
        "no name is made from the folder at the top of the script"
    )
    setter = _function_body("rd_set_project_name", text=_LIB_SH.read_text(encoding="utf-8"))
    assert '-z "${PROJECT_NAME:-}"' not in setter, "the environment cannot change the project name"


def without_project_name(environment: dict[str, str]) -> dict[str, str]:
    """`environment` as a process that was given no name for the project would see it."""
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
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={**without_project_name(hermetic_git_env(os.environ)), **given},
        check=False,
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


def test_the_local_workspace_is_cloned_from_the_checkout_so_an_unpushed_commit_travels(
    tmp_path: Path,
) -> None:
    sandbox = tmp_path / "sandbox"
    workspaces = sandbox / "workspaces"
    workspaces.mkdir(parents=True)
    build = Build(tmp_path)
    origin = "https://git.example.invalid/team/general-dev.git"
    git(build.root, "remote", "add", "origin", origin)
    branch = git(build.root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    pushed_commit = head_of(build.root)
    git(build.root, "update-ref", f"refs/remotes/origin/{branch}", pushed_commit)
    commit_text(build.root, "work/unpushed.txt", "not on origin yet\n", "work in progress")
    # The seed is a script on the seed container's standard input. The stand-in docker cannot run
    # it, so the case runs it itself, with the container's paths pointed at the sandbox.
    done = build.make(
        "build",
        CONTAINER_WORKSPACES_ROOT=str(workspaces),
        CLONE_SOURCE_MOUNT=str(build.root),
        CONTAINER_UID_GID=f"{os.getuid()}:{os.getgid()}",
    )
    assert done.returncode == 0, done.stderr[-600:]

    seed = _seed_run(build)
    assert seed.stdin is not None
    ran = subprocess.run(
        ["sh", "-s"],
        input=seed.stdin,
        capture_output=True,
        text=True,
        env=hermetic_git_env({"PATH": os.environ["PATH"], "HOME": str(sandbox)}),
        check=False,
    )

    assert ran.returncode == 0, ran.stderr[-600:]
    cloned = workspaces / PROJECT
    assert (cloned / "work" / "unpushed.txt").read_text(encoding="utf-8") == "not on origin yet\n"
    assert git(cloned, "remote", "get-url", "origin").strip() == origin
    assert git(cloned, "rev-parse", f"origin/{branch}").strip() == pushed_commit, (
        "origin/<branch> is what the checkout last knew of the real origin, so the commit that "
        "is not on it still shows as not pushed"
    )
    assert git(cloned, "rev-list", "--count", f"origin/{branch}..HEAD").strip() == "1"
    assert git(cloned, "rev-parse", "--abbrev-ref", "HEAD").strip() == branch
    mounts = [word for word in seed.argv if word.startswith(f"{build.root}:")]
    assert mounts == [f"{build.root}:{build.root}:ro"], "the checkout is mounted read-only"


def test_the_build_ends_with_the_push_seam_after_the_container_is_up() -> None:
    body = _function_body("rdc_build", text=_container_text())

    for step in ("rdc_ensure_claude_volume", "rd_devcontainer_up", "rdc_push_profile"):
        assert step in body, f"rdc_build does not run {step}"
    prepare = body.index("rdc_ensure_claude_volume")
    start = body.index("rd_devcontainer_up")
    seam = body.index("rdc_push_profile")
    assert prepare < start < seam, "the push comes last: the container is up and owned first"
    assert "rdc_push_creds" not in body, "the build does not take the old push path"
    tail = [line.strip() for line in body[seam:].splitlines()[1:] if line.strip()]
    assert tail == ['rd_ok "container is up"', "rdc_status"], "only the report follows the push"


def test_a_workspace_volume_that_exists_is_refused_naming_the_clean(tmp_path: Path) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer("volume", "inspect", WORKSPACE_VOLUME)

    done = build.make("build")

    assert done.returncode != 0
    assert f"volume '{WORKSPACE_VOLUME}' already exists" in done.stdout + done.stderr
    assert f"make clean PROFILE={PROFILE}" in done.stdout + done.stderr
    assert [line for _, line in build.timeline() if "volume create" in line] == []


@pytest.mark.parametrize(
    ("target", "no_cache"),
    [("build", False), ("rebuild", False), ("build-no-cache", True), ("rebuild-no-cache", True)],
)
def test_build_and_rebuild_take_one_path(tmp_path: Path, target: str, no_cache: bool) -> None:
    build = Build(tmp_path)

    done = build.make(target)

    assert done.returncode == 0, done.stderr[-600:]
    up = build.up()
    assert ("--build-no-cache" in up.argv) is no_cache
    assert "--override-config" in up.argv
    assert build.override()["workspaceMount"] == (
        f"source={WORKSPACE_VOLUME},target=/workspaces,type=volume"
    )


def test_a_build_run_without_its_selection_fails_naming_make_build(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    answer_a_build(kit)
    root = checkout(tmp_path)

    done = subprocess.run(
        ["bash", str(root / ".devcontainer" / "remote-docker" / "container.sh"), "build"],
        capture_output=True,
        text=True,
        env=kit.environment(LOCAL_DOCKER_CONTEXT=LOCAL_CONTEXT, REPO_SHELL_ENV=str(tmp_path / "x")),
        cwd=root,
        check=False,
        timeout=60,
    )

    assert done.returncode != 0
    assert "make build PROFILE=<name>" in done.stderr, done.stderr
    assert "WORKSPACE_VOLUME" in done.stderr, "it says which part of the selection is missing"
    assert all("volume" not in line for line in kit.docker.lines()), kit.docker.lines()
    assert kit.devcontainer.calls() == [], "it stops before the devcontainer CLI is reached"


def test_a_configuration_that_is_not_committed_is_refused_on_every_engine(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    dockerfile = build.root / ".devcontainer" / "Dockerfile"
    dockerfile.write_text(dockerfile.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")

    refused = build.make("build")

    assert refused.returncode != 0
    assert ".devcontainer has uncommitted changes" in refused.stderr, refused.stderr
    assert "FORCE=1" in refused.stderr
    assert build.kit.devcontainer.calls() == [], "it stopped before anything was read or built"
