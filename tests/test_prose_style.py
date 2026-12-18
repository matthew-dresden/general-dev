"""Tests for the prose gate: `.devcontainer/lint-prose.py` and its wiring.

Two layers. The unit layer runs the checker as a subprocess over temp
files, asserting on real exit codes and real output -- never by importing
it. The checker is executed, never imported, anywhere in this file: its
path is resolved from the repository root and handed to `sys.executable`,
which is why this module needs no deferred-import helper -- a missing or
broken checker surfaces as a failure inside a test body, not as a
collection error, the property the deferred-import convention (see
`tests/test_repo.py`'s module docstring) exists to keep.

The gate has one rule: the em dash (U+2014) and the en dash (U+2013) appear
nowhere. It reads every line of every file it is given, fenced code and
tables included, whatever the file's type, because the rule it enforces
(no em dash in docs, code, comments or tests) has no exception for any of
them. It has no paragraph rule: the markdown linter's default line length
requires paragraphs and list items to wrap over several lines, and a rule
forbidding consecutive prose lines would contradict it.

The repo layer asks git for every tracked file, the set `make lint-prose` is
handed, and runs the checker over it, asserting zero findings. A separate
test reads the same files with no checker in between, so the rule is held
by two independent readers. The Makefile wiring itself (composition,
`.PHONY`, the `PROSE_FILES` derivation, the checker path) is pinned in
`tests/test_makefile_contract.py`, the established home for
lint-composition pins (`test_validate_requires_lint_and_test`,
`test_lint_secrets_recipe_forwards_range_variable_to_the_cli`), and the
files each lint target receives are compared with git's list in
`tests/test_lint_rules_intact.py`.

Every dash literal the unit fixtures need is built with `chr`, so this
file never contains the character it forbids.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import hermetic_git_env

CHECKER_RELATIVE = Path(".devcontainer") / "lint-prose.py"

EM_DASH = chr(0x2014)
EN_DASH = chr(0x2013)

# A bounded safety net for the subprocesses this file runs, not a readiness
# wait: the checker reads files and prints, it never blocks on anything.
# Configurable per CLAUDE.md's no-hardcoded-timeouts rule, following the
# pattern `tests/test_help_snapshot.py` already uses.
_CHECKER_TIMEOUT_ENV_VAR = "PROSE_CHECK_TEST_TIMEOUT_SECONDS"
_CHECKER_DEFAULT_TIMEOUT_SECONDS = 30.0
CHECKER_TIMEOUT_SECONDS = read_positive_seconds(
    _CHECKER_TIMEOUT_ENV_VAR, _CHECKER_DEFAULT_TIMEOUT_SECONDS
)


def _checker_path() -> Path:
    """The prose checker, resolved from this repository's root."""
    return find_root(Path(__file__).resolve().parent) / CHECKER_RELATIVE


def _run_checker(*files: Path) -> subprocess.CompletedProcess[str]:
    """Run the checker over `files` exactly as `make lint-prose` would."""
    return subprocess.run(
        [sys.executable, str(_checker_path()), *(str(path) for path in files)],
        capture_output=True,
        text=True,
        check=False,
        timeout=CHECKER_TIMEOUT_SECONDS,
    )


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Dashes
# ---------------------------------------------------------------------------


def test_em_dash_fails_naming_file_line_and_offending_line(tmp_path: Path) -> None:
    path = _write(tmp_path, "em.md", f"a clause{EM_DASH}split here\n")
    result = _run_checker(path)
    assert result.returncode == 1
    assert f"{path}: line 1:" in result.stderr
    assert "em dash (U+2014)" in result.stderr
    assert f"a clause{EM_DASH}split here" in result.stderr


def test_en_dash_fails_naming_file_line_and_offending_line(tmp_path: Path) -> None:
    path = _write(tmp_path, "en.md", f"years 1995{EN_DASH}1999\n")
    result = _run_checker(path)
    assert result.returncode == 1
    assert f"{path}: line 1:" in result.stderr
    assert "en dash (U+2013)" in result.stderr
    assert f"years 1995{EN_DASH}1999" in result.stderr


def test_dash_inside_a_fenced_block_fails(tmp_path: Path) -> None:
    """The rule has no exception for code: a fenced dash is a dash."""
    path = _write(
        tmp_path,
        "fenced.md",
        f"Before the fence:\n\n```sh\necho one{EM_DASH}two\n```\n",
    )
    result = _run_checker(path)
    assert result.returncode == 1
    assert f"{path}: line 4:" in result.stderr
    assert "em dash (U+2014)" in result.stderr


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("module.py", f"# a clause{EM_DASH}split here\nvalue = 1\n"),
        ("script.sh", f"#!/usr/bin/env bash\n# a clause{EM_DASH}split here\n"),
        ("workflow.yml", f"name: a{EM_DASH}b\n"),
        ("config.json", f'{{"key": "a{EM_DASH}b"}}\n'),
        ("Makefile", f"# a clause{EM_DASH}split here\n"),
    ],
)
def test_dash_in_a_file_that_is_not_markdown_fails(tmp_path: Path, name: str, text: str) -> None:
    path = _write(tmp_path, name, text)
    result = _run_checker(path)
    assert result.returncode == 1
    assert "em dash (U+2014)" in result.stderr
    assert str(path) in result.stderr


def test_dash_inside_a_table_line_fails(tmp_path: Path) -> None:
    """A table line is prose like any other: a dash in a cell is a dash."""
    path = _write(
        tmp_path,
        "table.md",
        f"| Column A | Column B |\n| --- | --- |\n| one{EM_DASH}two | three |\n",
    )
    result = _run_checker(path)
    assert result.returncode == 1
    assert f"{path}: line 3:" in result.stderr
    assert "em dash (U+2014)" in result.stderr


