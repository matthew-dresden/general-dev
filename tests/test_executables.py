"""`gd_kit.executables`: the one look-up of an executable by name.

A process started by a bare name is found by the operating system when it starts, so the
program that runs is one nobody looked at. `resolve_executable` looks the name up on
`PATH`, once per call, and hands back the absolute path to start. These cases run the
look-up against real directories under `tmp_path`, each holding a real stand-in
executable or nothing, so what is asserted is what `shutil.which` finds there.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from executable_support import Answer, StandInTool, empty_path, only_on_path
from gd_kit.executables import ExecutableNotFoundError, resolve_executable


def _tool_name() -> str:
    """A name no real program has, so the look-up cannot find one by luck."""
    return f"tool-{uuid.uuid4().hex}"


def test_a_tool_on_path_is_returned_by_its_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    stand_in = StandInTool(tmp_path, name, Answer())
    only_on_path(monkeypatch, stand_in.directory)

    assert resolve_executable(name) == str(stand_in.path)


def test_the_first_directory_of_path_that_holds_the_tool_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    first = StandInTool(tmp_path, name, Answer())
    second = StandInTool(tmp_path, name, Answer())
    only_on_path(monkeypatch, first.directory, second.directory)

    assert resolve_executable(name) == str(first.path)


def test_a_relative_path_entry_is_returned_as_an_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process started with a working directory of its own would otherwise look a
    relative path up from there, and run a different program than the one found."""
    name = _tool_name()
    stand_in = StandInTool(tmp_path, name, Answer())
    monkeypatch.chdir(stand_in.directory.parent)
    monkeypatch.setenv("PATH", stand_in.directory.name)

    found = resolve_executable(name)

    assert os.path.isabs(found)
    assert Path(found).samefile(stand_in.path)


def test_a_tool_that_is_not_on_path_raises_the_error_that_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    empty_path(monkeypatch, tmp_path)

    with pytest.raises(ExecutableNotFoundError) as raised:
        resolve_executable(name)

    assert name in str(raised.value)
    assert "not found on PATH" in str(raised.value)


@pytest.mark.parametrize("kind", ["a file that is not executable", "a directory"])
def test_something_that_cannot_be_started_is_not_found(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    folder = tmp_path / "bin"
    folder.mkdir()
    if kind == "a directory":
        (folder / name).mkdir()
    else:
        (folder / name).write_text("not a program\n", encoding="utf-8")
        (folder / name).chmod(0o644)
    only_on_path(monkeypatch, folder)

    with pytest.raises(ExecutableNotFoundError, match=name):
        resolve_executable(name)


def test_the_look_up_reads_path_at_every_call_and_keeps_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tool installed after the process started is found, and so is a `PATH` that
    changed, because nothing from an earlier call is remembered."""
    name = _tool_name()
    folder = empty_path(monkeypatch, tmp_path)
    with pytest.raises(ExecutableNotFoundError, match=name):
        resolve_executable(name)

    installed = folder / name
    installed.write_text("#!/bin/sh\n", encoding="utf-8")
    installed.chmod(0o755)
    assert resolve_executable(name) == str(installed)

    elsewhere = StandInTool(tmp_path, name, Answer())
    only_on_path(monkeypatch, elsewhere.directory)
    assert resolve_executable(name) == str(elsewhere.path)
