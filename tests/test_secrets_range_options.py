"""`gd_kit.secrets_scan`: a range endpoint is a revision, never an option to git.

`range <a>..<b>` hands both endpoints to `git rev-list`. An endpoint that starts with
`-` is an option to that command: `--glob=*..HEAD` made it list nothing and exit clean,
and `--output=<path>..HEAD` made git write a file. So an endpoint is refused unless it
can only be a revision, and every call that takes a revision puts `--end-of-options`
before it, so that no value from a range, a ref or a push line can be read as an option
even if the first check were missed.
"""

from __future__ import annotations

import subprocess
import uuid
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.executables import resolve_executable
from gd_kit.gitcmd import run_git as real_run_git
from gitfixtures import (
    commit_text,
    credential_line,
    generated_root,
    import_secrets_scan,
    init_repo,
    rev_parse,
)
from test_githooks import import_githooks

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "SECRETS_RANGE_OPTIONS_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

# The calls that take a revision, and so must be told where the options end.
_TAKES_A_REVISION = {"rev-list", "diff-tree", "log", "show", "merge-base"}
_END_OF_OPTIONS = "--end-of-options"


def _repository(tmp_path: Path) -> Path:
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "README.md", "base\n", "base commit")
    commit_text(root, "src/a.py", "value = 1\n", "add code")
    return root


def _dashed_ranges(tmp_path: Path) -> list[tuple[str, Path]]:
    """Ranges that git would read as options, and the file the `--output` one would
    write."""
    written = tmp_path / f"pwn-{uuid.uuid4().hex}"
    return [
        ("--glob=*..HEAD", written),
        (f"--output={written}..HEAD", written),
        ("HEAD~1..--all", written),
        ("-n1..HEAD", written),
        ("HEAD..-1", written),
    ]


@pytest.mark.parametrize("position", range(5))
def test_a_range_with_a_dashed_endpoint_is_refused_with_exit_two_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], position: int
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    revision_range, written = _dashed_ranges(tmp_path)[position]

    code = secrets_scan.main(["range", "--root", str(root), "--", revision_range])

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith("ERROR:")
    assert "malformed range argument" in captured.err
    assert not written.exists()
    assert not Path(f"{written}..HEAD").exists()


def test_the_refusal_names_the_endpoint_and_the_form_it_expects(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)

    secrets_scan.main(["range", "--root", str(root), "--", "HEAD~1..--all"])

    err = capsys.readouterr().err
    assert "'--all'" in err
    assert "starts with '-'" in err
    assert "<a>..<b>" in err


@pytest.mark.parametrize("position", range(5))
def test_the_library_refuses_the_same_ranges_before_it_runs_git(
    tmp_path: Path, position: int
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    revision_range, written = _dashed_ranges(tmp_path)[position]

    with pytest.raises(secrets_scan.SecretScanError, match="malformed range argument"):
        secrets_scan.commits_in_range(root, revision_range)
    with pytest.raises(secrets_scan.SecretScanError, match="malformed range argument"):
        secrets_scan.scan_range(root, revision_range, secrets_scan.select_detectors())

    assert not written.exists()


def test_a_dashed_endpoint_is_not_a_clean_scan_of_zero_commits(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The reported bypass: `--glob=*..HEAD` listed nothing, so a leaked secret scanned
    clean."""
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    commit_text(root, "src/leak.py", credential_line(), "add a credential")

    code = secrets_scan.main(["range", "--root", str(root), "--", "--glob=*..HEAD"])

    assert code == 2
    assert "commits scanned: 0" not in capsys.readouterr().out


def test_an_ordinary_range_still_scans_and_finds_what_it_did(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    base = rev_parse(root, "HEAD")
    commit_text(root, "src/leak.py", credential_line(), "add a credential")

    code = secrets_scan.main(["range", "--root", str(root), f"{base}..HEAD"])

    assert code == 1
    assert "src/leak.py:1" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# every call that takes a revision says where the options end
# ---------------------------------------------------------------------------


def _record_git_calls(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType
) -> list[tuple[str, ...]]:
    """Replace the module's `run_git` with one that records its arguments and then runs
    git."""
    calls: list[tuple[str, ...]] = []

    def recording(args: Sequence[str], **kwargs: Any) -> Any:
        calls.append(tuple(args))
        return real_run_git(args, **kwargs)

    monkeypatch.setattr(module, "run_git", recording)
    return calls


def _revision_calls(calls: list[tuple[str, ...]]) -> list[tuple[str, ...]]:
    """The calls that take a revision; the staged-index forms take a path, not a
    revision."""
    return [
        call
        for call in calls
        if call[0] in _TAKES_A_REVISION
        and not (call[0] == "show" and call[1].startswith(":"))
    ]


def test_every_revision_a_range_scan_passes_to_git_follows_the_end_of_options_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets_scan = import_secrets_scan()
    root = _repository(tmp_path)
    base = rev_parse(root, "HEAD~1")
    calls = _record_git_calls(monkeypatch, secrets_scan)

    secrets_scan.scan_range(root, f"{base}..HEAD", secrets_scan.select_detectors())

    revision_calls = _revision_calls(calls)
    assert {call[0] for call in revision_calls} >= {"rev-list", "diff-tree", "log"}
    for call in revision_calls:
        assert _END_OF_OPTIONS in call, call
        marker = call.index(_END_OF_OPTIONS)
        assert marker < len(call) - 1, call
        assert not any(argument.startswith("-") for argument in call[marker + 1 :]), (
            call
        )


def test_a_binary_file_read_follows_the_marker_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets_scan = import_secrets_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "README.md", "base\n", "base commit")
    base = rev_parse(root, "HEAD")
    (root / "image.bin").write_bytes(b"\x00\x01\x02 not text")
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "add", "image.bin"],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "commit",
            "-m",
            "add a binary file",
        ],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    calls = _record_git_calls(monkeypatch, secrets_scan)

    secrets_scan.scan_range(root, f"{base}..HEAD", secrets_scan.select_detectors())

    shows = [
        call for call in calls if call[0] == "show" and not call[1].startswith(":")
    ]
    assert shows
    for call in shows:
        assert call[1] == _END_OF_OPTIONS, call


def test_the_merge_base_a_push_derives_follows_the_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    githooks = import_githooks()
    root = _repository(tmp_path)
    tip = rev_parse(root, "HEAD")
    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "update-ref",
            "refs/remotes/origin/main",
            rev_parse(root, "HEAD~1"),
        ],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    calls = _record_git_calls(monkeypatch, githooks)

    githooks.ranges_from_push_refs(
        f"refs/heads/x {tip} refs/heads/x {'0' * len(tip)}\n", root
    )

    merge_bases = [call for call in calls if call[0] == "merge-base"]
    assert merge_bases
    for call in merge_bases:
        assert call[1] == _END_OF_OPTIONS, call
