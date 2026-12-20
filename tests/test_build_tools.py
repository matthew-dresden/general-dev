"""The tools a build needs of this machine, and the one that only opening the window needs.

`make help` lists the tools each target needs. A build reads the configuration through the
devcontainer CLI and lays the profile over it in Python, so it needs the CLI, git and python3 and no
`jq`. The one `jq` call of `container.sh` reads the workspace folder of the window that `reopen`
opens, and `up` reaches it too. These cases run the real `make` over a disposable checkout
(`tests/build_support.py`) with a `jq` ahead of every other command that records each call and
answers with a folder, so what is observed is which targets call it, and then read the table of
requirements for what it says.
"""

from __future__ import annotations

from pathlib import Path

from build_support import Build
from docker_stub import run
from test_container_lifecycle import WORKSPACE, a_container
from test_makefile_contract import _prerequisites_row

_MAKEFILE = Path(__file__).resolve().parents[1] / "Makefile"


def _recording_jq(folder: Path, record: Path) -> Path:
    """A folder whose `jq` appends a line to `record` for each call and answers with a path."""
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
    assert _jq_calls(record) == [], "a build has no use for jq, so a machine without it can build"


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


def test_the_table_of_requirements_names_jq_for_the_window_and_not_for_a_build() -> None:
    makefile = _MAKEFILE.read_text(encoding="utf-8")

    build_row = _prerequisites_row(makefile, "build and rebuild")

    assert "jq" not in build_row, f"the build calls no jq: {build_row}"
    for tool in ("devcontainer CLI", "git", "python3"):
        assert tool in build_row, f"a build needs {tool}: {build_row}"
    window_row = _prerequisites_row(makefile, "up and reopen")
    assert window_row.startswith("jq"), f"opening the window needs jq: {window_row}"
