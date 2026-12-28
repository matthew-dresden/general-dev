"""`python3 -m gd_kit.secrets_scan`: the staged and range scans as a command.

A repository that uses the kit should not write glue to call the scanner. `staged` scans
what is staged for the next commit and `range <a>..<b>` scans the commits in a range,
each with every generic detector the kit ships, printing the kit's own report. An exit
of 0 is clean, 1 is a finding, and 2 is a scan that could not run, such as a range that
does not resolve or a directory that is not a repository. Every case runs against a
real, disposable repository.
"""

from __future__ import annotations

import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import (
    commit_text,
    credential_line,
    generated_root,
    import_secrets_scan,
    init_repo,
    rev_parse,
    stage_text,
)

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "SECRETS_SCAN_CLI_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0


def _repository(tmp_path: Path) -> Path:
    root = generated_root(tmp_path)
    init_repo(root)
    return root


# ---------------------------------------------------------------------------
# staged
# ---------------------------------------------------------------------------


def test_staged_reports_a_secret_in_the_index_and_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    stage_text(root, "src/config.py", credential_line())

    code = secrets_scan.main(["staged", "--root", str(root)])

    out = capsys.readouterr().out
    assert code == 1
    assert out.startswith("[LINT] secrets in staged content\n")
    assert "src/config.py:1" in out


def test_staged_of_clean_content_exits_zero_and_says_how_many_paths_it_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    stage_text(root, "src/config.py", "value = 1\n")

    code = secrets_scan.main(["staged", "--root", str(root)])

    assert code == 0
    assert "staged paths scanned: 1" in capsys.readouterr().out


def test_staged_with_nothing_staged_exits_zero_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)

    code = secrets_scan.main(["staged", "--root", str(root)])

    assert code == 0
    assert "staged paths scanned: 0" in capsys.readouterr().out


def test_staged_reads_the_index_so_an_edit_after_staging_does_not_hide_a_secret(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    path = stage_text(root, "src/config.py", credential_line())
    path.write_text("value = 1\n", encoding="utf-8")

    code = secrets_scan.main(["staged", "--root", str(root)])

    assert code == 1
    capsys.readouterr()


def test_the_root_defaults_to_the_repository_the_working_directory_is_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    stage_text(root, "src/config.py", credential_line())
    (root / "src" / "nested").mkdir()
    monkeypatch.chdir(root / "src" / "nested")

    code = secrets_scan.main(["staged"])

    assert code == 1
    assert "src/config.py:1" in capsys.readouterr().out


def test_a_directory_that_is_not_a_repository_is_an_error_with_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()
    not_a_repository = generated_root(tmp_path)

    code = secrets_scan.main(["staged", "--root", str(not_a_repository)])

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith("ERROR:")


# ---------------------------------------------------------------------------
# range
# ---------------------------------------------------------------------------


def test_range_reports_a_secret_added_then_removed_against_the_commit_that_added_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    commit_text(root, "README.md", "base\n", "base commit")
    base = rev_parse(root, "HEAD")
    commit_text(root, "src/config.py", credential_line(), "add a credential")
    adding = rev_parse(root, "HEAD")
    commit_text(root, "src/config.py", "value = 1\n", "remove it")

    code = secrets_scan.main(["range", f"{base}..HEAD", "--root", str(root)])

    out = capsys.readouterr().out
    assert code == 1
    assert out.startswith(f"[LINT] secrets in pushed range {base}..HEAD\n")
    assert adding in out


def test_range_of_clean_commits_exits_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    commit_text(root, "README.md", "base\n", "base commit")
    base = rev_parse(root, "HEAD")
    commit_text(root, "src/config.py", "value = 1\n", "add code")

    code = secrets_scan.main(["range", f"{base}..HEAD", "--root", str(root)])

    assert code == 0
    assert "commits scanned: 1" in capsys.readouterr().out


@pytest.mark.parametrize("revision_range", ["HEAD", "a...b", "..HEAD", "HEAD.."])
def test_range_refuses_what_is_not_a_two_dot_range_with_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], revision_range: str
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    commit_text(root, "README.md", "base\n", "base commit")

    code = secrets_scan.main(["range", revision_range, "--root", str(root)])

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "malformed range argument" in captured.err


def test_range_with_an_endpoint_that_does_not_resolve_is_an_error_with_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    commit_text(root, "README.md", "base\n", "base commit")

    code = secrets_scan.main(["range", "nothing-here..HEAD", "--root", str(root)])

    assert code == 2
    assert "cannot resolve range" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# the command line
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv", [[], ["unknown"], ["range"], ["staged", "extra"], ["range", "a..b", "c..d"]]
)
def test_a_wrong_command_line_exits_two_with_argparses_message(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()

    with pytest.raises(SystemExit) as raised:
        secrets_scan.main(argv)

    assert raised.value.code == 2
    assert capsys.readouterr().err


def test_main_reads_the_process_arguments_when_given_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["gd_kit.secrets_scan", "staged", "--root", str(root)]
    )

    assert secrets_scan.main() == 0
    assert "staged paths scanned: 0" in capsys.readouterr().out


def test_running_the_module_as_a_program_runs_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _repository(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["gd_kit.secrets_scan", "staged", "--root", str(root)]
    )

    # runpy warns when the module is already imported; running it as a program is a
    # fresh run.
    monkeypatch.delitem(sys.modules, "gd_kit.secrets_scan")
    with pytest.raises(SystemExit) as raised:
        runpy.run_module("gd_kit.secrets_scan", run_name="__main__")

    assert raised.value.code == 0
    assert "staged paths scanned: 0" in capsys.readouterr().out


def test_the_documented_command_works_in_a_fresh_interpreter(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    stage_text(root, "src/config.py", credential_line())
    source = find_root(Path(__file__).resolve().parent) / "packages" / "gd-kit" / "src"

    done = subprocess.run(
        [sys.executable, "-m", "gd_kit.secrets_scan", "staged", "--root", str(root)],
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(source)},
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )

    assert done.returncode == 1
    assert "src/config.py:1" in done.stdout
