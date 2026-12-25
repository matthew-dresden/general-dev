"""A process is started in one place, `gd_kit.launch`, and the modules that still start
their own are named in one list.

A module that imports `subprocess` has a way to start a process of its own, with a bare
name looked up by the operating system and no look at its arguments. The launcher is the
one module that is meant to import it. The modules below it, each of which starts a
process the launcher does not yet start, are listed once, with why. A change that moves
one of them to the launcher takes its entry out of the list, and the test fails on an
entry whose module has already moved, so the list cannot go on naming modules that no
longer start anything.

The scan reads the tracked Python outside `tests/` as syntax, so it needs no import. A
second set of cases feeds the detector the forms an import takes, so the scan cannot
pass by finding nothing.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import tracked_files

_TIMEOUT_ENV_VAR = "ONE_LAUNCHER_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

_LAUNCHER = "packages/gd-kit/src/gd_kit/launch.py"

_SCRIPTS = ".claude/plugins/devcontainer/scripts/devcontainer_config"

# The modules that still import `subprocess`, and why. Taking a module out of this list
# is part of the change that moves its starts to `gd_kit.launch`.
_START_THEIR_OWN: dict[str, str] = {
    f"{_SCRIPTS}/certs.py": "the certificate commands start their own processes",
    f"{_SCRIPTS}/instance_ops.py": "the instance commands start their own processes",
    f"{_SCRIPTS}/state_store.py": "the state store commands start their own processes",
    f"{_SCRIPTS}/state_store_gcp.py": (
        "the state store commands start their own processes"
    ),
    f"{_SCRIPTS}/transport.py": "the transport commands start their own processes",
    f"{_SCRIPTS}/transport_gcp.py": "the transport commands start their own processes",
    f"{_SCRIPTS}/transport_ssh.py": "the transport commands hold their own processes",
    f"{_SCRIPTS}/forwards.py": "the forward commands start their own processes",
    f"{_SCRIPTS}/workspace_guard.py": (
        "it uses the standard library alone, and a test pins that"
    ),
    ".claude/hooks/deny_bypass.py": (
        "it runs from a bare `python3` and cannot import the kit"
    ),
    ".devcontainer/resmon-disks.py": (
        "it is a program of its own inside the container and cannot import the kit"
    ),
    "provider/azure/modules/compute/gd-relay-listener.py": (
        "it is shipped to a VM that has the standard library alone"
    ),
}


def _imports_subprocess(source: str) -> bool:
    """Whether `source` imports `subprocess`, in any form and at any depth."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import) and any(
            alias.name.split(".")[0] == "subprocess" for alias in node.names
        ):
            return True
        if (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module is not None
            and node.module.split(".")[0] == "subprocess"
        ):
            return True
    return False


def _importers() -> set[str]:
    """The tracked Python outside `tests/` that imports `subprocess`."""
    root = find_root(Path(__file__).resolve().parent)
    timeout = read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    names = tracked_files(root, "*.py", timeout=timeout)
    assert names, f"git lists no tracked Python in {root}"
    return {
        name
        for name in names
        if not name.startswith("tests/")
        and _imports_subprocess((root / name).read_text(encoding="utf-8"))
    }


def test_only_the_launcher_and_the_listed_modules_import_subprocess() -> None:
    importers = _importers()

    unlisted = sorted(importers - {_LAUNCHER, *_START_THEIR_OWN})
    assert unlisted == [], (
        "start the process with `gd_kit.launch.launch` (or `launch_bytes`) and import "
        f"`CompletedProcess` and `TimeoutExpired` from it: {unlisted}"
    )


def test_the_launcher_imports_subprocess() -> None:
    assert _LAUNCHER in _importers()


def test_every_listed_module_still_imports_subprocess() -> None:
    moved = sorted(set(_START_THEIR_OWN) - _importers())

    assert moved == [], (
        "these modules no longer import `subprocess`; remove them from the list: "
        f"{moved}"
    )


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess",
        "import subprocess as sp",
        "import os, subprocess",
        "from subprocess import run",
        "from subprocess import CompletedProcess as Done",
        "def f():\n    import subprocess\n",
        "if TYPE_CHECKING:\n    import subprocess\n",
        "try:\n    from subprocess import Popen\nexcept ImportError:\n    pass\n",
    ],
    ids=[
        "plain",
        "alias",
        "among-others",
        "from",
        "from-alias",
        "in-function",
        "type-checking",
        "in-try",
    ],
)
def test_the_scan_finds_every_form_of_the_import(source: str) -> None:
    assert _imports_subprocess(source)


@pytest.mark.parametrize(
    "source",
    [
        "import os",
        "from gd_kit.launch import CompletedProcess",
        "import subprocess_support",
        "from subprocess_support import run",
        "# import subprocess\nx = 'import subprocess'\n",
        "from . import subprocess",
    ],
    ids=[
        "other-module",
        "the-launcher",
        "a-longer-name",
        "from-a-longer-name",
        "comment-and-string",
        "relative",
    ],
)
def test_the_scan_leaves_what_is_not_the_import_alone(source: str) -> None:
    assert not _imports_subprocess(source)
