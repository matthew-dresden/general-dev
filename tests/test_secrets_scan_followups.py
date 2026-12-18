"""`gd_kit.secrets_scan`: what a scan read and what its report tells the reader to do.

Three gaps a security review found in the scanner, each tested here against a real, disposable
repository:

- a staged typechange, a symlink replaced by a regular file, is staged content like any other, so a
  secret in it is found before the commit;
- a commit message is content too, and the squash commit that lands on the default branch carries
  the pull request title, so a range scan reads each message and reports a secret in one against
  the commit that holds it;
- the report ends by naming a way out, and which way out is right belongs to the repository that
  runs the scan, so the closing remedy is text the caller supplies and is absent when it supplies
  none.
"""

from __future__ import annotations

import subprocess
import uuid
from pathlib import Path

import pytest
from gitfixtures import (
    commit_text,
    credential_line,
    generated_root,
    import_secrets,
    import_secrets_scan,
    init_repo,
    rev_parse,
    stage_text,
)

# ---------------------------------------------------------------------------
# a staged typechange (item 17)
# ---------------------------------------------------------------------------


def _commit_a_symlink(root: Path, name: str) -> None:
    (root / name).symlink_to(f"target-{uuid.uuid4().hex}")
    subprocess.run(["git", "-C", str(root), "add", name], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(root), "commit", "-m", "add a link"], check=True, capture_output=True
    )


def test_a_symlink_replaced_by_a_file_holding_a_secret_is_staged_content(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "README.md", "base\n", "base commit")
    _commit_a_symlink(root, "settings")
    (root / "settings").unlink()
    stage_text(root, "settings", credential_line())

    assert secrets_scan.staged_paths(root) == ("settings",)
    scan = secrets_scan.scan_staged(root, secrets_scan.select_detectors())
    assert [(item.path, item.finding.line_number) for item in scan.findings] == [("settings", 1)]


def test_a_regular_file_replaced_by_a_symlink_is_staged_and_read_as_its_target_text(
    tmp_path: Path,
) -> None:
    secrets_scan = import_secrets_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "settings", "value = 1\n", "add a file")
    (root / "settings").unlink()
    (root / "settings").symlink_to(f"target-{uuid.uuid4().hex}")
    subprocess.run(["git", "-C", str(root), "add", "settings"], check=True, capture_output=True)

    assert secrets_scan.staged_paths(root) == ("settings",)
    scan = secrets_scan.scan_staged(root, secrets_scan.select_detectors())
    assert scan.findings == ()


def test_a_staged_deletion_is_still_left_out(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "gone.py", "value = 1\n", "add a file")
    subprocess.run(["git", "-C", str(root), "rm", "-q", "gone.py"], check=True, capture_output=True)

    assert secrets_scan.staged_paths(root) == ()


# ---------------------------------------------------------------------------
# commit messages (item 18)
# ---------------------------------------------------------------------------


def _commit_with_message(root: Path, name: str, message: str) -> str:
    stage_text(root, name, f"{uuid.uuid4().hex}\n")
    subprocess.run(
        ["git", "-C", str(root), "commit", "-m", message], check=True, capture_output=True
    )
    return rev_parse(root, "HEAD")


def _history(tmp_path: Path) -> tuple[Path, str]:
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "README.md", "base\n", "base commit")
    return root, rev_parse(root, "HEAD")


def test_a_secret_in_the_subject_of_a_commit_message_is_reported_against_that_commit(
    tmp_path: Path,
) -> None:
    secrets_scan = import_secrets_scan()
    root, base = _history(tmp_path)
    leaked = _commit_with_message(root, "a.py", f"fix: use {credential_line().strip()}")

    scan = secrets_scan.scan_range(root, f"{base}..HEAD", secrets_scan.select_detectors())

    assert [(item.commit, item.path, item.finding.line_number) for item in scan.findings] == [
        (leaked, secrets_scan.COMMIT_MESSAGE_PATH, 1)
    ]