# ---------------------------------------------------------------------------
# Paragraphs: wrapped prose is legal
# ---------------------------------------------------------------------------


def test_single_prose_line_passes_as_a_lead_in(tmp_path: Path) -> None:
    path = _write(tmp_path, "leadin.md", "A single lead-in line.\n")
    result = _run_checker(path)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "  1 file(s) pass the prose rules\n"


def test_a_paragraph_wrapped_over_several_lines_passes(tmp_path: Path) -> None:
    """The markdown linter's line limit makes wrapping mandatory, so the gate allows it."""
    path = _write(
        tmp_path,
        "wrapped.md",
        "A paragraph that the line limit forces onto\n"
        "a second line, and then onto\n"
        "a third line.\n"
        "\n"
        "- A list item wrapped over\n"
        "  two lines.\n",
    )
    result = _run_checker(path)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "  1 file(s) pass the prose rules\n"


def test_paragraphs_separated_by_a_blank_line_pass(tmp_path: Path) -> None:
    path = _write(tmp_path, "blank.md", "One paragraph.\n\nAnother paragraph.\n")
    result = _run_checker(path)
    assert result.returncode == 0, result.stderr


def test_list_item_run_passes(tmp_path: Path) -> None:
    cases = ("- one\n- two\n- three\n", "1. one\n2. two\n3. three\n")
    files = [_write(tmp_path, f"list{index}.md", text) for index, text in enumerate(cases)]
    result = _run_checker(*files)
    assert result.returncode == 0, result.stderr
    assert "2 file(s) pass the prose rules" in result.stdout


def test_heading_lead_in_and_fence_without_a_dash_pass(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "mixed.md",
        "# Title\n\nLead-in sentence:\n\n```text\na wall of words\n```\n",
    )
    result = _run_checker(path)
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------------------
# Exit codes and output conventions (lint-json.py's register)
# ---------------------------------------------------------------------------


def test_exit_codes_and_success_summary_go_to_stdout(tmp_path: Path) -> None:
    clean = _write(tmp_path, "clean.md", "The only line.\n")
    dirty = _write(tmp_path, "dirty.md", f"broken{EM_DASH}line\n")
    clean_run = _run_checker(clean)
    assert clean_run.returncode == 0
    assert clean_run.stdout == "  1 file(s) pass the prose rules\n"
    dirty_run = _run_checker(dirty)
    assert dirty_run.returncode == 1
    assert dirty_run.stdout == ""


def test_no_files_given_fails_instead_of_passing_on_nothing() -> None:
    """An empty list means the caller lost its files, which must not read as a pass."""
    result = _run_checker()
    assert result.returncode == 1
    assert "ERROR: no files given" in result.stderr
    assert result.stdout == ""


def test_a_file_that_is_not_utf8_fails_naming_it(tmp_path: Path) -> None:
    path = tmp_path / "binary.md"
    path.write_bytes(b"\xff\xfe")
    result = _run_checker(path)
    assert result.returncode == 1
    assert f"{path}: not valid UTF-8:" in result.stderr


def test_unreadable_file_fails_with_lint_json_wording(tmp_path: Path) -> None:
    """A path that cannot be read is a finding naming it, exit 1 (not a traceback)."""
    missing = tmp_path / "missing.md"
    result = _run_checker(missing)
    assert result.returncode == 1
    assert f"{missing}: could not read:" in result.stderr


# ---------------------------------------------------------------------------
# Repo layer: every tracked file, as git lists it
# ---------------------------------------------------------------------------


def _tracked_files() -> list[Path]:
    """Every file git tracks, relative to the repository root.

    The same set `make lint-prose` is handed: git's own list, with no walk of
    the working tree and no exclusion, so a skill, `CLAUDE.md`, a fixture under
    `tests/` and a file that is not markdown are all covered. A symlink is
    listed with its link name, as git tracks it.
    """
    root = find_root(Path(__file__).resolve().parent)
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        capture_output=True,
        text=True,
        check=True,
        env=hermetic_git_env(os.environ),
        timeout=CHECKER_TIMEOUT_SECONDS,
    ).stdout
    return sorted(Path(name) for name in listing.split("\0") if name)


def test_the_dash_check_reads_every_tracked_file() -> None:
    files = _tracked_files()
    assert Path(".agents/skills/gd-help/SKILL.md") in files
    assert Path("CLAUDE.md") in files
    assert Path("tests/test_prose_style.py") in files
    assert Path(".devcontainer/lint-prose.py") in files


def test_repo_prose_files_pass_the_gate() -> None:
    """Every tracked file passes the checker. The failure carries its file:line report."""
    root = find_root(Path(__file__).resolve().parent)
    files = _tracked_files()
    assert files, "git listed no tracked file; the walk is broken"
    result = _run_checker(*(root / relative for relative in files))
    assert result.returncode == 0, (
        "tracked files carry a dash the gate refuses: rewrite each sentence the "
        f"report names with the punctuation it needs, then re-run:\n{result.stderr}"
    )


def test_no_tracked_file_contains_an_em_or_en_dash() -> None:
    """The same rule, read with no checker in between, so the two readers confirm each other."""
    root = find_root(Path(__file__).resolve().parent)
    found: list[str] = []
    for relative in _tracked_files():
        path = root / relative
        if path.is_symlink():
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if EM_DASH in line or EN_DASH in line:
                found.append(f"{relative}:{number}: {line.strip()[:100]}")
    assert not found, "dashes found:\n" + "\n".join(found)
