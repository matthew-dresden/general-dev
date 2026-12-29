"""A build of a profile that sets `tool_ref` is built from what the ref names and
nothing else.

A profile may pin the tooling its container is made from to a git ref
(`docs/profiles.md`). `devcontainer_config.cli tool-resolve` turns the ref into a folder
that holds that commit's `.devcontainer/` (`tests/test_tool_ref.py` is its suite), and
these cases are about the wiring: what `make build` hands the resolver, when it asks,
where the configuration is read from afterwards, how the volume is seeded and which
guards no longer apply. The real `make` runs over a disposable checkout
(`tests/build_support.py`) with stand-ins for `docker`, `devcontainer` and `code`
(`tests/docker_stub.py`) and a stand-in for the resolver (`tests/python_stand_in.py`),
so what is observed is what the build asked of an engine and in which order. No engine,
no image and no network are reached, and a case that needs the resolver itself runs it
against a bare repository.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from build_support import (
    ORIGIN_URL,
    PROFILE,
    REPO_CONFIG_DIR,
    TOOL_RESOLVE,
    WORKSPACE_VOLUME,
    Build,
    base_configuration,
    command_status,
    engine_changes,
    resolution_of,
)
from conftest import _function_body
from docker_stub import Call, command_timeout
from markdown_blocks import collapse
from origin_password_cases import NO_CREDENTIALS_LINE
from profile_select_support import git
from python_stand_in import StandInCall
from test_container_lifecycle import (
    CONTAINER,
    STATE_FORMAT,
    WORKSPACE,
    a_container,
    authority_of,
)
from tool_ref_support import tool_ref_module

_ROOT = Path(__file__).resolve().parents[1]
_CONTAINER_SH = _ROOT / ".devcontainer" / "remote-docker" / "container.sh"
_LIB_SH = _ROOT / ".devcontainer" / "remote-docker" / "lib.sh"

# A release tag and a branch: any ref name the schema accepts will do.
REF = "devcontainer--v2.0.0"
BRANCH_REF = "feature/pin"

# The values of DEV that do not mean it: the shell tests for exactly `1`, as it does for
# each override variable.
DEV_VALUES_THAT_ARE_NOT_ONE = ("0", "", "true", "yes")

# What the timeout of the resolver is set to when a case shows that it ends a call that
# never answers, and the setting that carries it.
TIMEOUT_SETTING = "TOOL_RESOLVE_TIMEOUT"
SHORT_TIMEOUT = "1"


def _after(argv: Sequence[str], flag: str) -> str:
    """The word that follows `flag` in `argv`, which must hold it."""
    return argv[argv.index(flag) + 1]


def _reads(build: Build) -> list[Call]:
    """Every `devcontainer read-configuration` the build made."""
    return [
        call
        for call in build.kit.devcontainer.calls()
        if call.argv[:1] == ("read-configuration",)
    ]


def _the_one_resolution(build: Build) -> StandInCall:
    """The one call of the resolver that a pinned run makes, and an unpinned run does
    not."""
    calls = build.python.calls(TOOL_RESOLVE)
    assert len(calls) == 1, f"the run asked the resolver {len(calls)} times, not once"
    return calls[0]


def _clone(build: Build) -> Call:
    """The one `docker run` that clones into the workspace volume, whose script is its
    input."""
    clones = [
        call
        for call in build.kit.docker.calls()
        if "run" in call.argv[:3] and call.stdin is not None and "clone" in call.stdin
    ]
    assert len(clones) == 1, [call.line for call in build.kit.docker.calls()]
    return clones[0]


def _no_engine_change_was_made(build: Build) -> None:
    assert engine_changes(build.kit) == [], (
        "nothing was made, started, run in or removed"
    )
    assert [line for _, line in build.timeline() if "volume" in line] == [], (
        "the engine was not asked about a volume"
    )
    assert build.kit.devcontainer.calls() == [], "the devcontainer CLI was not reached"


# ---------------------------------------------------------------------------
# what the resolver is asked, and when
# ---------------------------------------------------------------------------


def test_a_pinned_build_asks_the_resolver_once_with_origin_on_standard_input(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    cache = tmp_path / "tool-cache-folder"

    done = build.make("build", TOOL_CACHE_DIR=str(cache))

    assert done.returncode == 0, done.stderr[-800:]
    call = _the_one_resolution(build)
    assert call.value_of("--ref") == REF
    assert call.value_of("--cache-dir") == str(cache), (
        "the cache is the folder TOOL_CACHE_DIR names"
    )
    assert "--dev" not in call.argv
    assert call.stdin is not None and call.stdin.strip() == ORIGIN_URL, (
        "origin, which may carry a credential, is the standard input of the call"
    )
    assert not any(ORIGIN_URL in word for word in call.argv), (
        "and is in no argument of it"
    )
    assert call.environment["GIT_TERMINAL_PROMPT"] == "0", (
        "git is told it may not prompt, since nobody can answer it here"
    )


def test_the_cache_is_the_folder_config_env_names_unless_the_environment_says_another(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    home = tmp_path / "home"
    home.mkdir()

    done = build.make("build", HOME=str(home))

    assert done.returncode == 0, done.stderr[-800:]
    call = _the_one_resolution(build)
    assert call.value_of("--cache-dir") == str(home / ".devcontainer-tool")


@pytest.mark.parametrize("target", ["build", "rebuild"])
def test_a_pinned_run_asks_the_resolver_before_any_volume_exists_or_goes(
    tmp_path: Path, target: str
) -> None:
    build = Build(tmp_path, tool_ref=REF)

    done = build.make(target)

    assert done.returncode == 0, done.stderr[-800:]
    call = _the_one_resolution(build)
    assert call.seen == (), "the devcontainer CLI had not been asked for anything yet"
    assert engine_changes(build.kit, call.before) == [], (
        "no volume was made or removed, and nothing was run, before the ref was "
        "resolved"
    )
    assert engine_changes(build.kit) != [], (
        "and the build that followed made its volumes"
    )


@pytest.mark.parametrize("target", ["build", "rebuild"])
def test_an_unpinned_run_never_asks_the_resolver_and_builds_from_this_checkout(
    tmp_path: Path, target: str
) -> None:
    build = Build(tmp_path)

    done = build.make(target)

    assert done.returncode == 0, done.stderr[-800:]
    assert build.python.calls(TOOL_RESOLVE) == []
    (read,) = _reads(build)
    assert _after(read.argv, "--workspace-folder") == str(build.root)
    assert _after(build.up().argv, "--workspace-folder") == str(build.root)
    dockerfile = build.override()["build"]
    assert isinstance(dockerfile, dict)
    assert dockerfile["dockerfile"] == f"{build.root}/.devcontainer/Dockerfile"


@pytest.mark.parametrize("target", ["build", "rebuild"])
def test_a_pinned_build_reads_and_builds_from_the_export_and_not_from_this_checkout(
    tmp_path: Path, target: str
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    assert build.resolution is not None
    export = str(build.resolution.config_root)

    done = build.make(target)

    assert done.returncode == 0, done.stderr[-800:]
    (read,) = _reads(build)
    assert _after(read.argv, "--workspace-folder") == export
    assert _after(build.up().argv, "--workspace-folder") == export
    override = build.override()
    section = override["build"]
    assert isinstance(section, dict)
    assert section["dockerfile"] == f"{export}/.devcontainer/Dockerfile", (
        "the Dockerfile is the export's, so the image is what the ref says"
    )
    assert section["context"] == f"{export}/.devcontainer"
    assert not any(
        word == str(build.root)
        for call in build.kit.devcontainer.calls()
        for word in call.argv
    ), "the devcontainer CLI is never pointed at this checkout"
    environment = override["containerEnv"]
    assert isinstance(environment, dict)
    assert environment["DEVCONTAINER_TOOL_REF"] == REF


@pytest.mark.parametrize("target", ["build", "rebuild"])
def test_a_pinned_build_of_a_ref_with_a_lockfile_writes_none_into_the_export(
    tmp_path: Path, target: str
) -> None:
    """The subset lock a build honors lives beside a copy of the export's
    configuration in a scratch folder, so what the CLI reads and what it would
    write stay outside the export, which the resolver refuses an export that
    changed for."""
    build = Build(tmp_path, tool_ref=REF)
    assert build.resolution is not None
    export = build.resolution.config_root
    lock = export / ".devcontainer" / "devcontainer-lock.json"
    before = lock.read_text(encoding="utf-8")

    done = build.make(target)

    assert done.returncode == 0, done.stderr[-800:]
    config = _after(build.up().argv, "--config")
    assert not config.startswith(str(export)), (
        "the CLI is given a copy, never the export's own configuration file"
    )
    assert "--frozen-lockfile" in build.up().argv, build.up().argv
    assert lock.read_text(encoding="utf-8") == before, (
        "the build wrote nothing into the export's lockfile"
    )


@pytest.mark.parametrize("target", ["build", "rebuild"])
def test_an_unpinned_build_leaves_no_lockfile_in_this_checkout(
    tmp_path: Path, target: str
) -> None:
    """The CLI reads the lock beside the configuration it is given, and the
    configuration it is given is a copy in a scratch folder, so a build that
    honors the committed lockfile leaves `.devcontainer` as git holds it."""
    build = Build(tmp_path)
    lock = build.root / ".devcontainer" / "devcontainer-lock.json"
    _commit_the_lockfile_of_this_repository(lock.parent)
    before = lock.read_text(encoding="utf-8")

    done = build.make(target)

    assert done.returncode == 0, done.stderr[-800:]
    assert "--frozen-lockfile" in build.up().argv, build.up().argv
    assert "--no-lockfile" not in build.up().argv, build.up().argv
    config = _after(build.up().argv, "--config")
    assert not config.startswith(str(build.root)), (
        "the CLI is given a copy, never this checkout's own configuration file"
    )
    assert lock.read_text(encoding="utf-8") == before, (
        "the build wrote nothing into the checkout's lockfile"
    )


# ---------------------------------------------------------------------------
# the feature lockfile of the checkout and of the export
# ---------------------------------------------------------------------------


def _commit_the_lockfile_of_this_repository(target: Path) -> None:
    """Give the `.devcontainer` folder `target` this repository's committed feature
    lockfile, which the case fails naming the repository when it has none."""
    source = REPO_CONFIG_DIR / "devcontainer-lock.json"
    assert source.is_file(), f"the repository commits no feature lockfile at {source}"
    shutil.copy2(source, target / "devcontainer-lock.json")


def _the_one_lock_subset(build: Build) -> StandInCall:
    """The one materialization of the subset lock a build makes."""
    calls = build.python.calls("lock-subset")
    assert len(calls) == 1, (
        f"a build materializes the subset once: {[call.line for call in calls]}"
    )
    return calls[0]


@pytest.mark.parametrize("target", ["build", "rebuild"])
def test_an_unpinned_build_honors_the_committed_lockfile(
    tmp_path: Path, target: str
) -> None:
    """The build materializes the subset of the committed lock for the features the
    override resolves, hands it to the CLI beside a copy of the configuration with
    `--frozen-lockfile`, and so a feature missing from the lock fails the build
    instead of resolving afresh."""
    build = Build(tmp_path)
    build.kit.devcontainer.keep_file_after("--config")

    done = build.make(target)

    assert done.returncode == 0, done.stderr[-800:]
    argv = build.up().argv
    assert "--frozen-lockfile" in argv, argv
    assert "--no-lockfile" not in argv, "the checkout's lock is honored, not skipped"
    subset = _the_one_lock_subset(build)
    assert subset.value_of("--union") == (
        f"{build.root}/.devcontainer/devcontainer-lock.json"
    )
    assert subset.value_of("--override") == _after(argv, "--override-config"), (
        "the subset covers the features the override resolves"
    )
    config = _after(argv, "--config")
    scratch = Path(subset.value_of("--out")).parent
    assert config == str(scratch / "devcontainer.json"), (
        "the CLI reads the configuration copy the subset sits beside"
    )
    kept = build.up().files.get("--config")
    assert kept is not None, "the CLI is given the configuration copy"
    assert json.loads(kept) == json.loads(
        (build.root / ".devcontainer" / "devcontainer.json").read_text(encoding="utf-8")
    ), "the copy is the checkout's own configuration, as it is"


@pytest.mark.parametrize("target", ["build", "rebuild"])
def test_a_pinned_build_honors_the_lock_of_its_own_export(
    tmp_path: Path, target: str
) -> None:
    """A pinned build reads the lock the exported ref carries, and never this
    checkout's, with the same `--frozen-lockfile` an unpinned build passes."""
    build = Build(tmp_path, tool_ref=REF)
    assert build.resolution is not None
    export = build.resolution.config_root
    build.kit.devcontainer.keep_file_after("--config")

    done = build.make(target)

    assert done.returncode == 0, done.stderr[-800:]
    argv = build.up().argv
    assert "--frozen-lockfile" in argv, argv
    assert "--no-lockfile" not in argv, argv
    subset = _the_one_lock_subset(build)
    assert subset.value_of("--union") == (
        f"{export}/.devcontainer/devcontainer-lock.json"
    ), "the subset comes from the export's own lock"
    config = _after(argv, "--config")
    assert not config.startswith(str(export)), (
        "the CLI is given a copy, never the export's own configuration file"
    )
    lock = export / ".devcontainer" / "devcontainer-lock.json"
    assert lock.is_file(), "the export carries its lock"
    assert _after(argv, "--override-config") == subset.value_of("--override")