def test_a_secret_in_the_body_of_a_commit_message_is_reported_on_its_line(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    root, base = _history(tmp_path)
    leaked = _commit_with_message(
        root, "a.py", f"fix: a thing\n\nsome words\n{credential_line().strip()}\n"
    )

    scan = secrets_scan.scan_range(root, f"{base}..HEAD", secrets_scan.select_detectors())

    assert [(item.commit, item.path, item.finding.line_number) for item in scan.findings] == [
        (leaked, secrets_scan.COMMIT_MESSAGE_PATH, 4)
    ]


def test_a_clean_message_adds_no_finding_and_only_the_message_with_the_secret_is_named(
    tmp_path: Path,
) -> None:
    secrets_scan = import_secrets_scan()
    root, base = _history(tmp_path)
    _commit_with_message(root, "a.py", "fix: a clean message")
    leaked = _commit_with_message(root, "b.py", f"fix: oops {credential_line().strip()}")
    _commit_with_message(root, "c.py", "fix: another clean message")

    scan = secrets_scan.scan_range(root, f"{base}..HEAD", secrets_scan.select_detectors())

    assert [item.commit for item in scan.findings] == [leaked]
    assert scan.commit_count == 3


def test_the_report_names_the_commit_message_and_does_not_print_the_value(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    root, base = _history(tmp_path)
    secret = credential_line().strip()
    leaked = _commit_with_message(root, "a.py", f"fix: use {secret}")
    scan = secrets_scan.scan_range(root, f"{base}..HEAD", secrets_scan.select_detectors())

    rendered = secrets_scan.render_range_report(scan)

    assert f"commit {leaked}  {secrets_scan.COMMIT_MESSAGE_PATH}:1" in rendered
    assert secret.split("=", 1)[1] not in rendered


def test_a_message_and_a_file_in_one_commit_are_both_reported(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    root, base = _history(tmp_path)
    stage_text(root, "src/config.py", credential_line())
    subprocess.run(
        ["git", "-C", str(root), "commit", "-m", f"fix: {credential_line().strip()}"],
        check=True,
        capture_output=True,
    )

    scan = secrets_scan.scan_range(root, f"{base}..HEAD", secrets_scan.select_detectors())

    assert sorted(item.path for item in scan.findings) == sorted(
        ["src/config.py", secrets_scan.COMMIT_MESSAGE_PATH]
    )


def test_the_range_cli_exits_one_for_a_secret_that_is_only_in_a_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()
    root, base = _history(tmp_path)
    _commit_with_message(root, "a.py", f"fix: {credential_line().strip()}")

    code = secrets_scan.main(["range", f"{base}..HEAD", "--root", str(root)])

    assert code == 1
    assert secrets_scan.COMMIT_MESSAGE_PATH in capsys.readouterr().out


# ---------------------------------------------------------------------------
# the remedy is the caller's (item 19)
# ---------------------------------------------------------------------------


def _report_with_a_finding(tmp_path: Path) -> tuple[object, str]:
    secrets_scan = import_secrets_scan()
    root, base = _history(tmp_path)
    commit_text(root, "src/config.py", credential_line(), "add a credential")
    scan = secrets_scan.scan_range(root, f"{base}..HEAD", secrets_scan.select_detectors())
    return scan, base


def test_the_report_names_no_way_out_unless_the_caller_supplies_one(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    scan, base = _report_with_a_finding(tmp_path)

    lines = secrets_scan.render_range_report(scan).splitlines()

    assert "  The value is in history, so removing it now is not enough." in lines
    assert f"  Rewrite:  git rebase -i {base}    (edit the offending commit, remove, continue)" in (
        lines
    )
    assert not any(line.startswith("  Or:") for line in lines)
    assert "rotate" not in "\n".join(lines)
    assert "approval" not in "\n".join(lines)


def test_the_report_closes_with_the_remedy_the_caller_supplies(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    scan, _base = _report_with_a_finding(tmp_path)
    remedy = f"follow the runbook {uuid.uuid4().hex}"

    lines = secrets_scan.render_range_report(scan, remedy=remedy).splitlines()

    assert lines[-1] == f"  Or:       {remedy}"


def test_a_clean_report_has_no_remedy_even_when_one_is_supplied(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    root, base = _history(tmp_path)
    commit_text(root, "src/config.py", "value = 1\n", "add code")
    scan = secrets_scan.scan_range(root, f"{base}..HEAD", secrets_scan.select_detectors())

    rendered = secrets_scan.render_range_report(scan, remedy="never printed")

    assert "never printed" not in rendered
    assert "Or:" not in rendered


@pytest.mark.parametrize("remedy", ["", "   ", "two\nlines"])
def test_a_remedy_that_is_blank_or_not_one_line_is_refused(tmp_path: Path, remedy: str) -> None:
    secrets_scan = import_secrets_scan()
    scan, _base = _report_with_a_finding(tmp_path)

    with pytest.raises(secrets_scan.SecretScanError, match="remedy"):
        secrets_scan.render_range_report(scan, remedy=remedy)


def test_this_repositorys_range_report_keeps_the_remedy_it_always_gave(tmp_path: Path) -> None:
    secrets = import_secrets()
    root, base = _history(tmp_path)
    commit_text(root, "src/config.py", credential_line(), "add a credential")

    rendered = secrets.render_range_report(secrets.scan_range(root, f"{base}..HEAD"))

    assert (
        "  Or:       rotate the exposed value and push deliberately with a recorded approval."
        in rendered.splitlines()
    )
