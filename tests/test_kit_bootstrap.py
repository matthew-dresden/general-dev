"""The bootstrap that puts `gd_kit` on the path of the four files that run on their own.

Four tracked files import `gd_kit` although no `PYTHONPATH` reaches the process they run
in: the hook `.claude/hooks/deny_bypass.py`, the postAttach script
`.devcontainer/resmon-disks.py`, the workspace guard the container runs from a file the
delivery plants, and the relay listener the azure module ships to its VM. Each carries
the same bootstrap: it walks up from the file's own location (its `realpath`, so a
symlink to the file resolves into the tree the file lives in) to the directory that
holds `packages/gd-kit/src`, and puts that directory on `sys.path`; when no directory
above the file holds the kit, the run ends with a non-zero status and a message naming
the path that was looked for. The working directory and the environment are never read.

These cases run each file as a program, under an interpreter in isolated mode (`-I`,
which ignores `PYTHONPATH` and puts no directory of its own on the path), from a copy of
the repository that carries the file at its own path. One run has the kit beside it (a
copy of the real package under `packages/gd-kit/src`), one has the tree without the kit,
so a file that does not look for the kit cannot pass the second run by accident, and one
reaches the planted file through a symlink that lives in a directory of its own with the
working directory somewhere else, which is how the postAttach script is invoked at every
attach and as good as how the listener runs under systemd, whose child has no working
directory of its own. The symlink run is what holds the bootstrap to the file's
`realpath`: a walk that started from the working directory, or from an unresolved
`__file__`, would walk away from the tree and end the run.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root

_TIMEOUT_ENV_VAR = "KIT_BOOTSTRAP_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 120.0

# The directory of the kit inside a tree shaped like the repository, named in full in
# the bootstrap's failure message, which these cases hold every file to.
_KIT_TAIL = "packages/gd-kit/src"


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _timeout() -> float:
    return read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)


@dataclass(frozen=True)
class Scenario:
    """How one file is run as a program, and what a run beside the kit answers."""

    relative: str
    arguments: tuple[str, ...] = ()
    stdin: str = ""
    environment: dict[str, str] | None = None
    files: dict[str, str] | None = None
    folders: tuple[str, ...] = ()
    status: int = 0
    stdout_ends_with: str = ""
    stderr_startswith: str = ""
    stderr_contains: str = ""


def _hook_event() -> str:
    return json.dumps({"tool_input": {"command": "git status"}})


def _scenarios() -> dict[str, Scenario]:
    return {
        ".claude/hooks/deny_bypass.py": Scenario(
            relative=".claude/hooks/deny_bypass.py",
            stdin=_hook_event(),
        ),
        ".devcontainer/resmon-disks.py": Scenario(
            relative=".devcontainer/resmon-disks.py",
            environment={"RESMON_DISK_MOUNTS": "/proc"},
            files={"home/.vscode-server/data/Machine/settings.json": "{}"},
            stdout_ends_with="resmon-disks: resmon.disk.drives = ['proc'] "
            "(from /proc)\n",
        ),
        ".claude/plugins/devcontainer/scripts/devcontainer_config/workspace_guard.py": (
            Scenario(
                relative=".claude/plugins/devcontainer/scripts/"
                "devcontainer_config/workspace_guard.py",
                arguments=("an-empty-workspace",),
                folders=("an-empty-workspace",),
                status=2,
                stderr_startswith="workspace-guard: there is no git repository under",
            )
        ),
        "provider/azure/modules/compute/gd-relay-listener.py": Scenario(
            relative="provider/azure/modules/compute/gd-relay-listener.py",
            status=2,
            stderr_contains="usage:",
        ),
    }


def _a_tree_with_the_file(tmp_path: Path, scenario: Scenario) -> Path:
    """A copy of the repository shaped enough for the bootstrap: the file at its own
    path, and each file of `files` beside the run."""
    tree = tmp_path / "tree"
    source = _root() / scenario.relative
    delivered = tree / scenario.relative
    delivered.parent.mkdir(parents=True)
    shutil.copy(source, delivered)
    for name, text in (scenario.files or {}).items():
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for name in scenario.folders:
        (tree / name).mkdir(parents=True, exist_ok=True)
    return tree


def _with_the_kit(tree: Path) -> None:
    """Copy the real kit package under `packages/gd-kit/src` of `tree`."""
    source = _root() / "packages" / "gd-kit" / "src"
    for path in sorted(source.rglob("*.py")):
        target = tree / _KIT_TAIL / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(path, target)


def _run(
    tree: Path,
    scenario: Scenario,
    *,
    program: Path | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    environment = {
        name: value for name, value in os.environ.items() if name != "PYTHONPATH"
    }
    home = tree / "home"
    home.mkdir(exist_ok=True)
    environment["HOME"] = str(home)
    if scenario.environment is not None:
        environment.update(scenario.environment)
    arguments = [
        str(tree / argument) if (tree / argument).exists() else argument
        for argument in scenario.arguments
    ]
    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(program if program is not None else tree / scenario.relative),
            *arguments,
        ],
        input=scenario.stdin,
        capture_output=True,
        text=True,
        check=False,
        cwd=str(tree if cwd is None else cwd),
        env=environment,
        timeout=_timeout(),
    )


def _the_run_answered(
    scenario: Scenario, done: subprocess.CompletedProcess[str]
) -> None:
    assert done.returncode == scenario.status, (done.stdout, done.stderr)
    if scenario.stdout_ends_with:
        assert done.stdout.endswith(scenario.stdout_ends_with), done.stdout
    if scenario.stderr_startswith:
        assert done.stderr.startswith(scenario.stderr_startswith), done.stderr
    if scenario.stderr_contains:
        assert scenario.stderr_contains in done.stderr, done.stderr


@pytest.mark.parametrize("scenario", _scenarios().values(), ids=list(_scenarios()))
def test_a_run_beside_the_kit_reaches_the_kit_through_the_bootstrap(
    scenario: Scenario, tmp_path: Path
) -> None:
    tree = _a_tree_with_the_file(tmp_path, scenario)
    _with_the_kit(tree)

    done = _run(tree, scenario)

    _the_run_answered(scenario, done)


@pytest.mark.parametrize("scenario", _scenarios().values(), ids=list(_scenarios()))
def test_a_run_without_the_kit_ends_naming_where_the_kit_was_looked_for(
    scenario: Scenario, tmp_path: Path
) -> None:
    tree = _a_tree_with_the_file(tmp_path, scenario)

    done = _run(tree, scenario)

    assert done.returncode != 0, (done.returncode, done.stdout, done.stderr)
    assert _KIT_TAIL in done.stderr, done.stderr


@pytest.mark.parametrize("scenario", _scenarios().values(), ids=list(_scenarios()))
def test_a_run_through_a_symlink_in_another_directory_reaches_the_kit(
    scenario: Scenario, tmp_path: Path
) -> None:
    """The run reaches the kit when the file is reached through a symlink that lives
    in a directory of its own and the working directory is somewhere else entirely,
    which is the postAttach spelling for the resmon script and as good as the
    systemd spelling for the listener: only the file's `realpath` names the tree
    that carries the kit, so a walk that started from the working directory or from
    an unresolved `__file__` would walk away from the tree and end this run."""
    tree = _a_tree_with_the_file(tmp_path, scenario)
    _with_the_kit(tree)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = elsewhere / Path(scenario.relative).name
    link.symlink_to(tree / scenario.relative)
    working = tmp_path / "somewhere-else"
    working.mkdir()

    done = _run(tree, scenario, program=link, cwd=working)
    _the_run_answered(scenario, done)
