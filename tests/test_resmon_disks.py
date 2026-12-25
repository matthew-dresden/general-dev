"""Behavior of `.devcontainer/resmon-disks.py`.

The script points the Resource Monitor extension at the devices behind the
container's mounts. It reads the kernel's mount table and asks `df` for a mount's
source, neither of which exists the same way on the machine running the suite
(macOS has no `/proc/self/mounts` and a `df` without `--output`), so the table is
a file under `tmp_path`, `df` is a stand-in executable on a `PATH` of the test's own,
and the filesystem id is a stub where a test needs two mounts to differ. Every refusal
and every line the script prints is pinned by its exact text, because an operator reads
them to decide what to do next.
"""

from __future__ import annotations

import builtins
import json
import runpy
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from executable_support import (
    Answer,
    StandInTool,
    empty_path,
    only_on_path,
    started_commands,
)
from script_loader import load_script, script_path

_PREFIX = "resmon-disks: "

_ENVIRONMENT = ("RESMON_DISK_MOUNTS", "RESMON_WORKSPACES", "RESMON_SETTINGS")


@pytest.fixture
def script() -> ModuleType:
    return load_script("resmon-disks.py")


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in _ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _exit_message(
    function: object, capsys: pytest.CaptureFixture[str], *args: object
) -> str:
    assert callable(function)
    with pytest.raises(SystemExit) as raised:
        function(*args)
    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err


def _mounts(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str
) -> None:
    table = tmp_path / "mounts"
    table.write_text(text, encoding="utf-8")
    monkeypatch.setattr(script, "MOUNTS", str(table))


def _df(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answers: dict[str, Answer]
) -> StandInTool:
    """A `df` on a `PATH` of its own that gives each mount point the answer planned for
    it, and records the arguments it is called with."""
    stand_in = StandInTool(tmp_path, "df", answers)
    only_on_path(monkeypatch, stand_in.directory)
    return stand_in


def _df_ok(source: str) -> Answer:
    return Answer(stdout=f"Filesystem\n{source}\n")


# ---------------------------------------------------------------------------
# unescape and mount_table
# ---------------------------------------------------------------------------


def test_the_kernels_octal_escapes_are_resolved(script: ModuleType) -> None:
    assert script.unescape("/a\\040b\\011c\\012d\\134e") == "/a b\tc\nd\\e"
    assert script.unescape("/plain") == "/plain"