@pytest.mark.parametrize("target", ["build", "rebuild"])
def test_a_pinned_build_of_a_ref_without_a_lockfile_keeps_no_lockfile(
    tmp_path: Path, target: str
) -> None:
    """A ref released before the lock existed cannot gain one retroactively, so its
    build keeps the flag that skips the lock, materializes none, and leaves the
    export as it is."""
    build = Build(tmp_path, tool_ref=REF)
    assert build.resolution is not None
    lock = build.resolution.config_root / ".devcontainer" / "devcontainer-lock.json"
    lock.unlink(missing_ok=True)

    done = build.make(target)

    assert done.returncode == 0, done.stderr[-800:]
    argv = build.up().argv
    assert "--no-lockfile" in argv, argv
    assert "--frozen-lockfile" not in argv, argv
    assert "--config" not in argv, "no lock is materialized for a ref that has none"
    assert build.python.calls("lock-subset") == [], (
        "no subset is materialized for a ref that has no lock"
    )


@pytest.mark.parametrize("target", ["build", "rebuild"])
def test_a_build_of_a_checkout_whose_lockfile_is_missing_is_refused(
    tmp_path: Path, target: str
) -> None:
    """A missing lock is not a build that resolves everything afresh: there is no
    fallback, and the refusal names the file that is gone."""
    build = Build(tmp_path)
    _commit_the_lockfile_of_this_repository(build.root / ".devcontainer")
    (build.root / ".devcontainer" / "devcontainer-lock.json").unlink()

    done = build.make(target)

    status = command_status(done)
    assert status != 0, "a build without the lockfile is refused"
    assert "devcontainer-lock.json" in done.stdout + done.stderr


