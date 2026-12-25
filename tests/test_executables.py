"""`gd_kit.executables`: the one look-up of an executable by name.

A process started by a bare name is found by the operating system when it starts, so the
program that runs is one nobody looked at. `resolve_executable` looks the name up on
`PATH`, once per call, among the absolute entries, and hands back the path it found to
start. These cases run the look-up against real directories under `tmp_path`, each
holding a real stand-in executable or nothing, so what is asserted is what the look-up
finds there.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest
from executable_support import (
    RELATIVE_ENTRIES,
    Answer,
    StandInTool,
    carried_by_working_directory,
    child_timeout_seconds,
    empty_path,
    only_on_path,
)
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


@pytest.mark.parametrize("entry", RELATIVE_ENTRIES.values(), ids=list(RELATIVE_ENTRIES))
def test_a_relative_path_entry_is_not_searched(
    entry: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The empty entry, `.` and a relative directory all mean a directory of the working
    directory, where a checkout a process works in could carry a program of its own."""
    name = _tool_name()
    _carried, working = carried_by_working_directory(tmp_path, name, Answer(), entry)
    monkeypatch.chdir(working)
    monkeypatch.setenv("PATH", f"{entry}:{entry}")

    with pytest.raises(ExecutableNotFoundError, match=name):
        resolve_executable(name)


@pytest.mark.parametrize("entry", RELATIVE_ENTRIES.values(), ids=list(RELATIVE_ENTRIES))
def test_the_tool_on_an_absolute_entry_is_found_after_a_relative_entry(
    entry: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    _carried, working = carried_by_working_directory(tmp_path, name, Answer(), entry)
    absolute = StandInTool(tmp_path, name, Answer())
    monkeypatch.chdir(working)
    monkeypatch.setenv("PATH", f"{entry}:{absolute.directory}")

    assert resolve_executable(name) == str(absolute.path)


def _entry_through_a_symlink_and_up(root: Path, name: str) -> tuple[StandInTool, str]:
    """A tool in `root/deep/sub`, and the `PATH` entry `root/ln/../sub` that reaches it.

    `ln` is a link to `root/deep/via`, so the kernel reads the `..` after the link as
    `root/deep`, while a path cleaned up as text would drop `ln` and name `root/sub`.
    """
    deep = root / "deep"
    (deep / "via").mkdir(parents=True)
    tool = StandInTool(deep, name, Answer(), directory_name="sub")
    link = root / "ln"
    link.symlink_to(deep / "via")
    return tool, f"{link}/../sub"


def test_an_entry_that_goes_up_after_a_symlink_is_returned_unchanged_and_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cleaning the entry up as text would name a program the kernel does not."""
    name = _tool_name()
    tool, entry = _entry_through_a_symlink_and_up(tmp_path, name)
    monkeypatch.setenv("PATH", entry)

    found = resolve_executable(name)

    assert found == f"{entry}/{name}"
    done = subprocess.run(
        [found],
        capture_output=True,
        text=True,
        check=False,
        timeout=child_timeout_seconds(),
    )
    assert done.returncode == 0
    assert tool.calls == [[]]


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
# here. A tool that is not found is `None` for the copies, where the kit raises.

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


def _an_unset_path(root: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.delenv("PATH")


def _only_relative_entries(entry: str) -> _Arrange:
    def arrange(root: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
        _carried, working = carried_by_working_directory(root, name, Answer(), entry)
        monkeypatch.chdir(working)
        monkeypatch.setenv("PATH", f"{entry}:{entry}")

    return arrange


def _the_tool_after_a_relative_entry(entry: str) -> _Arrange:
    def arrange(root: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> str:
        _carried, working = carried_by_working_directory(root, name, Answer(), entry)
        absolute = StandInTool(root, name, Answer())
        monkeypatch.chdir(working)
        monkeypatch.setenv("PATH", f"{entry}:{absolute.directory}")
        return str(absolute.path)

    return arrange


def _a_broken_symlink(root: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    folder = root / "broken-bin"
    folder.mkdir()
    (folder / name).symlink_to(root / "nowhere")
    only_on_path(monkeypatch, folder)


def _a_symlink_to_the_tool(
    root: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> str:
    tool = StandInTool(root, name, Answer())
    folder = root / "link-bin"
    folder.mkdir()
    (folder / name).symlink_to(tool.path)
    only_on_path(monkeypatch, folder)
    return str(folder / name)


def _a_symlink_followed_by_dot_dot(
    root: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> str:
    _tool, entry = _entry_through_a_symlink_and_up(root, name)
    monkeypatch.setenv("PATH", entry)
    return f"{entry}/{name}"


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
    "an-unset-path": _an_unset_path,
    "the-tool-in-one-directory": _the_tool_in_one_directory,
    "the-tool-in-two-directories": _the_tool_in_two_directories,
    "the-tool-behind-a-missing-directory": (
        _the_tool_behind_a_directory_that_does_not_exist
    ),
    "a-file-that-is-not-executable": _a_file_that_is_not_executable,
    "a-directory-of-that-name": _a_directory_of_that_name,
    "the-tool-after-a-file-that-is-not-executable": (
        _the_tool_after_a_file_that_is_not_executable
    ),
    "a-broken-symlink": _a_broken_symlink,
    "a-symlink-to-the-tool": _a_symlink_to_the_tool,
    "a-symlink-followed-by-dot-dot": _a_symlink_followed_by_dot_dot,
    **{
        f"only-{kind}-entries": _only_relative_entries(entry)
        for kind, entry in RELATIVE_ENTRIES.items()
    },
    **{
        f"the-tool-after-the-{kind}-entry": _the_tool_after_a_relative_entry(entry)
        for kind, entry in RELATIVE_ENTRIES.items()
    },
}


def _the_kits_answer(name: str) -> str | None:
    try:
        return resolve_executable(name)
    except ExecutableNotFoundError:
        return None


def _the_three_look_ups() -> dict[str, Callable[[str], str | None]]:
    """The kit and the two copies, each asked a name and answering a path or None."""
    # Loaded first: finding either copy asks git for the root of the checkout.
    hook = _import_deny_bypass()
    script = load_script("resmon-disks.py")
    return {
        "gd_kit": _the_kits_answer,
        "deny_bypass": hook._absolute_path_on_path,
        "resmon-disks": script.absolute_path_on_path,
    }


@pytest.mark.parametrize("arrange", _ARRANGEMENTS.values(), ids=list(_ARRANGEMENTS))
def test_the_standalone_copies_of_the_look_up_answer_what_the_kit_answers(
    arrange: _Arrange, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    look_ups = _the_three_look_ups()
    name = _tool_name()
    expected = arrange(tmp_path, monkeypatch, name)

    assert {label: look_up(name) for label, look_up in look_ups.items()} == {
        label: expected for label in look_ups
    }


def test_an_unset_path_is_searched_where_the_system_looks_for_a_bare_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no `PATH` at all the operating system searches `os.defpath` for a name it is
    given, and all three look-ups search there too."""
    look_ups = _the_three_look_ups()
    monkeypatch.delenv("PATH")
    expected = shutil.which("sh", path=os.defpath)
    assert expected is not None

    started = subprocess.run(
        ["sh", "-c", "exit 0"],
        env={},
        check=False,
        timeout=child_timeout_seconds(),
    )

    assert started.returncode == 0
    assert {label: look_up("sh") for label, look_up in look_ups.items()} == {
        label: expected for label in look_ups
    }
