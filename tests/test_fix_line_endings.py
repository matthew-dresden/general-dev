"""Behavior of `.devcontainer/fix-line-endings.py`.

The script rewrites CRLF line endings to LF in every text file under the current
directory. Every run happens in a directory under `tmp_path`, so it can only ever
rewrite the files a test created. The script keeps its counters in module globals,
and `tests/script_loader.py` gives each test a fresh module, so every test starts
from zero.
"""

from __future__ import annotations

import runpy
from pathlib import Path
from types import ModuleType

import pytest
from script_loader import load_script, script_path


@pytest.fixture
def script() -> ModuleType:
    return load_script("fix-line-endings.py")


def _counts(script: ModuleType) -> tuple[int, int, int]:
    return script.converted_count, script.skipped_count, script.error_count


# ---------------------------------------------------------------------------
# convert_file
# ---------------------------------------------------------------------------


def test_crlf_endings_are_rewritten_to_lf(script: ModuleType, tmp_path: Path) -> None:
    path = tmp_path / "crlf.txt"
    path.write_bytes(b"one\r\ntwo\r\n")
    assert script.convert_file(path) is True
    assert path.read_bytes() == b"one\ntwo\n"
    assert _counts(script) == (1, 0, 0)


def test_a_lone_carriage_return_is_not_a_line_ending(
    script: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "mixed.txt"
    path.write_bytes(b"a\rb\r\nc\n")
    assert script.convert_file(path) is True
    assert path.read_bytes() == b"a\rb\nc\n"


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"", "empty"),
        (b"one\ntwo\n", "already LF"),
        (b"bin\x00ary\r\n", "binary"),
    ],
)
def test_a_file_with_nothing_to_convert_is_left_byte_for_byte_and_counted_skipped(
    script: ModuleType, tmp_path: Path, content: bytes, reason: str
) -> None:
    path = tmp_path / "file"
    path.write_bytes(content)
    assert script.convert_file(path) is False, reason
    assert path.read_bytes() == content
    assert _counts(script) == (0, 1, 0)


def test_a_file_that_cannot_be_read_is_reported_and_counted_as_an_error(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "absent"
    assert script.convert_file(missing) is False
    assert _counts(script) == (0, 0, 1)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"Error processing {missing}: [Errno 2] No such file or directory: "
        f"'{missing}'\n"
    )


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def test_main_converts_every_file_below_the_current_directory_but_not_git(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "sub").mkdir()
    (tmp_path / ".git").mkdir()
    (tmp_path / "a.txt").write_bytes(b"a\r\n")
    (tmp_path / "sub" / "b.txt").write_bytes(b"b\r\n")
    (tmp_path / "sub" / "lf.txt").write_bytes(b"c\n")
    (tmp_path / ".git" / "config").write_bytes(b"[core]\r\n")
    monkeypatch.chdir(tmp_path)
    script.main()
    assert (tmp_path / "a.txt").read_bytes() == b"a\n"
    assert (tmp_path / "sub" / "b.txt").read_bytes() == b"b\n"
    assert (tmp_path / ".git" / "config").read_bytes() == b"[core]\r\n"
    assert capsys.readouterr().out == (
        f"Converting line endings in: {Path.cwd()}\n"
        "Processing 3 files...\n"
        "Line ending conversion complete:\n"
        "  Converted: 2 files\n"
        "  Skipped: 1 files\n"
    )


def test_main_says_so_when_there_is_nothing_to_process(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    script.main()
    assert capsys.readouterr().out == (
        f"Converting line endings in: {Path.cwd()}\nNo files found to process\n"
    )


def test_main_exits_one_and_reports_the_errors_when_a_file_cannot_be_read(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "ok.txt").write_bytes(b"ok\r\n")
    (tmp_path / "dangling").symlink_to(tmp_path / "nowhere")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as raised:
        script.main()
    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == (
        f"Converting line endings in: {Path.cwd()}\n"
        "Processing 2 files...\n"
        "Line ending conversion complete:\n"
        "  Converted: 1 files\n"
        "  Skipped: 0 files\n"
        "  Errors: 1 files\n"
    )
    assert captured.err.startswith(f"Error processing {Path.cwd() / 'dangling'}: ")
    assert (tmp_path / "ok.txt").read_bytes() == b"ok\n"


def test_main_reports_an_unexpected_failure_and_counts_it_as_an_error(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "one.txt").write_bytes(b"x\r\n")

    def explode(_path: Path) -> bool:
        raise RuntimeError("boom")

    monkeypatch.setattr(script, "convert_file", explode)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as raised:
        script.main()
    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert (
        captured.err == f"Unexpected error processing {Path.cwd() / 'one.txt'}: boom\n"
    )
    assert captured.out.endswith("  Skipped: 0 files\n  Errors: 1 files\n")


@pytest.mark.parametrize(("cpu_count", "workers"), [(6, 6), (None, 1)])
def test_main_runs_one_worker_per_cpu_and_one_when_the_count_is_unknown(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    cpu_count: int | None,
    workers: int,
) -> None:
    requested: list[int] = []
    real_executor = script.ThreadPoolExecutor

    def recording_executor(max_workers: int) -> object:
        requested.append(max_workers)
        return real_executor(max_workers=max_workers)

    monkeypatch.setattr(script, "ThreadPoolExecutor", recording_executor)
    monkeypatch.setattr(script.os, "cpu_count", lambda: cpu_count)
    (tmp_path / "one.txt").write_bytes(b"x\n")
    monkeypatch.chdir(tmp_path)
    script.main()
    assert requested == [workers]


def test_main_refuses_a_working_directory_that_no_longer_exists(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gone = tmp_path / "gone"
    monkeypatch.setattr(script.os, "getcwd", lambda: str(gone))
    with pytest.raises(SystemExit) as raised:
        script.main()
    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"Error: Workspace path {gone} does not exist\n"


def test_run_as_a_program_it_converts_the_current_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "a.txt").write_bytes(b"a\r\n")
    monkeypatch.chdir(tmp_path)
    runpy.run_path(str(script_path("fix-line-endings.py")), run_name="__main__")
    assert (tmp_path / "a.txt").read_bytes() == b"a\n"
    assert "  Converted: 1 files\n" in capsys.readouterr().out
