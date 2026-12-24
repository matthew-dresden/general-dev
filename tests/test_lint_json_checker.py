"""Tests for the JSON gate: `.devcontainer/lint-json.py`.

The checker is run as a subprocess over temp files, as `make lint-json` runs it, and
never imported, so a broken checker fails inside a test body and not at collection.
`make lint-json` hands it every tracked `*.json` file; an empty list means the caller
lost its files, and the checker refuses it instead of reporting that nothing failed.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root

_CHECKER = Path(".devcontainer") / "lint-json.py"
# A bounded safety net for the subprocess: the checker reads files and prints.
_TIMEOUT_SECONDS = read_positive_seconds("LINT_JSON_TEST_TIMEOUT_SECONDS", 30.0)


def _run(*files: Path) -> subprocess.CompletedProcess[str]:
    checker = find_root(Path(__file__).resolve().parent) / _CHECKER
    return subprocess.run(
        [sys.executable, str(checker), *(str(path) for path in files)],
        capture_output=True,
        text=True,
        check=False,
        timeout=_TIMEOUT_SECONDS,
    )


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_no_files_given_fails_instead_of_passing_on_nothing() -> None:
    result = _run()
    assert result.returncode == 1
    assert "ERROR: no files given" in result.stderr
    assert result.stdout == ""


def test_valid_json_passes_with_a_summary_on_stdout(tmp_path: Path) -> None:
    result = _run(_write(tmp_path, "ok.json", '{"a": 1}\n'))
    assert result.returncode == 0
    assert result.stdout == "  1 file(s) parse\n"


def test_invalid_json_fails_naming_the_file_and_the_position(tmp_path: Path) -> None:
    broken = _write(tmp_path, "broken.json", '{"a": }\n')
    result = _run(broken)
    assert result.returncode == 1
    assert f"{broken}: line 1, column 7:" in result.stderr
    assert "  1 of 1 file(s) failed to parse" in result.stderr


def test_a_whole_line_comment_is_allowed_as_devcontainer_json_allows_it(
    tmp_path: Path,
) -> None:
    commented = _write(tmp_path, "devcontainer.json", '// a note\n{"a": 1}\n')
    assert _run(commented).returncode == 0


def test_a_missing_file_fails_naming_it(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    result = _run(missing)
    assert result.returncode == 1
    assert f"{missing}: could not read:" in result.stderr
