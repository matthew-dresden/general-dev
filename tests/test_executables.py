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
from collections.abc import Callable
from pathlib import Path

import pytest
from executable_support import Answer, StandInTool, empty_path, only_on_path
from gd_kit.executables import ExecutableNotFoundError, resolve_executable
from script_loader import load_script
from test_deny_bypass_hook import _import_deny_bypass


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


# ---------------------------------------------------------------------------
# The two copies of the look-up
# ---------------------------------------------------------------------------
#
# The hook `.claude/hooks/deny_bypass.py` runs from a bare `python3` and
# `.devcontainer/resmon-disks.py` runs inside the container as a program of its own, so
# neither can import the kit. Each keeps a few lines that do what `resolve_executable`
# does. The table below is the one set of `PATH` set-ups all three are asked about, and
# each case names the answer it must give, so a copy that drifts from the kit fails
# here.

_Arrange = Callable[[Path, pytest.MonkeyPatch, str], str | None]


def _nothing_on_path(root: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    empty_path(monkeypatch, root)


def _an_empty_path(root: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv("PATH", "")


def _the_tool_in_one_directory(
    root: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> str:
    tool = StandInTool(root, name, Answer())
    only_on_path(monkeypatch, tool.directory)
    return str(tool.path)


def _the_tool_in_two_directories(
    root: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> str:
    first = StandInTool(root, name, Answer())
    second = StandInTool(root, name, Answer())
    only_on_path(monkeypatch, first.directory, second.directory)
    return str(first.path)


def _the_tool_behind_a_directory_that_does_not_exist(
    root: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> str:
    tool = StandInTool(root, name, Answer())
    only_on_path(monkeypatch, root / "absent", tool.directory)
    return str(tool.path)


def _a_relative_entry(root: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> str:
    StandInTool(root, name, Answer(), directory_name="relative-bin")
    monkeypatch.chdir(root)
    monkeypatch.setenv("PATH", "relative-bin")
    return os.path.join(os.getcwd(), "relative-bin", name)


def _a_file_that_is_not_executable(
    root: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    folder = root / "plain-bin"
    folder.mkdir()
    (folder / name).write_text("not a program\n", encoding="utf-8")
    (folder / name).chmod(0o644)
    only_on_path(monkeypatch, folder)


def _a_directory_of_that_name(
    root: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    folder = root / "directory-bin"
    (folder / name).mkdir(parents=True)
    only_on_path(monkeypatch, folder)


def _the_tool_after_a_file_that_is_not_executable(
    root: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> str:
    plain = root / "plain-bin"
    plain.mkdir()
    (plain / name).write_text("not a program\n", encoding="utf-8")
    (plain / name).chmod(0o644)
    tool = StandInTool(root, name, Answer())
    only_on_path(monkeypatch, plain, tool.directory)
    return str(tool.path)


_ARRANGEMENTS: dict[str, _Arrange] = {
    "nothing-on-path": _nothing_on_path,
    "empty-path": _an_empty_path,
    "the-tool-in-one-directory": _the_tool_in_one_directory,
    "the-tool-in-two-directories": _the_tool_in_two_directories,
    "the-tool-behind-a-missing-directory": (
        _the_tool_behind_a_directory_that_does_not_exist
    ),
    "a-relative-entry": _a_relative_entry,
    "a-file-that-is-not-executable": _a_file_that_is_not_executable,
    "a-directory-of-that-name": _a_directory_of_that_name,
    "the-tool-after-a-file-that-is-not-executable": (
        _the_tool_after_a_file_that_is_not_executable
    ),
}


def _the_kits_answer(name: str) -> str | None:
    try:
        return resolve_executable(name)
    except ExecutableNotFoundError:
        return None


@pytest.mark.parametrize("arrange", _ARRANGEMENTS.values(), ids=list(_ARRANGEMENTS))
def test_the_standalone_copies_of_the_look_up_answer_what_the_kit_answers(
    arrange: _Arrange, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both are loaded first: finding either asks git for the root of the checkout.
    hook = _import_deny_bypass()
    script = load_script("resmon-disks.py")
    name = _tool_name()
    expected = arrange(tmp_path, monkeypatch, name)

    hook_answer: str | None = hook._absolute_path_on_path(name)
    script_answer: str | None = script.absolute_path_on_path(name)
    assert _the_kits_answer(name) == expected
    assert hook_answer == expected
    assert script_answer == expected
