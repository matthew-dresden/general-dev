"""`gd_kit.secrets_scan`: a scan of the whole history says so, instead of calling it a
pushed range.

A push of a branch that no remote-tracking ref helps with is scanned from the empty
tree, so the range is `<empty tree>..<tip>`. Its report used to open with "pushed range
<empty tree>..<tip>" and to suggest a rebase onto the empty tree, which no one can do. A
scan whose base is the empty tree is a full-history scan: it has its own header, and its
hint is the rebase that really rewrites all of history, `git rebase -i --root`. A scan
of a range with a real base reads as it always did.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.executables import resolve_executable
from gitfixtures import (
    commit_text,
    credential_line,
    generated_root,
    import_secrets,
    import_secrets_scan,
    init_repo,
    rev_parse,
)

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "SECRETS_FULL_HISTORY_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0


def _empty_tree(root: Path) -> str:
    """The empty tree's object id under `root`, derived by git and not by the code under
    test."""
    done = subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "hash-object",
            "-t",
            "tree",
            "--stdin",
        ],
        input=b"",
        capture_output=True,
        check=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    return done.stdout.decode("utf-8").strip()


def _history_with_a_credential(tmp_path: Path) -> Path:
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "README.md", "base\n", "base commit")
    commit_text(root, "src/config.py", credential_line(), "add a credential")
    return root


def test_a_scan_from_the_empty_tree_is_a_full_history_scan(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    root = _history_with_a_credential(tmp_path)

    scan = secrets_scan.scan_range(
        root, f"{_empty_tree(root)}..HEAD", secrets_scan.select_detectors()
    )

    assert scan.full_history is True


def test_a_scan_from_a_real_commit_is_not_a_full_history_scan(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    root = _history_with_a_credential(tmp_path)
    base = rev_parse(root, "HEAD~1")

    scan = secrets_scan.scan_range(
        root, f"{base}..HEAD", secrets_scan.select_detectors()
    )

    assert scan.full_history is False


def test_the_full_history_report_has_its_own_header_and_hint(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    root = _history_with_a_credential(tmp_path)
    empty_tree = _empty_tree(root)
    scan = secrets_scan.scan_range(
        root, f"{empty_tree}..HEAD", secrets_scan.select_detectors()
    )

    lines = secrets_scan.render_range_report(scan).splitlines()

    assert lines[0] == "[LINT] secrets in the full history up to HEAD"
    assert "pushed range" not in "\n".join(lines)
    assert empty_tree not in "\n".join(lines)
    assert any("git rebase -i --root" in line for line in lines)
    assert any("The value is in history" in line for line in lines)


def test_the_full_history_report_of_a_clean_history_still_counts_the_commits(
    tmp_path: Path,
) -> None:
    secrets_scan = import_secrets_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "README.md", "base\n", "base commit")
    scan = secrets_scan.scan_range(
        root, f"{_empty_tree(root)}..HEAD", secrets_scan.select_detectors()
    )

    lines = secrets_scan.render_range_report(scan).splitlines()

    assert lines == [
        "[LINT] secrets in the full history up to HEAD",
        "  commits scanned: 1",
    ]


def test_a_range_with_a_real_base_keeps_the_header_and_the_rebase_hint_it_always_had(
    tmp_path: Path,
) -> None:
    secrets_scan = import_secrets_scan()
    root = _history_with_a_credential(tmp_path)
    base = rev_parse(root, "HEAD~1")
    scan = secrets_scan.scan_range(
        root, f"{base}..HEAD", secrets_scan.select_detectors()
    )

    lines = secrets_scan.render_range_report(scan).splitlines()

    assert lines[0] == f"[LINT] secrets in pushed range {base}..HEAD"
    assert any(f"git rebase -i {base}" in line for line in lines)
    assert not any("--root" in line for line in lines)


def test_this_repositorys_range_report_carries_the_flag_and_the_header_too(
    tmp_path: Path,
) -> None:
    secrets = import_secrets()
    root = _history_with_a_credential(tmp_path)

    report = secrets.scan_range(root, f"{_empty_tree(root)}..HEAD")

    assert report.full_history is True
    assert secrets.render_range_report(report).splitlines()[0] == (
        "[LINT] secrets in the full history up to HEAD"
    )
