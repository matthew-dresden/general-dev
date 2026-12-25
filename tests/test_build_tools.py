"""The tools a build needs of this machine, and the ones that only opening the window
needs.

`make help` lists the tools each target needs. A build reads the configuration through
the devcontainer CLI and lays the profile over it in Python, so it needs the CLI, git
and python3 and no `jq`. The one `jq` call of `container.sh` reads the workspace folder
of the window that `reopen` opens, and `up` reaches it too. A profile that pins a
`tool_ref` adds a step to that: the folder is read from the export of the ref, so
`reopen` resolves the ref first, and needs what that takes. These cases run the real
`make` over a disposable checkout (`tests/build_support.py`) with a `jq` ahead of every
other command that records each call and answers with a folder, so what is observed is
which targets call it, and then read the table of requirements for what it says. The
commands a pinned `reopen` needs are named here, `container.sh` is shown to ask for each
of them, each one is shown to be refused when it is missing, and the table is held to
name them.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest
from build_support import Build
from conftest import _function_body
from docker_stub import command_timeout, run
from test_container_lifecycle import WORKSPACE, a_container
from test_makefile_contract import _prerequisites_row
from test_profile_build_pinned import REF, _stand_in_path

_ROOT = Path(__file__).resolve().parents[1]
_MAKEFILE = _ROOT / "Makefile"
_CONTAINER_SH = _ROOT / ".devcontainer" / "remote-docker" / "container.sh"
_LIB_SH = _ROOT / ".devcontainer" / "remote-docker" / "lib.sh"


def _recording_jq(folder: Path, record: Path) -> Path:
    """A folder whose `jq` appends a line to `record` for each call and answers with a
    path."""
    folder.mkdir()
    stand_in = folder / "jq"
    stand_in.write_text(
        f'#!/bin/sh\necho "jq $*" >> "{record}"\nprintf \'%s\\n\' "{WORKSPACE}"\n',
        encoding="utf-8",
    )
    stand_in.chmod(0o755)
    return folder


def _build_in(tmp_path: Path, name: str) -> Build:
    """A build of its own, in a folder of its own under `tmp_path`."""
    (tmp_path / name).mkdir()
    return Build(tmp_path / name)


def _jq_calls(record: Path) -> list[str]:
    return record.read_text(encoding="utf-8").splitlines() if record.exists() else []


def test_build_and_rebuild_succeed_without_calling_jq(tmp_path: Path) -> None:
    record = tmp_path / "jq-calls"
    folder = _recording_jq(tmp_path / "jq-bin", record)
    for target in ("build", "rebuild"):
        build = _build_in(tmp_path, target)
        argv, environment = build.invocation(target, ahead=folder)

        done = run(argv, environment, cwd=build.root)

        assert done.returncode == 0, f"make {target}: {done.stderr[-600:]}"
    assert _jq_calls(record) == [], (
        "a build has no use for jq, so a machine without it can build"
    )


def test_reopen_calls_jq_for_the_workspace_folder_of_the_window(tmp_path: Path) -> None:
    record = tmp_path / "jq-calls"
    folder = _recording_jq(tmp_path / "jq-bin", record)
    build = _build_in(tmp_path, "reopen")
    a_container(build)
    argv, environment = build.invocation(
        "reopen", ahead=folder, env={"SKIP_VSCODE_SERVER_SEED": "1"}
    )

    done = run(argv, environment, cwd=build.root)

    assert done.returncode == 0, done.stderr[-600:]
    assert len(_jq_calls(record)) == 1, "the window is opened on the folder jq read"


def test_the_table_of_requirements_names_jq_for_the_window_and_not_for_a_build() -> (
    None
):
    makefile = _MAKEFILE.read_text(encoding="utf-8")

    build_row = _prerequisites_row(makefile, "build and rebuild")

    assert "jq" not in build_row, f"the build calls no jq: {build_row}"
    for tool in ("devcontainer CLI", "git", "python3"):
        assert tool in build_row, f"a build needs {tool}: {build_row}"
    window_row = _prerequisites_row(makefile, "up and reopen")
    assert window_row.startswith("jq"), f"opening the window needs jq: {window_row}"


def _container_function(name: str) -> str:
    """The body of the shell function `name` of `container.sh`."""
    return _function_body(name, text=_CONTAINER_SH.read_text(encoding="utf-8"))


# What a reopen of a pinned profile needs of this machine before it asks the resolver,
# written here and not read from the code: the resolver is a python3 process that runs
# git. A check that is deleted from the code takes its own case with it when the cases
# are made from the code, so the cases and the documents are held to this list instead.
PINNED_REOPEN_NEEDS = ("git", "python3")


def _commands_a_pinned_reopen_asks_for() -> list[str]:
    """What `reopen` asks this machine for once its profile pins a `tool_ref`, read from
    the code.

    `rdc_reopen` calls `rdc_require_tool_config`, which asks for each command it names
    with `rd_require_cmd` and then resolves the ref. The resolver it runs is bounded by
    the timeout command, which `rdc_timeout_command` finds as `timeout` or as
    `gtimeout`.
    """
    assert "rdc_require_tool_config" in _container_function("rdc_reopen")
    asked = re.findall(
        r"rd_require_cmd (\w+) ", _container_function("rdc_require_tool_config")
    )
    assert set(PINNED_REOPEN_NEEDS) <= set(asked), (
        f"rdc_require_tool_config asks for {asked}, and a pinned reopen needs "
        f"{list(PINNED_REOPEN_NEEDS)}"
    )
    assert "rdc_timeout_command" in _container_function("rdc_resolve_tool_ref")
    return [*asked, "timeout"]


def _pinned_reopen_checks(
    tmp_path: Path, present: Sequence[str]
) -> subprocess.CompletedProcess[str]:
    """`rdc_require_tool_config` of a pinned profile, on a PATH that holds only
    `present`."""
    script = (
        "set -euo pipefail\n"
        f'source "{_LIB_SH}"\n'
        "rdc_require_tool_config() {\n"
        f"{_container_function('rdc_require_tool_config')}\n}}\n"
        f"TOOL_REF={REF}\n"
        "rdc_require_tool_config\n"
    )
    path = _stand_in_path(tmp_path, "sed", "tr", *present)
    return subprocess.run(
        [shutil.which("bash") or "bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": str(path), "HOME": str(tmp_path)},
        check=False,
        timeout=command_timeout(),
    )


def test_a_pinned_reopen_asks_for_every_command_it_needs_before_the_resolver() -> None:
    assert set(PINNED_REOPEN_NEEDS) <= set(_commands_a_pinned_reopen_asks_for())


@pytest.mark.parametrize("missing", PINNED_REOPEN_NEEDS)
def test_reopen_of_a_pinned_profile_is_refused_on_a_machine_without_the_command(
    tmp_path: Path, missing: str
) -> None:
    present = [command for command in PINNED_REOPEN_NEEDS if command != missing]

    done = _pinned_reopen_checks(tmp_path, present)

    assert done.returncode != 0
    assert f"'{missing}' is required but not installed" in done.stderr, done.stderr


def test_the_table_of_requirements_says_what_a_reopen_of_a_pinned_profile_needs() -> (
    None
):
    makefile = _MAKEFILE.read_text(encoding="utf-8")
    window_row = _prerequisites_row(makefile, "up and reopen")
    clone_row = _prerequisites_row(makefile, "a clone of origin")

    for command in PINNED_REOPEN_NEEDS:
        assert re.search(rf"\b{command}\b", window_row), (
            f"a reopen of a pinned profile asks for {command}, which the row does not "
            "say: "
            f"{window_row}"
        )
    for said in ("timeout", "gtimeout", "origin", "reopen", "pinned tool_ref"):
        assert said in clone_row, (
            f"the row of a clone of origin does not say {said!r}: {clone_row}"
        )


def test_the_table_of_requirements_says_a_remote_build_needs_a_timer() -> None:
    """A build and a rebuild on a remote engine clone origin, and the credential for it
    is asked under the timer, so the row a person reads first says so, and not only for
    a profile that pins a tool_ref."""
    makefile = _MAKEFILE.read_text(encoding="utf-8")

    clone_row = _prerequisites_row(makefile, "a clone of origin")

    assert "a build and a rebuild on a remote engine clone origin" in clone_row, (
        clone_row
    )
