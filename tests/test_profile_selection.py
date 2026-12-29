"""Every acting target takes `PROFILE`, and the profile says which container and which
engine.

A container is built from one profile, so a target that acts on a container is told
which: `PROFILE` names it, `GD_PROFILES_DIR` says where the profiles repository is, and
`profile-resolve` turns the two (and `ENGINE`) into the keys the container script reads.
These cases run the real `make` over the real Makefile and `container.sh`, with
stand-ins for `docker`, `devcontainer` and `code` first on PATH
(`tests/docker_stub.py`), so what they observe is what a target does and which docker
calls it makes, in what order, aimed at which engine.

Four doors are used, each one that exists without the unit's code:

- `make <target>` with no `PROFILE`, to see the refusal and that no docker call preceded
  it.
- `make <target> PROFILE=<name>` with `CONTAINER_SH` pointed at a script that prints the
  environment it was given, to see what the Makefile exports to `container.sh` without
  running it.
- The same with the real `container.sh`, to see the docker calls that selection makes.
- `make help` and the text of the two scripts, for what is no longer there.

`status` and `list-containers` are the two targets that need no profile: they list every
container the project label owns, whatever profile built it.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from acting_targets import ACTING_TARGETS
from build_support import answer_a_build, checkout, make_in
from docker_stub import CommandStub, StubKit, run
from gd_kit.profile.model import CLAUDE_VOLUME_SUFFIX
from gd_kit.profile.validate import name_problems
from profile_select_support import (
    PROFILE,
    profile_file,
    profiles_repo,
    pushed,
    valid_documents,
)
from profile_support import fixture_document
from superseded_terms import assigned_variable, hits_in, made_target

_ROOT = Path(__file__).resolve().parents[1]
_CONTAINER_SH = _ROOT / ".devcontainer" / "remote-docker" / "container.sh"

# The label every container of this project carries, and the one a profile's container
# carries as well. The project label is the one pinned name, not the name of the folder
# a checkout sits in.
PROJECT_LABEL = "label=devcontainer.project=general-dev"
PROFILE_LABEL_PREFIX = "label=devcontainer.profile="

# The docker template `container.sh status` reads a container's profile label with. It
# is docker's own template language, so the stand-in answers it by its text.
PROFILE_LABEL_TEMPLATE = '{{index .Config.Labels "devcontainer.profile"}}'

# The targets that also take `ALL=1`, the fleet form that acts on every engine.
FLEET_TARGETS = ("status", "start", "stop", "restart", "check", "clean")

# The local engine's context in these runs: set here so a developer's own configuration
# cannot decide it, and so a call aimed at the local engine can be told from one that
# follows whichever context is active.
LOCAL_CONTEXT = "stub-local"

# What the script that stands in for `container.sh` prints about the environment it was
# given.
DUMPED = (
    "PROJECT_NAME",
    "PROFILE",
    "PROFILE_FILE",
    "PROFILE_REF",
    "TOOL_REF",
    "ENGINE",
    "INSTANCE",
    "CONTAINER_NAME",
    "WORKSPACE_VOLUME",
    "CLAUDE_VOLUME",
    "VSCODE_SERVER_VOLUME",
    "VSCODE_EXTENSIONS_VOLUME",
    "RDC_ALL",
    "NO_CACHE",
    "DEV",
)
UNSET = "<unset>"

ANSI = re.compile(r"\x1b\[[0-9;]*m")


# ---------------------------------------------------------------------------
# running make
# ---------------------------------------------------------------------------


def _make(
    kit: StubKit, tmp_path: Path, *arguments: str, **env: str
) -> subprocess.CompletedProcess[str]:
    """`make <arguments>` over this repository, in an environment that holds only what
    is given."""
    make = shutil.which("make")
    assert make is not None, (
        "make must be installed on the machine running this test suite"
    )
    environment = kit.environment(
        LOCAL_DOCKER_CONTEXT=LOCAL_CONTEXT,
        REPO_SHELL_ENV=str(tmp_path / "no-shell.env"),
        **env,
    )
    return run(
        [make, "--no-print-directory", "-C", str(_ROOT), *arguments],
        environment,
        cwd=_ROOT,
    )


def _never_called(kit: StubKit) -> list[str]:
    """Every call any stand-in recorded: empty when a target stopped before it touched
    an engine."""
    return [
        f"{stub.name} {line}"
        for stub in (kit.docker, kit.devcontainer, kit.code)
        for line in stub.lines()
    ]


def _plain(text: str) -> str:
    return ANSI.sub("", text)


def _profiles(tmp_path: Path, *names: str, engine: object = "local") -> Path:
    """A committed and pushed profiles repository holding a valid profile for each of
    `names`."""
    return pushed(profiles_repo(tmp_path, valid_documents(*names, engine=engine)))


# ---------------------------------------------------------------------------
# the script that stands in for container.sh
# ---------------------------------------------------------------------------


def _dumping_script(tmp_path: Path) -> Path:
    """A script that prints the arguments and the selection keys it was given, one run
    per block.

    Passed to make as `CONTAINER_SH`, it shows what the Makefile hands `container.sh`
    without running the real one, so a case about the Makefile does not depend on docker
    at all.
    """
    lines = ["#!/bin/sh", 'printf "ARGS=%s\\n" "$*"']
    lines += [f'printf "{name}=%s\\n" "${{{name}-{UNSET}}}"' for name in DUMPED]
    script = tmp_path / "dump-container-sh"
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    script.chmod(0o755)
    return script


def _runs_of(stdout: str) -> list[dict[str, str]]:
    """The blocks `_dumping_script` printed, one mapping per run of the script."""
    runs: list[dict[str, str]] = []
    for line in _plain(stdout).splitlines():
        key, separator, value = line.partition("=")
        if not separator or not key.isupper():
            continue
        if key == "ARGS":
            runs.append({})
        runs[-1][key] = value
    return runs


# ---------------------------------------------------------------------------
# 1. every acting target refuses without a profile
# ---------------------------------------------------------------------------


# `profile-init` creates a profile, so with no `PROFILE` it asks for a name to create
# and never looks in the profiles repository (`tests/test_profile_locate.py` tests
# that).
_TARGETS_THAT_SELECT_A_PROFILE = tuple(
    target for target in ACTING_TARGETS if target != "profile-init"
)


@pytest.mark.parametrize("target", _TARGETS_THAT_SELECT_A_PROFILE)
def test_every_acting_target_refuses_without_profile(
    tmp_path: Path, target: str
) -> None:
    kit = StubKit(tmp_path)

    done = _make(kit, tmp_path, target)

    assert done.returncode != 0, (
        f"make {target} ran without a profile; stdout={done.stdout[-300:]!r}"
    )
    assert "PROFILE" in done.stderr, done.stderr
    assert "GD_PROFILES_DIR" in done.stderr, done.stderr
    assert _never_called(kit) == [], "a refusal comes before any call to an engine"


def test_an_acting_target_refuses_a_profile_it_cannot_find_before_it_calls_docker(
    tmp_path: Path,
) -> None:
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, "alpha", "beta")

    done = _make(kit, tmp_path, "stop", "PROFILE=gamma", GD_PROFILES_DIR=str(root))

    assert done.returncode != 0
    assert "gamma" in done.stderr
    assert "alpha, beta" in done.stderr
    assert _never_called(kit) == []


REFUSED_NAME = f"work{CLAUDE_VOLUME_SUFFIX}"


def _profiles_with_a_refused_folder(tmp_path: Path) -> Path:
    """A committed and pushed profiles repository with the valid profile `alpha` and a
    folder under a name the schema refuses, which holds a `profile.json`."""
    documents = {**valid_documents("alpha"), REFUSED_NAME: fixture_document()}
    return pushed(profiles_repo(tmp_path, documents))


# The host tools a target would call once it got past the selection: the keychain, the
# GitHub CLI, the three clouds' clients and `ssh`.
_HOST_TOOLS = ("security", "gh", "aws", "ssh", "gcloud", "az")

# What a target needs beyond `PROFILE` for its selection to be the first thing it
# checks: `profile-init` copies an existing profile, and refuses when it has none to
# copy.
_EXTRA_ARGUMENTS = {"profile-init": ("FROM=alpha",)}


def _failing_host_tools(kit: StubKit, tmp_path: Path) -> list[CommandStub]:
    """A stand-in for each of `_HOST_TOOLS`, first on PATH, that records its calls and
    fails."""
    state = tmp_path / "host-tool-state"
    state.mkdir()
    stubs = [
        CommandStub(state / name, name, kit.bin_dir / name, state / "timeline.jsonl")
        for name in _HOST_TOOLS
    ]
    for stub in stubs:
        stub.answer(stderr=f"{stub.name} was called\n", returncode=1)
    return stubs


@pytest.mark.parametrize("target", ACTING_TARGETS)
def test_a_folder_the_listing_shows_as_refused_is_refused_by_every_acting_target(
    tmp_path: Path, target: str
) -> None:
    kit = StubKit(tmp_path)
    host_tools = _failing_host_tools(kit, tmp_path)
    root = _profiles_with_a_refused_folder(tmp_path)
    listing = _make(kit, tmp_path, "profile-list", GD_PROFILES_DIR=str(root))
    asked_before = _never_called(kit)

    done = _make(
        kit,
        tmp_path,
        target,
        f"PROFILE={REFUSED_NAME}",
        *_EXTRA_ARGUMENTS.get(target, ()),
        GD_PROFILES_DIR=str(root),
    )

    assert listing.returncode == 0, listing.stderr
    assert re.search(rf"^{REFUSED_NAME}\s+name refused\s", listing.stdout, re.MULTILINE)
    assert done.returncode != 0, (
        f"make {target} acted on a refused name; stdout={done.stdout[-300:]!r}"
    )
    assert name_problems(REFUSED_NAME)[0] in _plain(done.stderr), done.stderr
    assert _never_called(kit) == asked_before, "a refusal comes before any engine call"
    assert {stub.name: stub.lines() for stub in host_tools if stub.lines()} == {}, (
        "a refusal comes before any call to a host tool"
    )


# ---------------------------------------------------------------------------
# 2. status and list-containers need no profile and list by label
# ---------------------------------------------------------------------------

LISTED = (
    ("id-alpha", "general-dev-alpha", "alpha", "ref-alpha"),
    ("id-beta", "general-dev-beta", "beta", "ref-beta"),
)


def _two_labeled_containers(kit: StubKit) -> None:
    """`docker ps` reports two containers of this project, one for each of two
    profiles."""
    kit.docker.answer("ps", "-aq", stdout="".join(f"{ident}\n" for ident, *_ in LISTED))
    for ident, name, profile, _ in LISTED:
        kit.docker.answer("inspect", ident, "{{.Name}}", stdout=f"/{name}\n")
        kit.docker.answer("inspect", ident, "{{.State.Status}}", stdout="running\n")
        kit.docker.answer("inspect", ident, "{{.Config.Image}}", stdout="image:1\n")
        kit.docker.answer(
            "inspect", ident, PROFILE_LABEL_TEMPLATE, stdout=f"{profile}\n"
        )
    kit.docker.answer(
        "ps",
        "-a",
        "--format",
        stdout="".join(
            f"{name}\trunning\timage:1\t1 minute\t{profile}\t{ref}\n"
            for _, name, profile, ref in LISTED
        ),
    )


def _ps_calls(kit: StubKit) -> list[tuple[str, ...]]:
    return [call.argv for call in kit.docker.calls() if "ps" in call.argv]


def test_status_and_list_containers_need_no_profile_and_list_by_label(
    tmp_path: Path,
) -> None:
    kit = StubKit(tmp_path)
    _two_labeled_containers(kit)

    status = _make(kit, tmp_path, "status")
    listing = _make(kit, tmp_path, "list-containers")
    pinned = _make(kit, tmp_path, "status", "ENGINE=local")

    for name, done in (
        ("status", status),
        ("list-containers", listing),
        ("status ENGINE", pinned),
    ):
        assert done.returncode == 0, (
            f"make {name} needs no profile: {done.stderr[-400:]!r}"
        )
        for _, container, profile, _ in LISTED:
            assert container in done.stdout, f"make {name} omitted {container}"
            assert profile in _plain(done.stdout), (
                f"make {name} omitted the profile {profile}"
            )
    assert [
        argv for argv in _ps_calls(kit) if "-aq" in argv and PROJECT_LABEL not in argv
    ] == [], "status selects by the one pinned project label, whatever folder this is"
    for argv in _ps_calls(kit):
        assert not any(token.startswith(PROFILE_LABEL_PREFIX) for token in argv), (
            "with no profile named, the listing is not narrowed to one"
        )
    assert re.search(r"Profile\s+alpha", _plain(status.stdout)), status.stdout
    assert re.search(r"Profile\s+beta", _plain(status.stdout)), status.stdout


# ---------------------------------------------------------------------------
# 3. the engine is the profile's, and an engine that disagrees fails
# ---------------------------------------------------------------------------


def test_the_selection_reaches_container_sh_as_exported_keys(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, PROFILE)
    dump = _dumping_script(tmp_path)

    done = _make(
        kit,
        tmp_path,
        "build",
        f"PROFILE={PROFILE}",
        f"CONTAINER_SH={dump}",
        GD_PROFILES_DIR=str(root),
    )

    assert done.returncode == 0, done.stderr
    (seen,) = _runs_of(done.stdout)
    assert seen["ARGS"] == "build"
    assert seen["PROJECT_NAME"] == "general-dev"
    assert seen["PROFILE"] == PROFILE
    assert seen["PROFILE_FILE"] == str(profile_file(root))
    assert seen["PROFILE_REF"] != UNSET
    assert seen["TOOL_REF"] == "", (
        "a profile with no tool_ref hands the script the key, empty"
    )
    assert seen["DEV"] == UNSET, (
        "DEV is the caller's to give, and nothing in a selection sets it"
    )
    assert seen["ENGINE"] == "local"
    assert seen["CONTAINER_NAME"] == f"general-dev-{PROFILE}"
    assert seen["WORKSPACE_VOLUME"] == f"general-dev-{PROFILE}"
    assert seen["CLAUDE_VOLUME"] == f"general-dev-{PROFILE}-claude"
    assert seen["VSCODE_SERVER_VOLUME"] == f"vscode-server-general-dev-{PROFILE}", (
        "the script is told the profile's own VS Code volumes, as it is told the "
        "others, and derives no name itself"
    )
    assert (
        seen["VSCODE_EXTENSIONS_VOLUME"]
        == f"vscode-extensions-cache-general-dev-{PROFILE}"
    )


@pytest.mark.parametrize(
    ("target", "subcommand"),
    [("build-no-cache", "build"), ("rebuild-no-cache", "rebuild")],
)
def test_a_no_cache_target_keeps_its_own_variable_beside_the_selection(
    tmp_path: Path, target: str, subcommand: str
) -> None:
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, PROFILE)
    dump = _dumping_script(tmp_path)

    done = _make(
        kit,
        tmp_path,
        target,
        f"PROFILE={PROFILE}",
        f"CONTAINER_SH={dump}",
        GD_PROFILES_DIR=str(root),
    )

    assert done.returncode == 0, done.stderr
    (seen,) = _runs_of(done.stdout)
    assert (seen["ARGS"], seen["NO_CACHE"], seen["PROFILE"]) == (
        subcommand,
        "1",
        PROFILE,
    )


@pytest.mark.parametrize("target", ["build", "rebuild", "up"])
def test_dev_reaches_container_sh_as_the_caller_gave_it(
    tmp_path: Path, target: str
) -> None:
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, PROFILE)
    dump = _dumping_script(tmp_path)

    done = _make(
        kit,
        tmp_path,
        target,
        f"PROFILE={PROFILE}",
        f"CONTAINER_SH={dump}",
        "DEV=1",
        GD_PROFILES_DIR=str(root),
    )

    assert done.returncode == 0, done.stderr
    (seen,) = _runs_of(done.stdout)
    assert seen["DEV"] == "1", (
        "the script reads DEV from its environment, as it reads ALLOW_UNSAVED"
    )


def test_an_instance_profile_sets_the_engine_to_its_instance(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, PROFILE, engine={"instance": "remote-one"})
    dump = _dumping_script(tmp_path)

    done = _make(
        kit,
        tmp_path,
        "stop",
        f"PROFILE={PROFILE}",
        f"CONTAINER_SH={dump}",
        GD_PROFILES_DIR=str(root),
    )

    assert done.returncode == 0, done.stderr
    (seen,) = _runs_of(done.stdout)
    assert seen["ENGINE"] == "remote-one"


def test_docker_is_aimed_at_the_engine_the_profile_names(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, PROFILE)
    kit.docker.answer("ps", "-aq", stdout="id-1\n")
    kit.docker.answer("inspect", "id-1", "{{.State.Status}}", stdout="exited\n")

    done = _make(kit, tmp_path, "stop", f"PROFILE={PROFILE}", GD_PROFILES_DIR=str(root))

    assert done.returncode == 0, done.stderr
    queries = _ps_calls(kit)
    assert queries, "the container lookup is a docker ps"
    assert queries[0][:2] == ("--context", LOCAL_CONTEXT), (
        "no ENGINE was given, so the engine is the profile's, and every docker call "
        "says which"
    )


@pytest.mark.parametrize(
    ("engine_field", "engine", "named"),
    [
        pytest.param("local", "ci", ("local", "ci"), id="local-profile-on-ci"),
        pytest.param({"instance": "a"}, "b", ("a", "b"), id="instance-a-on-b"),
        pytest.param(
            {"instance": "a"}, "local", ("a", "local"), id="instance-a-on-local"
        ),
    ],
)
def test_a_disagreeing_engine_fails_and_names_both(
    tmp_path: Path, engine_field: object, engine: str, named: tuple[str, str]
) -> None:
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, PROFILE, engine=engine_field)
    dump = _dumping_script(tmp_path)

    done = _make(
        kit,
        tmp_path,
        "build",
        f"PROFILE={PROFILE}",
        f"ENGINE={engine}",
        f"CONTAINER_SH={dump}",
        GD_PROFILES_DIR=str(root),
    )

    assert done.returncode != 0, done.stdout
    assert all(value in done.stderr for value in named), done.stderr
    assert _runs_of(done.stdout) == [], "container.sh never ran"
    assert _never_called(kit) == []


def test_an_engine_that_agrees_with_the_profile_is_accepted(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, PROFILE)
    dump = _dumping_script(tmp_path)

    done = _make(
        kit,
        tmp_path,
        "build",
        f"PROFILE={PROFILE}",
        "ENGINE=local",
        f"CONTAINER_SH={dump}",
        GD_PROFILES_DIR=str(root),
    )

    assert done.returncode == 0, done.stderr
    (seen,) = _runs_of(done.stdout)
    assert seen["ENGINE"] == "local"


def test_an_instance_that_names_another_engine_than_the_profile_fails(
    tmp_path: Path,
) -> None:
    """`INSTANCE` is the other spelling of the engine, and the script already refuses a
    pair that names two. The Makefile must not overwrite it with the profile's answer
    and hide the pair."""
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, PROFILE)

    done = _make(
        kit,
        tmp_path,
        "stop",
        f"PROFILE={PROFILE}",
        "INSTANCE=elsewhere",
        GD_PROFILES_DIR=str(root),
    )

    assert done.returncode != 0
    assert "INSTANCE='elsewhere'" in done.stderr
    assert "ENGINE='local'" in done.stderr
    assert _never_called(kit) == []


# ---------------------------------------------------------------------------
# 4. the container is found by the project label and the profile label
# ---------------------------------------------------------------------------


def test_a_build_gives_the_container_the_labels_selection_finds_it_by(
    tmp_path: Path,
) -> None:
    """The container a build creates is selected by the targets after it, so it carries
    the labels.

    `devcontainer up` is told both id-labels. The build runs over a disposable checkout
    (`tests/build_support.py`) and the stand-in refuses `up`, which ends the run before
    anything after it, and what `up` was given is what is asserted.
    """
    kit = StubKit(tmp_path)
    answer_a_build(kit)
    kit.devcontainer.answer(
        "up", returncode=1, stderr="the stand-in refuses to build\n"
    )
    profiles = _profiles(tmp_path, PROFILE)

    make_in(
        kit,
        checkout(tmp_path, "export KEPT='yes'\n"),
        "build",
        f"PROFILE={PROFILE}",
        GD_PROFILES_DIR=str(profiles),
    )

    (up,) = [call.argv for call in kit.devcontainer.calls() if call.argv[:1] == ("up",)]
    labels = [
        up[position + 1] for position, token in enumerate(up) if token == "--id-label"
    ]
    assert PROJECT_LABEL.removeprefix("label=") in labels
    assert f"{PROFILE_LABEL_PREFIX.removeprefix('label=')}{PROFILE}" in labels


def _one_container(kit: StubKit, state: str = "exited") -> None:
    kit.docker.answer("ps", "-aq", stdout="id-1\n")
    kit.docker.answer("inspect", "id-1", "{{.State.Status}}", stdout=f"{state}\n")
    kit.docker.answer("inspect", "id-1", "{{.Name}}", stdout="/general-dev-x\n")
    kit.docker.answer("inspect", "id-1", "{{.Config.Image}}", stdout="image:1\n")


# `exec` opens a shell, which needs a terminal on standard input, so its selection is
# read by `tests/test_make_exec.py` in a pseudo-terminal.
@pytest.mark.parametrize("target", ["start", "stop", "restart", "clean"])
def test_container_selection_filters_on_project_and_profile_labels(
    tmp_path: Path, target: str
) -> None:
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, "alpha", "beta")
    _one_container(kit)

    done = _make(
        kit,
        tmp_path,
        target,
        "PROFILE=beta",
        "ALLOW_UNSAVED=1",
        GD_PROFILES_DIR=str(root),
    )

    assert done.returncode == 0, f"make {target}: {done.stderr[-400:]!r}"
    first = _ps_calls(kit)[0]
    assert first == (
        "--context",
        LOCAL_CONTEXT,
        "ps",
        "-aq",
        "--filter",
        PROJECT_LABEL,
        "--filter",
        f"{PROFILE_LABEL_PREFIX}beta",
    )


@pytest.mark.parametrize("target", ["start", "stop", "restart"])
def test_a_profile_with_no_container_fails_with_the_command_that_builds_one(
    tmp_path: Path, target: str
) -> None:
    """The refusal ends the run non-zero, naming the profile and the build that would
    fix it."""
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, PROFILE)

    done = _make(kit, tmp_path, target, f"PROFILE={PROFILE}", GD_PROFILES_DIR=str(root))

    assert done.returncode != 0, f"make {target} printed a refusal and still exited 0"
    assert f"No container for profile '{PROFILE}'" in done.stderr, done.stderr
    assert f"make build PROFILE={PROFILE}" in _plain(done.stderr)
    assert not [call for call in kit.docker.calls() if target in call.argv]


def test_more_than_one_container_of_a_profile_is_refused_before_any_is_acted_on(
    tmp_path: Path,
) -> None:
    """A profile owns one container on an engine; a second one is not guessed
    between."""
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, PROFILE)
    kit.docker.answer("ps", "-aq", stdout="id-1\nid-2\n")

    done = _make(kit, tmp_path, "stop", f"PROFILE={PROFILE}", GD_PROFILES_DIR=str(root))

    assert done.returncode != 0
    assert f"2 containers of profile '{PROFILE}' exist" in done.stderr, done.stderr
    assert not [call for call in kit.docker.calls() if "stop" in call.argv], (
        "nothing was stopped, since there was no way to say which container was meant"
    )


def test_a_target_that_only_acts_on_a_container_does_not_mind_an_unsaved_profile(
    tmp_path: Path,
) -> None:
    """The refusal of a profile with uncommitted changes protects the ref a build
    records. A target that stops, starts or opens a container that exists reads nothing
    from the file."""
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, PROFILE)
    path = profile_file(root)
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    _one_container(kit)

    done = _make(kit, tmp_path, "stop", f"PROFILE={PROFILE}", GD_PROFILES_DIR=str(root))

    assert done.returncode == 0, done.stderr
    assert f"{PROFILE_LABEL_PREFIX}{PROFILE}" in _ps_calls(kit)[0]


@pytest.mark.parametrize(
    "target", ["build", "build-no-cache", "rebuild", "up", "push-creds"]
)
def test_a_target_that_builds_or_pushes_refuses_an_unsaved_profile_unless_forced(
    tmp_path: Path, target: str
) -> None:
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, PROFILE)
    path = profile_file(root)
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    dump = _dumping_script(tmp_path)
    arguments = (target, f"PROFILE={PROFILE}", f"CONTAINER_SH={dump}")

    refused = _make(kit, tmp_path, *arguments, GD_PROFILES_DIR=str(root))
    allowed = _make(
        kit, tmp_path, *arguments, "ALLOW_UNSAVED=1", GD_PROFILES_DIR=str(root)
    )

    assert refused.returncode != 0
    assert "uncommitted" in refused.stderr
    assert "ALLOW_UNSAVED=1" in refused.stderr
    assert "ALLOW_UNPUSHED" not in refused.stderr, (
        "the refusal names the override that lifts it, and no other"
    )
    assert _runs_of(refused.stdout) == []
    assert allowed.returncode == 0, allowed.stderr
    assert len(_runs_of(allowed.stdout)) == 1


# ---------------------------------------------------------------------------
# 5. rename is gone
# ---------------------------------------------------------------------------


def test_the_removed_target_has_no_rule_and_container_sh_has_no_such_command(
    tmp_path: Path,
) -> None:
    """The target and the variable are read from
    `tests/data/superseded-references.txt`."""
    kit = StubKit(tmp_path)
    removed = made_target("make-rename-target")
    variable = assigned_variable("build-time-name-placeholder")

    done = _make(kit, tmp_path, removed, f"{variable}=general-dev-review")

    assert done.returncode != 0
    assert "No rule to make target" in done.stderr, done.stderr
    assert _never_called(kit) == []

    script = run(
        ["bash", str(_CONTAINER_SH), removed],
        kit.environment(
            **{variable: "general-dev-review"},
            LOCAL_DOCKER_CONTEXT=LOCAL_CONTEXT,
            REPO_SHELL_ENV=str(tmp_path / "no-shell.env"),
        ),
        cwd=_ROOT,
    )
    assert script.returncode != 0
    assert "usage" in script.stderr, script.stderr
    assert removed not in script.stderr


# ---------------------------------------------------------------------------
# 6. the help no longer offers what is gone
# ---------------------------------------------------------------------------


def test_help_rows_for_container_and_name_variables_are_gone(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)

    done = _make(kit, tmp_path, "help")

    assert done.returncode == 0, done.stderr
    text = _plain(done.stdout)
    assert hits_in(text) == [], "the help offers nothing a profile superseded"
    assert "PROFILE=<name>" in text, (
        "the options say how a target is told which profile"
    )
    assert "GD_PROFILES_DIR" in text, "and where the profiles repository is"


# ---------------------------------------------------------------------------
# 7. ALL=1 follows decision D3
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target", FLEET_TARGETS)
def test_all_runs_the_fleet_loop_with_rdc_all_and_no_profile(
    tmp_path: Path, target: str
) -> None:
    kit = StubKit(tmp_path)
    dump = _dumping_script(tmp_path)
    arguments = [target, "ALL=1", f"CONTAINER_SH={dump}"]
    if target == "clean":
        arguments.append("CONFIRM=destroy")

    done = _make(kit, tmp_path, *arguments)

    assert done.returncode == 0, done.stderr
    runs = _runs_of(done.stdout)
    assert runs, "the loop ran the script at least once, for the local engine"
    assert runs[0]["ENGINE"] == "local"
    for seen in runs:
        assert seen["ARGS"] == target
        assert seen["RDC_ALL"] == "1"
        assert seen["PROFILE"] == UNSET, "the fleet form selects no profile"


@pytest.mark.parametrize("target", FLEET_TARGETS)
def test_all_is_refused_together_with_a_profile(tmp_path: Path, target: str) -> None:
    kit = StubKit(tmp_path)
    root = _profiles(tmp_path, PROFILE)
    dump = _dumping_script(tmp_path)

    done = _make(
        kit,
        tmp_path,
        target,
        "ALL=1",
        f"PROFILE={PROFILE}",
        "CONFIRM=destroy",
        f"CONTAINER_SH={dump}",
        GD_PROFILES_DIR=str(root),
    )

    assert done.returncode != 0
    assert "PROFILE" in done.stderr
    assert "ALL=1" in done.stderr
    assert _runs_of(done.stdout) == []
    assert _never_called(kit) == []


def test_container_sh_refuses_a_profile_together_with_the_fleet_form(
    tmp_path: Path,
) -> None:
    """The script keeps the rule the Makefile states, for a caller that runs it
    directly."""
    kit = StubKit(tmp_path)

    done = run(
        ["bash", str(_CONTAINER_SH), "stop"],
        kit.environment(
            RDC_ALL="1",
            PROFILE=PROFILE,
            LOCAL_DOCKER_CONTEXT=LOCAL_CONTEXT,
            REPO_SHELL_ENV=str(tmp_path / "no-shell.env"),
        ),
        cwd=_ROOT,
    )

    assert done.returncode != 0
    assert "pass PROFILE=<name> or ALL=1, not both" in done.stderr, done.stderr
    assert not [call for call in kit.docker.calls() if "stop" in call.argv]


def test_clean_all_still_needs_confirm_destroy(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    dump = _dumping_script(tmp_path)

    done = _make(kit, tmp_path, "clean", "ALL=1", f"CONTAINER_SH={dump}")

    assert done.returncode != 0
    assert "make clean ALL=1 CONFIRM=destroy" in done.stderr
    assert _runs_of(done.stdout) == []


@pytest.mark.parametrize("target", ["start", "stop", "restart"])
def test_all_selects_by_the_project_label_alone(tmp_path: Path, target: str) -> None:
    kit = StubKit(tmp_path)
    _two_labeled_containers(kit)

    done = _make(kit, tmp_path, target, "ALL=1")

    assert done.returncode == 0, done.stderr
    queries = [argv for argv in _ps_calls(kit) if "-aq" in argv]
    assert queries, "the fleet form looks the project's containers up"
    for argv in queries:
        assert argv[argv.index("--filter") + 1] == PROJECT_LABEL
        assert not any(token.startswith(PROFILE_LABEL_PREFIX) for token in argv)
