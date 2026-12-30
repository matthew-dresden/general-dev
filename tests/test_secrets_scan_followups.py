"""`gd_kit.secrets_scan`: what a scan read and what its report tells the reader to do.

Three gaps a security review found in the scanner, each tested here against a real,
disposable repository:

- a staged typechange, a symlink replaced by a regular file, is staged content like any
  other, so a secret in it is found before the commit;
- a commit message is content too, and the squash commit that lands on the default
  branch carries the pull request title, so a range scan reads each message and reports
  a secret in one against the commit that holds it;
- the report ends by naming a way out, and which way out is right belongs to the
  repository that runs the scan, so the closing remedy is text the caller supplies and
  is absent when it supplies none.
"""

from __future__ import annotations

import subprocess
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gd_kit.executables import resolve_executable
from gitfixtures import (
    commit_text,
    credential_line,
    generated_repository,
    generated_root,
    import_secrets,
    import_secrets_scan,
    init_repo,
    rev_parse,
    stage_text,
)
from gitignore_check import ignored_paths
from markdown_blocks import collapse
from signed_commit_support import (
    OUTPUT_SETTINGS,
    commit_signed,
    set_output_setting,
    signing_key,
    verify_with,
)

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "SECRETS_SCAN_FOLLOWUPS_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

# ---------------------------------------------------------------------------
# a staged typechange (item 17)
# ---------------------------------------------------------------------------


def _commit_a_symlink(root: Path, name: str) -> None:
    (root / name).symlink_to(f"target-{uuid.uuid4().hex}")
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "add", name],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "commit", "-m", "add a link"],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )


def test_a_symlink_replaced_by_a_file_holding_a_secret_is_staged_content(
    tmp_path: Path,
) -> None:
    secrets_scan = import_secrets_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "README.md", "base\n", "base commit")
    _commit_a_symlink(root, "settings")
    (root / "settings").unlink()
    stage_text(root, "settings", credential_line())

    assert secrets_scan.staged_paths(root) == ("settings",)
    scan = secrets_scan.scan_staged(root, secrets_scan.select_detectors())
    assert [(item.path, item.finding.line_number) for item in scan.findings] == [
        ("settings", 1)
    ]


def test_a_regular_file_replaced_by_a_symlink_is_staged_and_read_as_its_target_text(
    tmp_path: Path,
) -> None:
    secrets_scan = import_secrets_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "settings", "value = 1\n", "add a file")
    (root / "settings").unlink()
    (root / "settings").symlink_to(f"target-{uuid.uuid4().hex}")
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "add", "settings"],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )

    assert secrets_scan.staged_paths(root) == ("settings",)
    scan = secrets_scan.scan_staged(root, secrets_scan.select_detectors())
    assert scan.findings == ()


def test_a_staged_deletion_is_still_left_out(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "gone.py", "value = 1\n", "add a file")
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "rm", "-q", "gone.py"],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )

    assert secrets_scan.staged_paths(root) == ()


# ---------------------------------------------------------------------------
# commit messages (item 18)
# ---------------------------------------------------------------------------


def _commit_with_message(root: Path, name: str, message: str) -> str:
    stage_text(root, name, f"{uuid.uuid4().hex}\n")
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "commit", "-m", message],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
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

    scan = secrets_scan.scan_range(
        root, f"{base}..HEAD", secrets_scan.select_detectors()
    )

    assert [
        (item.commit, item.path, item.finding.line_number) for item in scan.findings
    ] == [(leaked, secrets_scan.COMMIT_MESSAGE_PATH, 1)]


def test_a_secret_in_the_body_of_a_commit_message_is_reported_on_its_line(
    tmp_path: Path,
) -> None:
    secrets_scan = import_secrets_scan()
    root, base = _history(tmp_path)
    leaked = _commit_with_message(
        root, "a.py", f"fix: a thing\n\nsome words\n{credential_line().strip()}\n"
    )

    scan = secrets_scan.scan_range(
        root, f"{base}..HEAD", secrets_scan.select_detectors()
    )

    assert [
        (item.commit, item.path, item.finding.line_number) for item in scan.findings
    ] == [(leaked, secrets_scan.COMMIT_MESSAGE_PATH, 4)]