# ---------------------------------------------------------------------------
# DEV=1 is the only switch that widens the refs
# ---------------------------------------------------------------------------


def test_dev_1_reaches_the_resolver_as_dev(tmp_path: Path) -> None:
    build = Build(tmp_path, tool_ref=BRANCH_REF, kind="branch")

    done = build.make("build", DEV="1")

    assert done.returncode == 0, done.stderr[-800:]
    call = _the_one_resolution(build)
    assert call.argv.count("--dev") == 1
    assert call.value_of("--ref") == BRANCH_REF


@pytest.mark.parametrize(
    "value", DEV_VALUES_THAT_ARE_NOT_ONE, ids=["0", "empty", "true", "yes"]
)
def test_no_value_of_dev_but_1_reaches_the_resolver(tmp_path: Path, value: str) -> None:
    build = Build(tmp_path, tool_ref=REF)

    done = build.make("build", DEV=value)

    assert done.returncode == 0, done.stderr[-800:]
    call = _the_one_resolution(build)
    assert "--dev" not in call.argv, f"DEV={value} is not DEV=1"


def test_a_dev_that_is_not_set_does_not_reach_the_resolver(tmp_path: Path) -> None:
    build = Build(tmp_path, tool_ref=REF)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-800:]
    call = _the_one_resolution(build)
    assert "--dev" not in call.argv


# ---------------------------------------------------------------------------
# a resolver that refuses, or that does not answer, stops the build before
# anything exists
# ---------------------------------------------------------------------------

REFUSAL = (
    f"ERROR: tool_ref '{REF}' is not on origin "
    "(https://git.example.invalid/team/general-dev.git)\n"
    "It is neither a tag nor a branch there. Check the spelling, or push it.\n"
)