def test_the_mount_table_lists_source_and_mount_point_in_kernel_order(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _mounts(
        script,
        monkeypatch,
        tmp_path,
        "overlay / overlay rw 0 0\n\ntruncated\n/dev/vda1 /my\\040disk ext4 rw 0 0\n",
    )
    assert script.mount_table() == [("overlay", "/"), ("/dev/vda1", "/my disk")]


def test_an_unreadable_mount_table_is_refused_with_the_os_reason(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    unreadable = tmp_path / "a-directory"
    unreadable.mkdir()
    monkeypatch.setattr(script, "MOUNTS", str(unreadable))
    with pytest.raises(OSError) as reason:
        unreadable.read_text(encoding="utf-8")
    assert _exit_message(script.mount_table, capsys) == (
        f"{_PREFIX}{unreadable} could not be read ({reason.value}), so no mount can be "
        "resolved\n"
    )


# ---------------------------------------------------------------------------
# workspace_mount
# ---------------------------------------------------------------------------


_TABLE = [
    ("overlay", "/"),
    ("/dev/vda1", "/workspaces"),
    ("/dev/vdb1", "/workspaces/repo/deep"),
    ("tmpfs", "/elsewhere"),
]


def test_the_workspace_mount_is_the_shallowest_one_at_or_under_the_root(
    script: ModuleType,
) -> None:
    assert script.workspace_mount(_TABLE, "/workspaces") == "/workspaces"
    assert (
        script.workspace_mount(_TABLE[:1] + _TABLE[2:], "/workspaces")
        == "/workspaces/repo/deep"
    )


def test_a_root_with_no_mount_under_it_is_refused_with_the_remedy(
    script: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _exit_message(script.workspace_mount, capsys, _TABLE, "/absent") == (
        f"{_PREFIX}nothing is mounted at or under /absent, so the filesystem holding "
        "the workspace cannot be resolved. Name the mount points to report in "
        "RESMON_DISK_MOUNTS, or point RESMON_WORKSPACES at where this container mounts "
        "them.\n"
    )


def test_two_equally_shallow_mounts_are_refused_as_ambiguous(
    script: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    table = [("a", "/workspaces/one"), ("b", "/workspaces/two")]
    assert _exit_message(script.workspace_mount, capsys, table, "/workspaces") == (
        f"{_PREFIX}/workspaces/one, /workspaces/two are all mounted directly under "
        "/workspaces, so which one holds the workspace is ambiguous. Name it in "
        "RESMON_DISK_MOUNTS.\n"
    )


# ---------------------------------------------------------------------------
# filesystem_of and check_reportable
# ---------------------------------------------------------------------------


def test_the_filesystem_of_a_path_is_its_device_id(
    script: ModuleType, tmp_path: Path
) -> None:
    assert script.filesystem_of(str(tmp_path)) == tmp_path.stat().st_dev


def test_the_filesystem_of_a_missing_path_is_unknown(
    script: ModuleType, tmp_path: Path
) -> None:
    assert script.filesystem_of(str(tmp_path / "absent")) is None


def test_a_source_shared_by_one_filesystem_is_reportable(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script, "filesystem_of", lambda _point: 7)
    table = [("/dev/vda1", "/a"), ("/dev/vda1", "/b"), ("other", "/c")]
    assert script.check_reportable("/a", "/dev/vda1", table) is None


def test_a_source_that_unrelated_filesystems_share_is_refused(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    devices = {"/a": 1, "/b": 2, "/gone": None}
    monkeypatch.setattr(script, "filesystem_of", devices.get)
    table = [("tmpfs", "/b"), ("tmpfs", "/a"), ("tmpfs", "/gone")]
    assert _exit_message(script.check_reportable, capsys, "/a", "tmpfs", table) == (
        f"{_PREFIX}/a is backed by 'tmpfs', which 2 unrelated filesystems report as "
        "their source (/a, /b, /gone): resmon matches entries by that string, so this "
        "one would show up matching all of them at once.\n"
        "Name mount points whose source identifies one filesystem in "
        "RESMON_DISK_MOUNTS.\n"
    )


# ---------------------------------------------------------------------------
# device_for
# ---------------------------------------------------------------------------


def test_the_device_is_the_second_line_df_prints(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    df = _df(monkeypatch, tmp_path, {"/data": _df_ok("/dev/vdb1")})
    started = started_commands(monkeypatch)

    assert script.device_for("/data") == "/dev/vdb1"

    arguments = ["--output=source", "/data"]
    assert started == [[str(df.path), *arguments]]
    assert df.calls == [arguments]


def test_a_df_that_is_not_on_path_is_refused_naming_the_tool_and_the_mount(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_path(monkeypatch, tmp_path)
    started = started_commands(monkeypatch)

    with pytest.raises((SystemExit, FileNotFoundError)) as raised:
        script.device_for("/data")

    assert isinstance(raised.value, SystemExit), (
        f"a missing df ended with {raised.value!r}"
    )
    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"{_PREFIX}df was not found on PATH, so the device behind /data could not be "
        "read\n"
    )
    assert started == []


def test_a_df_failure_is_refused_with_its_exit_code_and_stderr(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    failed = Answer(stderr="  no such mount \n", exit_code=3)
    _df(monkeypatch, tmp_path, {"/data": failed})
    assert _exit_message(script.device_for, capsys, "/data") == (
        f"{_PREFIX}df could not read /data (exit 3): no such mount\n"
        "Set RESMON_DISK_MOUNTS to mount points that exist in this container.\n"
    )


def test_a_df_failure_with_no_output_says_so(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _df(monkeypatch, tmp_path, {"/data": Answer(exit_code=1)})
    assert "(exit 1): no output\n" in _exit_message(script.device_for, capsys, "/data")


def test_a_df_answer_with_no_device_line_is_refused(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    only_header = Answer(stdout="Filesystem\n\n")
    _df(monkeypatch, tmp_path, {"/data": only_header})
    assert _exit_message(script.device_for, capsys, "/data") == (
        f"{_PREFIX}df reported no device for /data\n"
    )


# ---------------------------------------------------------------------------
# load
# ---------------------------------------------------------------------------


def test_a_blank_settings_file_loads_as_an_empty_object(
    script: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(" \n", encoding="utf-8")
    assert script.load(str(path)) == {}


def test_a_settings_file_loads_as_its_object(
    script: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"a": 1}', encoding="utf-8")
    assert script.load(str(path)) == {"a": 1}


def test_a_settings_file_that_is_not_json_is_refused_with_the_remedy(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{", encoding="utf-8")
    assert _exit_message(script.load, capsys, str(path)) == (
        f"{_PREFIX}{path} is not valid JSON (Expecting property name enclosed in "
        "double quotes: line 1 column 2 (char 1)). It is written by VS Code; fix or "
        "remove it and reattach.\n"
    )


@pytest.mark.parametrize("body", ["[]", "3", '"text"', "null"])
def test_a_settings_file_that_is_not_a_json_object_is_refused_with_the_remedy(
    body: str, script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(body, encoding="utf-8")
    assert _exit_message(script.load, capsys, str(path)) == (
        f"{_PREFIX}{path} must hold a JSON object. It is written by VS Code; fix or "
        "remove it and reattach.\n"
    )


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


@pytest.fixture
def container(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    """A mount table, a `df` that knows two mounts, and a settings path to update."""
    _mounts(
        script,
        monkeypatch,
        tmp_path,
        "overlay / overlay rw 0 0\n"
        "/dev/vda1 /workspaces ext4 rw 0 0\n"
        "/dev/vdb1 /data ext4 rw 0 0\n",
    )
    _df(
        monkeypatch,
        tmp_path,
        {"/workspaces": _df_ok("/dev/vda1"), "/data": _df_ok("/dev/vdb1")},
    )
    monkeypatch.setattr(script, "filesystem_of", lambda _point: 1)
    settings = tmp_path / "machine" / "settings.json"
    monkeypatch.setenv("RESMON_SETTINGS", str(settings))
    return settings


def test_main_leaves_a_settings_file_that_does_not_exist_yet_alone(
    script: ModuleType, container: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script.main()
    assert not container.exists()
    assert capsys.readouterr().out == (
        f"{_PREFIX}{container} does not exist yet, so VS Code has not written its "
        "settings. Leaving it alone; the next attach sets the drives.\n"
    )


def test_main_reports_the_workspace_device_and_keeps_the_other_settings(
    script: ModuleType, container: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    container.parent.mkdir()
    container.write_text('{"editor.fontSize": 14}', encoding="utf-8")
    script.main()
    text = container.read_text(encoding="utf-8")
    assert json.loads(text) == {
        "editor.fontSize": 14,
        "resmon.disk.drives": ["/dev/vda1"],
    }
    assert text.endswith("\n") and '\n    "editor.fontSize": 14' in text
    assert capsys.readouterr().out == (
        f"{_PREFIX}resmon.disk.drives = ['/dev/vda1'] (from /workspaces)\n"
    )


def test_main_names_every_mount_it_was_given_once_per_device(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    container: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    container.parent.mkdir()
    container.write_text("", encoding="utf-8")
    monkeypatch.setenv("RESMON_DISK_MOUNTS", "/workspaces /data /workspaces")
    script.main()
    assert json.loads(container.read_text(encoding="utf-8")) == {
        "resmon.disk.drives": ["/dev/vda1", "/dev/vdb1"]
    }
    assert capsys.readouterr().out == (
        f"{_PREFIX}resmon.disk.drives = ['/dev/vda1', '/dev/vdb1'] "
        "(from /workspaces /data /workspaces)\n"
    )


def test_main_changes_nothing_when_the_devices_are_already_set(
    script: ModuleType, container: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    container.parent.mkdir()
    container.write_text('{"resmon.disk.drives": ["/dev/vda1"]}', encoding="utf-8")
    before = container.read_bytes()
    script.main()
    assert container.read_bytes() == before
    assert (
        capsys.readouterr().out
        == f"{_PREFIX}resmon.disk.drives already ['/dev/vda1']\n"
    )


def test_main_searches_the_workspaces_root_it_is_told_about(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    container: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    container.parent.mkdir()
    container.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("RESMON_WORKSPACES", "/data")
    script.main()
    assert json.loads(container.read_text(encoding="utf-8")) == {
        "resmon.disk.drives": ["/dev/vdb1"]
    }
    assert capsys.readouterr().out.endswith("(from /data)\n")


def test_main_refuses_an_empty_mount_list(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    container: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("RESMON_DISK_MOUNTS", "  ")
    assert _exit_message(script.main, capsys) == (
        f"{_PREFIX}RESMON_DISK_MOUNTS is set but empty, so there is nothing to report\n"
    )


def test_main_refuses_a_mount_whose_source_unrelated_filesystems_share(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    container: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    container.parent.mkdir()
    container.write_text("{}", encoding="utf-8")
    _mounts(
        script,
        monkeypatch,
        tmp_path,
        "tmpfs /workspaces tmpfs rw 0 0\ntmpfs /other tmpfs rw 0 0\n",
    )
    _df(monkeypatch, tmp_path, {"/workspaces": _df_ok("tmpfs")})
    devices = {"/workspaces": 1, "/other": 2}
    monkeypatch.setattr(script, "filesystem_of", devices.get)
    message = _exit_message(script.main, capsys)
    assert message.startswith(
        f"{_PREFIX}/workspaces is backed by 'tmpfs', which 2 unrelated "
    )
    assert json.loads(container.read_text(encoding="utf-8")) == {}


def test_the_kernel_mount_table_is_the_default_source(script: ModuleType) -> None:
    assert script.MOUNTS == "/proc/self/mounts"


def test_a_mount_line_with_exactly_a_source_and_a_mount_point_is_kept(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _mounts(script, monkeypatch, tmp_path, "source /point\n")
    assert script.mount_table() == [("source", "/point")]


def test_main_updates_the_settings_file_under_the_home_directory_by_default(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    container: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("RESMON_SETTINGS")
    settings = (
        tmp_path / "home" / ".vscode-server" / "data" / "Machine" / "settings.json"
    )
    settings.parent.mkdir(parents=True)
    settings.write_text("{}", encoding="utf-8")
    script.main()
    assert json.loads(settings.read_text(encoding="utf-8")) == {
        "resmon.disk.drives": ["/dev/vda1"]
    }
    assert (
        capsys.readouterr().out
        == f"{_PREFIX}resmon.disk.drives = ['/dev/vda1'] (from /workspaces)\n"
    )


@pytest.fixture
def program() -> Path:
    """The path of the script, found while `PATH` still holds the real tools: finding it
    asks git for the root of the checkout."""
    return script_path("resmon-disks.py")


def test_run_as_a_program_it_reports_the_workspace_device(
    program: Path,
    monkeypatch: pytest.MonkeyPatch,
    container: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`runpy` runs a fresh copy of the script, so only what it shares with this module
    is stubbed: the `PATH` `container` already pointed at a stand-in `df`, and the one
    file it opens by a fixed path, the kernel mount table."""
    container.parent.mkdir()
    container.write_text("{}", encoding="utf-8")
    table = tmp_path / "program-mounts"
    table.write_text("/dev/vda1 /workspaces ext4 rw 0 0\n", encoding="utf-8")
    real_open = open

    def open_table(path: Any, *args: Any, **kwargs: Any) -> Any:
        target = table if path == "/proc/self/mounts" else path
        return real_open(target, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", open_table)
    runpy.run_path(str(program), run_name="__main__")
    monkeypatch.undo()
    assert json.loads(container.read_text(encoding="utf-8")) == {
        "resmon.disk.drives": ["/dev/vda1"]
    }
    assert capsys.readouterr().out.endswith("(from /workspaces)\n")