def test_a_clean_message_adds_no_finding_and_only_the_message_with_the_secret_is_named(
    tmp_path: Path,
) -> None:
    secrets_scan = import_secrets_scan()
    root, base = _history(tmp_path)
    _commit_with_message(root, "a.py", "fix: a clean message")
    leaked = _commit_with_message(
        root, "b.py", f"fix: oops {credential_line().strip()}"
    )
    _commit_with_message(root, "c.py", "fix: another clean message")

    scan = secrets_scan.scan_range(
        root, f"{base}..HEAD", secrets_scan.select_detectors()
    )

    assert [item.commit for item in scan.findings] == [leaked]
    assert scan.commit_count == 3


def test_the_report_names_the_commit_message_and_does_not_print_the_value(
    tmp_path: Path,
) -> None:
    secrets_scan = import_secrets_scan()
    root, base = _history(tmp_path)
    secret = credential_line().strip()
    leaked = _commit_with_message(root, "a.py", f"fix: use {secret}")
    scan = secrets_scan.scan_range(
        root, f"{base}..HEAD", secrets_scan.select_detectors()
    )

    rendered = secrets_scan.render_range_report(scan)

    assert f"commit {leaked}  {secrets_scan.COMMIT_MESSAGE_PATH}:1" in rendered
    assert secret.split("=", 1)[1] not in rendered


def test_a_message_and_a_file_in_one_commit_are_both_reported(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    root, base = _history(tmp_path)
    stage_text(root, "src/config.py", credential_line())
    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "commit",
            "-m",
            f"fix: {credential_line().strip()}",
        ],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )

    scan = secrets_scan.scan_range(
        root, f"{base}..HEAD", secrets_scan.select_detectors()
    )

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
    scan = secrets_scan.scan_range(
        root, f"{base}..HEAD", secrets_scan.select_detectors()
    )
    return scan, base