@pytest.mark.parametrize("target", ["build", "rebuild"])
def test_a_resolver_that_refuses_stops_the_run_with_its_message_and_makes_nothing(
    tmp_path: Path, target: str
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    build.python.answer(TOOL_RESOLVE, returncode=1, stderr=REFUSAL)

    done = build.make(target)

    assert done.returncode != 0
    assert REFUSAL in done.stderr, (
        "the resolver's own message reaches the person, unchanged"
    )
    assert len(build.python.calls(TOOL_RESOLVE)) == 1
    _no_engine_change_was_made(build)


def test_a_resolver_that_does_not_answer_is_ended_by_the_timeout_the_environment_sets(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    build.python.answer(TOOL_RESOLVE, hang=True)

    done = build.make("build", **{TIMEOUT_SETTING: SHORT_TIMEOUT})

    assert done.returncode != 0
    assert TIMEOUT_SETTING in done.stderr, (
        "the message names the setting that bounds the call"
    )
    assert f"within {SHORT_TIMEOUT}s" in done.stderr, done.stderr
    assert REF in done.stderr, "and the ref that was being resolved"
    _no_engine_change_was_made(build)


@pytest.mark.parametrize(
    "value",
    [
        "0",
        "inf",
        "abc",
        "-1",
        "10s",
        "1.5",
        "010",
        " 5",
        "5 ",
        # A number the timeout command cannot count is not a bound: it warns and runs
        # the call with none, so it is refused here, as a number of more digits than it
        # takes is.
        "9" * 20,
        "1" + "0" * 8,
    ],
)
def test_a_timeout_that_is_not_in_whole_seconds_is_refused_before_anything_is_made(
    tmp_path: Path, value: str
) -> None:
    build = Build(tmp_path, tool_ref=REF)

    done = build.make("build", **{TIMEOUT_SETTING: value})

    assert done.returncode != 0
    assert (
        f"{TIMEOUT_SETTING} is '{value}', which is not a whole number of seconds of 1 "
        "or more" in done.stderr
    ), done.stderr
    assert "no unit" in done.stderr, "and the message says what a value looks like"
    assert build.python.calls(TOOL_RESOLVE) == [], "the resolver was not run with it"
    _no_engine_change_was_made(build)


@pytest.mark.parametrize("value", ["1", "7", "120", "3600", "99999999"])
def test_a_timeout_that_is_a_whole_number_of_seconds_is_used(
    tmp_path: Path, value: str
) -> None:
    build = Build(tmp_path, tool_ref=REF)

    done = build.make("build", **{TIMEOUT_SETTING: value})

    assert done.returncode == 0, done.stderr[-800:]
    assert len(build.python.calls(TOOL_RESOLVE)) == 1


@pytest.mark.parametrize("status", [125, 126, 127, 137, 143])
def test_a_resolver_ended_by_a_signal_or_timeout_command_is_refused_naming_the_status(
    tmp_path: Path, status: int
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    build.python.answer(TOOL_RESOLVE, returncode=status)

    done = build.make("build")

    assert done.returncode != 0
    assert f"Resolving tool_ref '{REF}' ended with status {status}" in done.stderr, (
        done.stderr
    )
    assert "128 plus the number of the signal" in done.stderr
    _no_engine_change_was_made(build)


def test_a_resolver_that_refuses_keeps_the_status_it_gave(tmp_path: Path) -> None:
    """`make` exits 2 for any recipe that fails, so the status of the script is the
    `Error N` that it prints, and the resolver here answers with one that `make` itself
    never gives."""
    chosen = 3
    build = Build(tmp_path, tool_ref=REF)
    build.python.answer(TOOL_RESOLVE, returncode=chosen, stderr=REFUSAL)

    done = build.make("build")

    assert f"Error {chosen}\n" in done.stderr, done.stderr[-800:]
    assert REFUSAL in done.stderr
    assert "ended with status" not in done.stderr


# The four commands that resolve the ref of a pinned profile, each with what the engine
# holds when it is run: `up` is run with a container and with none, since it builds one
# when there is none.
_RESOLVING_RUNS = [
    pytest.param("build", False, id="build"),
    pytest.param("rebuild", False, id="rebuild"),
    pytest.param("up", False, id="up with no container"),
    pytest.param("up", True, id="up with a container"),
    pytest.param("reopen", True, id="reopen"),
]


def _a_pinned_run(tmp_path: Path, container: bool) -> Build:
    build = Build(tmp_path, tool_ref=REF)
    if container:
        _a_container_whose_workspace_the_export_names(build)
    return build


def _the_remedy_names_only(
    command: str, done: subprocess.CompletedProcess[str]
) -> None:
    """The refusal tells the person to run `make <command>` and no other of the four."""
    assert f"make {command} PROFILE={PROFILE}" in done.stderr, done.stderr
    for other in {"build", "rebuild", "up", "reopen"} - {command}:
        assert f"make {other} PROFILE=" not in done.stderr, (
            f"it names make {other}: {done.stderr}"
        )


@pytest.mark.parametrize(("command", "container"), _RESOLVING_RUNS)
def test_a_timeout_setting_that_is_refused_names_the_command_that_ran(
    tmp_path: Path, command: str, container: bool
) -> None:
    build = _a_pinned_run(tmp_path, container)

    done = build.make(command, SKIP_VSCODE_SERVER_SEED="1", **{TIMEOUT_SETTING: "0"})

    assert done.returncode != 0
    assert (
        f"{TIMEOUT_SETTING}=<seconds> make {command} PROFILE={PROFILE}" in done.stderr
    )
    _the_remedy_names_only(command, done)


@pytest.mark.parametrize(("command", "container"), _RESOLVING_RUNS)
def test_a_resolver_that_does_not_finish_names_the_command_that_ran(
    tmp_path: Path, command: str, container: bool
) -> None:
    build = _a_pinned_run(tmp_path, container)
    build.python.answer(TOOL_RESOLVE, hang=True)

    done = build.make(
        command, SKIP_VSCODE_SERVER_SEED="1", **{TIMEOUT_SETTING: SHORT_TIMEOUT}
    )

    assert done.returncode != 0
    assert f"within {SHORT_TIMEOUT}s" in done.stderr, done.stderr
    assert (
        f"{TIMEOUT_SETTING}=<seconds> make {command} PROFILE={PROFILE}" in done.stderr
    )
    _the_remedy_names_only(command, done)


@pytest.mark.parametrize(("command", "container"), _RESOLVING_RUNS)
def test_a_resolver_that_a_signal_ended_names_the_command_that_ran(
    tmp_path: Path, command: str, container: bool
) -> None:
    build = _a_pinned_run(tmp_path, container)
    build.python.answer(TOOL_RESOLVE, returncode=143)

    done = build.make(command, SKIP_VSCODE_SERVER_SEED="1")

    assert done.returncode != 0
    assert "ended with status 143" in done.stderr, done.stderr
    # The command is in bold, so the escape that starts the bold is between the colon
    # and `make`.
    assert re.search(
        rf"Run it again:\s+\S*make {command} PROFILE={PROFILE}\b", done.stderr
    ), done.stderr
    _the_remedy_names_only(command, done)


INCOMPLETE_ANSWER = "without a commit, a kind and a folder that holds .devcontainer"


@pytest.mark.parametrize("missing", ["TOOL_KIND", "TOOL_COMMIT", "TOOL_CONFIG_ROOT"])
def test_an_answer_that_lacks_a_line_the_build_reads_is_refused_and_makes_nothing(
    tmp_path: Path, missing: str
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    assert build.resolution is not None
    kept = [
        line
        for line in build.resolution.lines.splitlines()
        if not line.startswith(f"{missing}=")
    ]
    build.python.answer(TOOL_RESOLVE, stdout="\n".join(kept) + "\n")

    done = build.make("build")

    assert done.returncode != 0
    assert INCOMPLETE_ANSWER in done.stderr, done.stderr
    _no_engine_change_was_made(build)


def test_an_answer_naming_a_folder_with_no_devcontainer_is_refused_and_makes_nothing(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    assert build.resolution is not None
    empty = tmp_path / "an-export-with-nothing-in-it"
    empty.mkdir()
    build.python.answer(
        TOOL_RESOLVE, stdout=replace(build.resolution, config_root=empty).lines
    )

    done = build.make("build")

    assert done.returncode != 0
    assert INCOMPLETE_ANSWER in done.stderr, done.stderr
    _no_engine_change_was_made(build)


def _stand_in_path(tmp_path: Path, *tools: str) -> Path:
    """A folder holding links to `tools` and nothing else, to be the whole of a PATH."""
    folder = tmp_path / "only-these"
    folder.mkdir()
    for tool in tools:
        found = shutil.which(tool)
        assert found is not None, f"{tool} must be installed to run this suite"
        (folder / tool).symlink_to(found)
    return folder


# What a caller says needed the timeout command, which the refusal of a machine that has
# none repeats: each caller names its own call, so the message is never about another.
NEEDED_BY = "the call that a case of this suite says it has to bound"


def _timer_named(tmp_path: Path, path: Path) -> subprocess.CompletedProcess[str]:
    """`rdc_timeout_command` run with `path` as its PATH, over the library container.sh
    sources, for a call named `NEEDED_BY`."""
    body = _function_body(
        "rdc_timeout_command", _CONTAINER_SH.read_text(encoding="utf-8")
    )
    script = (
        "set -euo pipefail\n"
        f'source "{_LIB_SH}"\n'
        f"rdc_timeout_command() {{\n{body}\n}}\n"
        f'rdc_timeout_command "{NEEDED_BY}"\n'
    )
    return subprocess.run(
        [shutil.which("bash") or "bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": str(path), "HOME": str(tmp_path)},
        check=False,
        timeout=command_timeout(),
    )


@pytest.mark.parametrize("name", ["timeout", "gtimeout"])
def test_the_command_that_ends_a_call_is_found_by_either_name(
    tmp_path: Path, name: str
) -> None:
    path = _stand_in_path(tmp_path, "sed", "tr", "true")
    (path / name).symlink_to(path / "true")

    done = _timer_named(tmp_path, path)

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == name


def test_a_machine_with_neither_timeout_nor_gtimeout_is_told_what_to_install(
    tmp_path: Path,
) -> None:
    path = _stand_in_path(tmp_path, "sed", "tr")

    done = _timer_named(tmp_path, path)

    assert done.returncode != 0
    assert "timeout" in done.stderr and "coreutils" in done.stderr, done.stderr
    assert NEEDED_BY in done.stderr, "and it says which call needed the command"
    assert "tool_ref" not in done.stderr, "and no other call is named in its place"
    assert done.stdout.strip() == "", "and no name is printed for a caller to run"


# ---------------------------------------------------------------------------
# what a pinned build no longer checks, and what an unpinned one still does
# ---------------------------------------------------------------------------


def _dirty_config(build: Build) -> None:
    dockerfile = build.root / ".devcontainer" / "Dockerfile"
    dockerfile.write_text(
        dockerfile.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8"
    )


def test_a_pinned_build_does_not_refuse_a_configuration_that_is_not_committed(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    _dirty_config(build)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-800:]
    assert ".devcontainer has uncommitted changes" not in done.stderr
    assert build.up().argv[0] == "up", (
        "the container was built: this checkout's file is not read"
    )


def test_an_unpinned_build_still_refuses_a_configuration_that_is_not_committed(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    _dirty_config(build)

    done = build.make("build")

    assert done.returncode != 0
    assert ".devcontainer has uncommitted changes" in done.stderr, done.stderr
    assert build.python.calls(TOOL_RESOLVE) == []
    assert build.kit.devcontainer.calls() == []


# ---------------------------------------------------------------------------
# the volume is seeded from origin at the ref, on the local engine too
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["tag", "branch"])
def test_a_pinned_build_clones_origin_at_the_ref_of_a_tag_or_a_branch(
    tmp_path: Path, kind: str
) -> None:
    ref = REF if kind == "tag" else BRANCH_REF
    build = Build(tmp_path, tool_ref=ref, kind=kind)

    done = build.make("build", DEV="1")

    assert done.returncode == 0, done.stderr[-800:]
    clone = _clone(build)
    assert clone.stdin is not None
    assert build.resolution is not None
    lines = clone.stdin.splitlines()
    assert f"clone --branch '{ref}' '{ORIGIN_URL}' " in clone.stdin, clone.stdin
    cloning = next(n for n, line in enumerate(lines) if " clone " in f" {line} ")
    detaching = [n for n, line in enumerate(lines) if "checkout --detach" in line]
    assert len(detaching) == 1 and detaching[0] > cloning, (
        "the clone is detached at the commit the resolver found, whatever the kind of "
        "the ref"
    )
    assert lines[detaching[0]].count(f"'{build.resolution.commit}'") == 1
    assert f"{WORKSPACE_VOLUME}:" in " ".join(clone.argv)
    assert not any(word.startswith(f"{build.root}:") for word in clone.argv), (
        "this checkout is not mounted: the seed clones origin, as a remote engine's "
        "does"
    )


def test_a_pinned_build_of_a_commit_clones_origin_and_detaches_at_the_commit(
    tmp_path: Path,
) -> None:
    commit = "a" * 40
    build = Build(tmp_path, tool_ref=commit, kind="commit")
    assert build.resolution is not None

    done = build.make("build", DEV="1")

    assert done.returncode == 0, done.stderr[-800:]
    clone = _clone(build)
    assert clone.stdin is not None
    lines = clone.stdin.splitlines()
    cloning = next(n for n, line in enumerate(lines) if " clone " in f" {line} ")
    assert "--branch" not in lines[cloning], (
        "a commit is not a branch name for git to check out"
    )
    assert f"'{ORIGIN_URL}'" in lines[cloning]
    detaching = [n for n, line in enumerate(lines) if "checkout --detach" in line]
    assert len(detaching) == 1 and detaching[0] > cloning
    assert lines[detaching[0]].count(f"'{build.resolution.commit}'") == 1, (
        "it detaches at the commit the resolver found, in full"
    )


def test_the_credential_of_a_pinned_clone_travels_on_standard_input_and_in_no_argument(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-800:]
    clone = _clone(build)
    assert clone.stdin is not None and build.secret in clone.stdin
    for stub in (build.kit.docker, build.kit.devcontainer, build.kit.code):
        for call in stub.calls():
            assert build.secret not in call.line, (
                f"the credential is in an argument: {call.line}"
            )
    for resolution in build.python.calls():
        assert build.secret not in resolution.line
    assert build.secret not in done.stdout + done.stderr


# What can stand before the host in the URL of origin and is not a password: a token as
# the user name, which fails at authentication, and which the documents say never
# belongs in the URL. A password is refused (`tests/test_origin_password_paths.py`).
USER_INFO = {"token as the user": "{secret}"}
ORIGIN_HOST_AND_PATH = ORIGIN_URL.removeprefix("https://")


def _origin_holding(build: Build, form: str) -> tuple[str, str]:
    """Make the origin of the checkout carry `form` of user-info; the URL and the secret
    in it."""
    secret = f"url-secret-{uuid.uuid4().hex}"
    url = f"https://{USER_INFO[form].format(secret=secret)}@{ORIGIN_HOST_AND_PATH}"
    git(build.root, "remote", "set-url", "origin", url)
    return url, secret


@pytest.mark.parametrize("form", USER_INFO)
def test_a_secret_in_the_url_of_origin_is_not_printed_and_not_cloned_with(
    tmp_path: Path, form: str
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    url, secret = _origin_holding(build, form)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-800:]
    assert secret not in done.stdout + done.stderr
    assert f"cloning {ORIGIN_URL} ({REF}) into {WORKSPACE_VOLUME}" in done.stdout
    clone = _clone(build)
    assert clone.stdin is not None
    assert f"clone --branch '{REF}' '{ORIGIN_URL}' " in clone.stdin
    holding = [line for line in clone.stdin.splitlines() if secret in line]
    assert all(".git-credentials" in line for line in holding), (
        "the credential is in the file the seed writes for git and in no other line of "
        "it"
    )
    stdin = _the_one_resolution(build).stdin
    assert stdin is not None and stdin.strip() == url, (
        "the resolver is given origin whole, on its standard input, which is where it "
        "reads it"
    )


@pytest.mark.parametrize("form", USER_INFO)
def test_a_failed_pinned_clone_names_origin_with_no_user_info(
    tmp_path: Path, form: str
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    _, secret = _origin_holding(build, form)
    build.kit.docker.answer(
        "run", "sh", "-s", returncode=1, stderr="fatal: the clone failed\n"
    )

    done = build.make("build")

    assert done.returncode != 0
    assert f"Cloning {ORIGIN_URL} into the volume failed" in done.stderr, done.stderr
    assert (
        f"tool_ref '{REF}' is not on origin after all, or its commit is not reachable "
        "from a branch or tag"
    ) in done.stderr, (
        "the second cause is the ref, which the resolver had found a moment ago"
    )
    assert f"branch '{REF}' is not on origin after all" not in done.stderr, (
        "a pinned ref is not called a branch, which would send the person to push one"
    )
    assert secret not in done.stdout + done.stderr


# What a pinned build says of an origin that is not an https URL: the form of the
# address, described by its kind and never by its text, which can hold a secret. The
# seed stores the credential of the clone as an https one, so an http origin is refused
# with the rest. Each case is the address (the secret is put in the ones that can hold
# one) and what the message calls it after "origin is".
NOT_HTTPS = {
    "http": ("http://git.example.invalid/team/general-dev.git", "an http URL"),
    "http with a user name": (
        "http://{secret}@git.example.invalid/team/general-dev.git",
        "an http URL",
    ),
    "ssh": ("ssh://git@git.example.invalid/team/general-dev.git", "an ssh URL"),
    "ssh with a token as the user": (
        "ssh://{secret}@git.example.invalid/team/general-dev.git",
        "an ssh URL",
    ),
    "scp-like": (
        "git@git.example.invalid:team/general-dev.git",
        "an scp-like ssh address",
    ),
    "git": ("git://git.example.invalid/team/general-dev.git", "a git URL"),
    "file": ("file:///srv/git/general-dev.git", "a file URL"),
    "other scheme": (
        "ftp://{secret}@git.example.invalid/general-dev.git",
        "a URL that is neither http nor https",
    ),
    "local path": ("/srv/git/general-dev.git", "a local path"),
}


@pytest.mark.parametrize("form", NOT_HTTPS)
def test_a_pinned_build_refuses_an_origin_that_is_not_https_before_anything_is_made(
    tmp_path: Path, form: str
) -> None:
    template, described = NOT_HTTPS[form]
    secret = f"url-secret-{uuid.uuid4().hex}"
    url = template.format(secret=secret)
    build = Build(tmp_path, tool_ref=REF)
    git(build.root, "remote", "set-url", "origin", url)

    done = build.make("build")

    assert done.returncode != 0
    assert (
        "A pinned tool_ref needs an https origin, and this checkout's origin is "
        f"{described}" in done.stderr
    ), done.stderr
    assert "the credential the clone uses is an https one" in done.stderr, "it says why"
    assert "git remote set-url origin https://<host>/<owner>/<repo>.git" in done.stderr
    assert url not in done.stdout + done.stderr, (
        "the message names the kind of address, not it"
    )
    assert secret not in done.stdout + done.stderr
    assert build.python.calls(TOOL_RESOLVE) == []
    _no_engine_change_was_made(build)


def test_a_pinned_build_does_not_refuse_an_https_origin(tmp_path: Path) -> None:
    build = Build(tmp_path, tool_ref=REF)
    git(build.root, "remote", "set-url", "origin", f"https://{ORIGIN_HOST_AND_PATH}")

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-800:]
    assert "needs an https origin" not in done.stderr


def test_a_pinned_build_needs_the_credential_for_origin_even_on_the_local_engine(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    git(build.root, "config", "--unset", "credential.helper")

    done = build.make("build")

    assert done.returncode != 0
    assert "no git credentials" in done.stderr, done.stderr
    assert NO_CREDENTIALS_LINE in done.stderr, done.stderr
    _no_engine_change_was_made(build)


def test_a_pinned_build_of_a_checkout_with_no_origin_is_refused_before_anything_is_made(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    git(build.root, "remote", "remove", "origin")

    done = build.make("build")

    assert done.returncode != 0
    assert "This checkout has no origin remote" in done.stderr, done.stderr
    assert "git remote add origin" in done.stderr
    assert build.python.calls(TOOL_RESOLVE) == [], (
        "there is no origin to hand the resolver"
    )
    _no_engine_change_was_made(build)


# ---------------------------------------------------------------------------
# the stand-in resolver says what the real one says, and the export is what is read
# ---------------------------------------------------------------------------


def test_the_stand_ins_answer_is_the_text_the_resolver_prints(tmp_path: Path) -> None:
    answer = resolution_of(tmp_path, REF)
    module = tool_ref_module()

    printed = module.render(
        module.Resolution(answer.ref, answer.kind, answer.commit, answer.config_root)
    )

    assert answer.lines == printed


def test_an_export_that_sets_no_workspace_folder_is_refused_naming_the_exported_file(
    tmp_path: Path,
) -> None:
    """`up` builds and then opens the window, which is where the folder of the export is
    read."""
    build = Build(tmp_path, tool_ref=REF)
    assert build.resolution is not None
    configuration = base_configuration()
    inner = configuration["configuration"]
    assert isinstance(inner, dict)
    del inner["workspaceFolder"]
    build.kit.devcontainer.answer(
        "read-configuration", stdout=json.dumps(configuration) + "\n"
    )

    done = build.make("up", SKIP_VSCODE_SERVER_SEED="1")

    exported = build.resolution.config_root / ".devcontainer" / "devcontainer.json"
    assert done.returncode != 0
    assert f"{exported} does not set workspaceFolder" in done.stderr, done.stderr
    assert str(build.root / ".devcontainer" / "devcontainer.json") not in done.stderr, (
        "this checkout's file is not the one that was read"
    )


# ---------------------------------------------------------------------------
# a run that reads the configuration of a pinned profile resolves the ref first
# ---------------------------------------------------------------------------


def _a_container_whose_workspace_the_export_names(build: Build) -> None:
    """The engine holds the profile's container, and the configuration read names its
    folder."""
    a_container(build)
    build.kit.devcontainer.answer(
        "read-configuration",
        stdout=json.dumps(base_configuration(workspaceFolder=WORKSPACE)) + "\n",
    )


def test_reopen_of_a_pinned_profile_resolves_the_ref_and_reads_the_folder_from_export(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    assert build.resolution is not None
    export = str(build.resolution.config_root)
    _a_container_whose_workspace_the_export_names(build)

    done = build.make("reopen", SKIP_VSCODE_SERVER_SEED="1")

    assert done.returncode == 0, done.stderr[-800:]
    call = _the_one_resolution(build)
    assert call.value_of("--ref") == REF
    assert call.stdin is not None and call.stdin.strip() == ORIGIN_URL
    (read,) = _reads(build)
    assert _after(read.argv, "--workspace-folder") == export, (
        "the folder of the window is the export's, never this checkout's"
    )
    assert not any(
        word == str(build.root)
        for call in build.kit.devcontainer.calls()
        for word in call.argv
    ), "the devcontainer CLI is never pointed at this checkout"
    (opened,) = build.kit.code.calls()
    assert authority_of(opened)[2] == WORKSPACE


def test_reopen_of_a_pinned_profile_stops_with_the_message_of_a_resolver_that_refuses(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    _a_container_whose_workspace_the_export_names(build)
    build.python.answer(TOOL_RESOLVE, returncode=1, stderr=REFUSAL)

    done = build.make("reopen", SKIP_VSCODE_SERVER_SEED="1")

    assert done.returncode != 0
    assert REFUSAL in done.stderr, (
        "the resolver's own message reaches the person, unchanged"
    )
    assert len(build.python.calls(TOOL_RESOLVE)) == 1
    assert _reads(build) == [], (
        "no configuration was read, from this checkout or from anywhere"
    )
    assert build.kit.code.calls() == [], "no window was opened"


def test_reopen_of_a_pinned_profile_of_a_checkout_with_no_origin_is_refused(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    _a_container_whose_workspace_the_export_names(build)
    git(build.root, "remote", "remove", "origin")

    done = build.make("reopen", SKIP_VSCODE_SERVER_SEED="1")

    assert done.returncode != 0
    assert "This checkout has no origin remote" in done.stderr, done.stderr
    assert "by a build and a reopen alike" in collapse(done.stderr), (
        "the refusal says that a reopen reads origin too, and not only a build"
    )
    assert build.python.calls(TOOL_RESOLVE) == [], (
        "there is no origin to hand the resolver"
    )
    assert _reads(build) == [] and build.kit.code.calls() == []


def test_reopen_of_a_pinned_profile_with_no_container_never_asks_the_resolver(
    tmp_path: Path,
) -> None:
    """A person with no container is told so first. The resolver waits on origin, so
    asking it before the container is looked for makes that person wait and then hears
    of origin."""
    build = Build(tmp_path, tool_ref=REF)

    done = build.make("reopen", SKIP_VSCODE_SERVER_SEED="1")

    assert done.returncode != 0
    assert "No container for profile" in done.stderr, done.stderr[-800:]
    assert build.python.calls(TOOL_RESOLVE) == [], "the resolver was not asked"
    assert _reads(build) == [] and build.kit.code.calls() == []


def test_up_of_a_pinned_profile_that_has_its_container_asks_the_resolver_once(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    assert build.resolution is not None
    _a_container_whose_workspace_the_export_names(build)

    done = build.make("up", SKIP_VSCODE_SERVER_SEED="1")

    assert done.returncode == 0, done.stderr[-800:]
    _the_one_resolution(build)
    (read,) = _reads(build)
    assert _after(read.argv, "--workspace-folder") == str(build.resolution.config_root)


def _a_stopped_container_whose_workspace_the_export_names(build: Build) -> None:
    """The engine holds the profile's container, stopped, so `up` has to start it."""
    _a_container_whose_workspace_the_export_names(build)
    build.kit.docker.answer("inspect", CONTAINER, STATE_FORMAT, stdout="exited\n")


def test_up_of_a_pinned_profile_with_a_ref_that_is_refused_starts_and_pushes_nothing(
    tmp_path: Path,
) -> None:
    """`up` of a container that exists used to start it and push the profile into it
    before it read the configuration at the end, so a refusal that says nothing was made
    came after both."""
    build = Build(tmp_path, tool_ref=REF)
    _a_stopped_container_whose_workspace_the_export_names(build)
    build.python.answer(TOOL_RESOLVE, returncode=1, stderr=REFUSAL)

    done = build.make("up", SKIP_VSCODE_SERVER_SEED="1")

    assert done.returncode != 0
    assert REFUSAL in done.stderr, (
        "the resolver's own message reaches the person, unchanged"
    )
    assert len(build.python.calls(TOOL_RESOLVE)) == 1
    assert engine_changes(build.kit) == [], "the container was not started"
    assert build.pushes() == [], "no profile was pushed into it"
    assert _reads(build) == [] and build.kit.code.calls() == []


def test_up_of_a_pinned_profile_resolves_the_ref_before_it_starts_or_pushes(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    _a_stopped_container_whose_workspace_the_export_names(build)

    done = build.make("up", SKIP_VSCODE_SERVER_SEED="1")

    assert done.returncode == 0, done.stderr[-800:]
    resolution = _the_one_resolution(build)
    assert engine_changes(build.kit, resolution.before) == [], (
        "the container was started before the ref was resolved"
    )
    assert engine_changes(build.kit) == [f"start {CONTAINER}"], (
        "it was started after that"
    )
    subcommands = [call.subcommand for call in build.python.calls()]
    assert subcommands.index(TOOL_RESOLVE) < subcommands.index("profile-push"), (
        subcommands
    )


def test_an_unpinned_reopen_never_asks_the_resolver_and_reads_this_checkout(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    _a_container_whose_workspace_the_export_names(build)

    done = build.make("reopen", SKIP_VSCODE_SERVER_SEED="1")

    assert done.returncode == 0, done.stderr[-800:]
    assert build.python.calls(TOOL_RESOLVE) == []
    (read,) = _reads(build)
    assert _after(read.argv, "--workspace-folder") == str(build.root)


def _this_checkout(tmp_path: Path) -> str:
    """The folder that `REPO_ROOT` names in the runs of `rdc_config_root`."""
    return str(tmp_path / "this-checkout")


def _config_root_with(
    tmp_path: Path, *, tool_ref: str, resolved: str
) -> subprocess.CompletedProcess[str]:
    """`rdc_config_root` run for a profile with `tool_ref`, once a resolver found
    `resolved`."""
    body = _function_body("rdc_config_root", _CONTAINER_SH.read_text(encoding="utf-8"))
    script = (
        "set -euo pipefail\n"
        f'source "{_LIB_SH}"\n'
        f"REPO_ROOT={_this_checkout(tmp_path)!r}\n"
        f"PROFILE={PROFILE!r}\n"
        f"TOOL_REF={tool_ref!r}\n"
        f"RDC_TOOL_CONFIG_ROOT={resolved!r}\n"
        f"rdc_config_root() {{\n{body}\n}}\n"
        "rdc_config_root\n"
    )
    return subprocess.run(
        [shutil.which("bash") or "bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        check=False,
        timeout=command_timeout(),
    )


def test_a_pinned_profile_that_was_never_resolved_has_no_configuration_root(
    tmp_path: Path,
) -> None:
    done = _config_root_with(tmp_path, tool_ref=REF, resolved="")

    assert done.returncode != 0
    assert done.stdout.strip() == "", "no folder is printed for a caller to read from"
    assert _this_checkout(tmp_path) not in done.stderr
    assert REF in done.stderr and PROFILE in done.stderr, done.stderr
    assert "resolve" in done.stderr, done.stderr


def test_the_configuration_root_is_the_export_once_resolved_and_the_checkout_for_no_pin(
    tmp_path: Path,
) -> None:
    export = str(tmp_path / "export")

    pinned = _config_root_with(tmp_path, tool_ref=REF, resolved=export)
    unpinned = _config_root_with(tmp_path, tool_ref="", resolved="")

    assert pinned.returncode == 0 and pinned.stdout.strip() == export, pinned.stderr
    assert unpinned.returncode == 0, unpinned.stderr
    assert unpinned.stdout.strip() == _this_checkout(tmp_path)