def test_the_report_names_no_way_out_unless_the_caller_supplies_one(
    tmp_path: Path,
) -> None:
    secrets_scan = import_secrets_scan()
    scan, base = _report_with_a_finding(tmp_path)

    lines = secrets_scan.render_range_report(scan).splitlines()

    assert "  The value is in history, so removing it now is not enough." in lines
    assert (
        f"  Rewrite:  git rebase -i {base}    (edit the offending commit, remove, "
        "continue)" in (lines)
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
    scan = secrets_scan.scan_range(
        root, f"{base}..HEAD", secrets_scan.select_detectors()
    )

    rendered = secrets_scan.render_range_report(scan, remedy="never printed")

    assert "never printed" not in rendered
    assert "Or:" not in rendered


@pytest.mark.parametrize("remedy", ["", "   ", "two\nlines"])
def test_a_remedy_that_is_blank_or_not_one_line_is_refused(
    tmp_path: Path, remedy: str
) -> None:
    secrets_scan = import_secrets_scan()
    scan, _base = _report_with_a_finding(tmp_path)

    with pytest.raises(secrets_scan.SecretScanError, match="remedy"):
        secrets_scan.render_range_report(scan, remedy=remedy)


def test_this_repositorys_range_report_names_the_leaked_secret_procedure(
    tmp_path: Path,
) -> None:
    """The way out is to rotate, rewrite and push, and never to push past the hook."""
    secrets = import_secrets()
    root, base = _history(tmp_path)
    commit_text(root, "src/config.py", credential_line(), "add a credential")

    rendered = secrets.render_range_report(secrets.scan_range(root, f"{base}..HEAD"))

    (remedy,) = [line for line in rendered.splitlines() if line.startswith("  Or:")]
    assert remedy.startswith("  Or:       rotate the exposed value")
    assert "docs/environment-files.md#the-secrets-scanner" in remedy
    assert "recorded approval" not in rendered
    assert "push deliberately" not in rendered
    assert "\n" not in remedy


def _documents_stating_the_procedure(root: Path) -> list[str]:
    """The markdown under `root` that states the leaked-secret procedure, as paths
    relative to `root`, sorted.

    A holder is a document this repository owns. The walk asks git, at `root`, which
    candidates are ignored and counts none of those: a warm Terragrunt cache under a
    per-instance scaffold, ignored by `remote-instances/*/.terragrunt-cache/`, carries
    a full copy of the repository, docs included, and a clone the workspace keeps
    beside this one under `repos/`, ignored by `/repos/*`, is its own repository's to
    keep in step. Agent worktrees stand under `.claude/worktrees`; a copy there is the
    worktree's own too, and git need not name that tree for the walk to pass it.
    """
    candidates = sorted(root.rglob("*.md"))
    ignored = ignored_paths(root, candidates)
    holders: list[str] = []
    for path in candidates:
        shown = str(path.relative_to(root))
        if path in ignored or ".claude/worktrees" in shown:
            continue
        if "git filter-repo" in path.read_text(encoding="utf-8"):
            holders.append(shown)
    return holders


def test_a_worktree_of_an_agent_is_no_holder_of_the_procedure(tmp_path: Path) -> None:
    """A worktree under .claude/worktrees may restate the procedure; its copy is the
    worktree's own, so the walk counts only what the repository owns. Git need not
    ignore that tree for this: the walk passes it by its path alone."""
    root = generated_repository(tmp_path)
    owned = root / "docs" / "environment-files.md"
    owned.parent.mkdir(parents=True)
    owned.write_text("the remedy names git filter-repo\n", encoding="utf-8")
    worktree = root / ".claude" / "worktrees" / "a-branch" / "docs" / "note.md"
    worktree.parent.mkdir(parents=True)
    worktree.write_text("git filter-repo\n", encoding="utf-8")

    assert _documents_stating_the_procedure(root) == ["docs/environment-files.md"]


def test_a_clone_beside_the_workspace_is_no_holder_of_the_procedure(
    tmp_path: Path,
) -> None:
    """The workspace clones other repositories beside this one and keeps them under
    `repos/`, where `/repos/*` in `.gitignore` ignores them, so a clone may restate
    the procedure too, and its copy is that repository's to keep in step, never a
    holder of this repository's rule."""
    root = generated_repository(tmp_path)
    commit_text(
        root,
        ".gitignore",
        "/repos/*\n",
        "ignore the clones beside the workspace",
    )
    commit_text(
        root,
        "docs/environment-files.md",
        "the remedy names git filter-repo\n",
        "state the procedure once",
    )
    clone = root / "repos" / "another-repository" / "docs" / "runbook.md"
    clone.parent.mkdir(parents=True)
    clone.write_text("git filter-repo\n", encoding="utf-8")

    assert _documents_stating_the_procedure(root) == ["docs/environment-files.md"]


def test_a_terragrunt_cache_copy_of_the_docs_is_no_holder_of_the_procedure(
    tmp_path: Path,
) -> None:
    """A warm Terragrunt cache under a per-instance scaffold carries a full copy of
    the repository, docs included (`remote-instances/*/.terragrunt-cache/` in
    `.gitignore`), so a cache copy of the procedure is debris and never a holder."""
    root = generated_repository(tmp_path)
    commit_text(
        root,
        ".gitignore",
        "remote-instances/*/.terragrunt-cache/\n",
        "ignore the terragrunt caches",
    )
    commit_text(
        root,
        "docs/environment-files.md",
        "the remedy names git filter-repo\n",
        "state the procedure once",
    )
    cache_copy = (
        root
        / "remote-instances"
        / "u197"
        / ".terragrunt-cache"
        / f"{uuid.uuid4().hex}"
        / "module"
        / "docs"
        / "environment-files.md"
    )
    cache_copy.parent.mkdir(parents=True)
    cache_copy.write_text("git filter-repo\n", encoding="utf-8")

    assert _documents_stating_the_procedure(root) == ["docs/environment-files.md"]


def test_the_procedure_the_remedy_links_to_is_stated_once_in_the_scanner_docs() -> None:
    root = find_root(Path(__file__).resolve().parent)
    page = collapse(
        (root / "docs" / "environment-files.md").read_text(encoding="utf-8")
    )
    heading = "#### The secrets scanner"

    assert heading in (root / "docs" / "environment-files.md").read_text(
        encoding="utf-8"
    )
    section = page[page.index(heading) :]
    for step in (
        "Rotate the value first",
        "git rebase -i",
        "git rebase -i --root",
        "git filter-repo",
        "Never push past the hook",
    ):
        assert step in section, step
    assert _documents_stating_the_procedure(root) == ["docs/environment-files.md"]


def test_the_quality_skill_does_not_tell_an_operator_to_push_past_the_hook() -> None:
    root = find_root(Path(__file__).resolve().parent)
    skill = (root / ".agents" / "skills" / "gd-quality" / "SKILL.md").read_text(
        encoding="utf-8"
    )

    assert "recorded approval" not in skill
    assert "push deliberately" not in skill


# ---------------------------------------------------------------------------
# a message that cannot be read is refused, not skipped (item 18)
# ---------------------------------------------------------------------------


def test_the_message_of_a_commit_is_read_line_by_line_from_one(tmp_path: Path) -> None:
    secrets_scan = import_secrets_scan()
    root, base = _history(tmp_path)
    _commit_with_message(root, "a.py", "fix: a thing\n\nthe body\n")

    lines = secrets_scan.commit_message_lines(root, rev_parse(root, "HEAD"))

    assert lines == ((1, "fix: a thing"), (2, ""), (3, "the body"))
    assert base != rev_parse(root, "HEAD")


@pytest.mark.parametrize("setting", OUTPUT_SETTINGS.values(), ids=OUTPUT_SETTINGS)
def test_a_signed_commit_message_is_numbered_as_written_whatever_git_is_set_to_print(
    tmp_path: Path, setting: tuple[str, str]
) -> None:
    """Only `log.showSignature` changes what the message format prints: it puts the
    verdict on the signature before the message, which shifts every line number. Git
    applies `log.decorate` and `color.ui` to a built-in format and not to a message, so
    their cases guard that and the next case pins the options that keep it so."""
    secrets_scan = import_secrets_scan()
    root, _base = _history(tmp_path)
    key = signing_key(tmp_path / "keys")
    verify_with(root, key)
    commit = commit_signed(
        root, "a.py", f"{uuid.uuid4().hex}\n", "fix: a thing\n\nthe body", key
    )
    set_output_setting(root, setting)

    lines = secrets_scan.commit_message_lines(root, commit)

    assert lines == ((1, "fix: a thing"), (2, ""), (3, "the body"))


def _git_commands_asked(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The arguments of every `run_git` call the scanner makes from now on, in order,
    each still run for real."""
    secrets_scan = import_secrets_scan()
    asked: list[list[str]] = []
    run_git = secrets_scan.run_git

    def recording(args: Sequence[str], **kwargs: Any) -> bytes:
        asked.append(list(args))
        read: bytes = run_git(args, **kwargs)
        return read

    monkeypatch.setattr(secrets_scan, "run_git", recording)
    return asked


def test_the_message_is_read_with_the_log_settings_of_the_person_overridden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each option is on the command line ahead of the revision, where git reads it as
    an option and not as a name."""
    secrets_scan = import_secrets_scan()
    root, _base = _history(tmp_path)
    commit = _commit_with_message(root, "a.py", "fix: a thing")
    asked = _git_commands_asked(monkeypatch)

    secrets_scan.commit_message_lines(root, commit)

    (words,) = asked
    before_the_revision = words[: words.index(secrets_scan.END_OF_OPTIONS)]
    for option in ("--no-show-signature", "--no-decorate", "--no-color"):
        assert option in before_the_revision, words


def _git_output(root: Path, *args: str, input_bytes: bytes | None = None) -> str:
    done = subprocess.run(
        [resolve_executable("git"), "-C", str(root), *args],
        input=input_bytes,
        capture_output=True,
        check=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    return done.stdout.decode("utf-8").strip()


def _commit_with_raw_message(root: Path, message: bytes) -> str:
    """A commit on top of HEAD whose message is exactly `message`, written as the object
    it is.

    `git commit` and `git commit-tree` both repair a message that is not UTF-8 before
    storing it, so the only way to hold one is to write the commit object itself.
    """
    header = (
        f"tree {rev_parse(root, 'HEAD^{tree}')}\n"
        f"parent {rev_parse(root, 'HEAD')}\n"
        f"author {_git_output(root, 'var', 'GIT_AUTHOR_IDENT')}\n"
        f"committer {_git_output(root, 'var', 'GIT_COMMITTER_IDENT')}\n\n"
    )
    return _git_output(
        root,
        "hash-object",
        "-t",
        "commit",
        "-w",
        "--stdin",
        input_bytes=header.encode() + message,
    )


def test_a_message_that_is_not_utf8_is_refused_and_names_the_commit(
    tmp_path: Path,
) -> None:
    secrets_scan = import_secrets_scan()
    root, _base = _history(tmp_path)
    commit = _commit_with_raw_message(root, b"fix: \xff\xfe not utf-8\n")

    with pytest.raises(secrets_scan.SecretScanError, match="not valid UTF-8") as raised:
        secrets_scan.commit_message_lines(root, commit)

    assert commit in str(raised.value)


def test_the_refusal_to_read_a_message_names_the_command_that_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets_scan = import_secrets_scan()
    root, _base = _history(tmp_path)
    absent = "1" * len(rev_parse(root, "HEAD"))
    asked = _git_commands_asked(monkeypatch)

    with pytest.raises(secrets_scan.SecretScanError) as raised:
        secrets_scan.commit_message_lines(root, absent)

    (words,) = asked
    assert f"ran 'git {' '.join(words)}'" in str(raised.value)
    for option in ("--no-show-signature", "--no-decorate", "--no-color"):
        assert option in str(raised.value)


def test_a_commit_that_does_not_exist_is_refused_with_git_s_message(
    tmp_path: Path,
) -> None:
    secrets_scan = import_secrets_scan()
    root, _base = _history(tmp_path)
    absent = "1" * len(rev_parse(root, "HEAD"))

    with pytest.raises(
        secrets_scan.SecretScanError, match="cannot read the message of commit"
    ):
        secrets_scan.commit_message_lines(root, absent)


def test_reading_a_message_without_git_on_the_path_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets_scan = import_secrets_scan()
    root, _base = _history(tmp_path)
    monkeypatch.setenv("PATH", "")

    with pytest.raises(secrets_scan.SecretScanError, match="git is not installed"):
        secrets_scan.commit_message_lines(root, "HEAD")


def test_the_quality_skill_lists_the_rotation_first_and_links_the_procedure() -> None:
    root = find_root(Path(__file__).resolve().parent)
    raw = (root / ".agents" / "skills" / "gd-quality" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    section = collapse(raw.split("\n## Secret findings\n")[1].split("\n## ")[0])
    rotate, rewrite = "**Rotate the exposed value**", "**Rewrite history**"

    assert rotate in section
    assert rewrite in section
    assert section.index(rotate) < section.index(rewrite)
    assert "rather than choosing one" not in section
    assert "(../../../docs/environment-files.md#the-secrets-scanner)" in section
