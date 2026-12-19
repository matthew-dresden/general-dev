"""Tests for devcontainer_config.secrets: the general-dev sources the kit's scanner is given.

`gd_kit.secrets_scan` owns the generic detectors, the selection by name, and the staged and range
scans (`tests/test_secrets_scan.py`). What stays here is what only this repository knows: every
resolved hostcreds credential value, every line of the developer's own `shell.env` (less the lines
the tracked `shell.env.example` shares between the index and `HEAD`), and the report lines that
show how many of each were compared. They reach the kit's scanner as extra detectors, so the
output of `make lint-secrets` is the kit's report with those lines between its counts and its
findings.

The `devcontainer_config` import is deferred into function bodies (via `_import_secrets`) instead
of done once at module scope, for the reason documented in `tests/test_repo.py`: the TDD RED gate
stashes this unit's production-source files and re-runs a single named test node, and a
module-level `from devcontainer_config.secrets import ...` would fail collection for the whole file
(pytest exit 2, no test outcome recorded) instead of failing the one test for the real reason.

No credential-shaped literal is stored pre-assembled: positive samples are composed at run time, as
`tests/test_secrets_scan.py` documents for the scanner's own case table.
"""

from __future__ import annotations

import ast
import importlib
import json
import subprocess
import uuid
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from devcontainer_config.repo import find_root
from gitfixtures import commit_text, generated_root, init_repo, stage_bytes, stage_text


def _import_secrets() -> ModuleType:
    """Import devcontainer_config.secrets from inside a function body.

    See the module docstring for why this is not a module-level import.
    """
    return importlib.import_module("devcontainer_config.secrets")


def _import_scan() -> ModuleType:
    """Import gd_kit.secrets_scan from inside a function body."""
    return importlib.import_module("gd_kit.secrets_scan")


def _secrets_module_path() -> Path:
    return (
        Path(__file__).resolve().parents[1]
        / ".claude"
        / "plugins"
        / "devcontainer"
        / "scripts"
        / "devcontainer_config"
        / "secrets.py"
    )


def _scan_lines(
    lines: Sequence[tuple[int, str]],
    *,
    shell_env_lines: tuple[str, ...] = (),
    hostcreds_values: tuple[tuple[str, str], ...] = (),
) -> tuple[Any, ...]:
    """`lines` scanned with the kit's detectors plus this repository's two sources."""
    secrets = _import_secrets()
    scan = _import_scan()
    extras = secrets.source_detectors(
        shell_env_lines=shell_env_lines, hostcreds_values=hostcreds_values
    )
    return tuple(scan.scan_lines(lines, scan.select_detectors(extra=extras)))


def _sample_sso_portal_url() -> str:
    """A sso-portal-url-shaped sample, composed at run time (never stored assembled)."""
    return f"https://{uuid.uuid4().hex}.awsapps.com/start"


def _real_shell_env_example_text() -> str:
    """This repository's own `shell.env.example`, read fresh for every call.

    AC-TEST-001's fixture uses this instead of a synthetic all-comment/
    all-empty-assignment template (E2-F1-S1-T4 review round 4, test_review
    FAIL): a synthetic template built from only placeholder-shaped lines
    cannot observe a false positive on a concrete-default line such as
    `export DEFAULT_GIT_BRANCH='main'` or `unset GIT_EDITOR`, which the real
    template ships and which the reported defect (AC-CODE-001, "87
    false-positive findings") was measured against. `find_root` is imported
    at module scope, and this function reads the file fresh rather than
    caching it, for the same reason `tests/test_postcreate_hooks.py` documents for its
    own `_shell_env_example_text` helper: `repo.py` is not in this task's
    Changes Manifest, so the TDD RED gate's stash of `secrets.py` never
    touches this import path.
    """
    return (find_root(Path(__file__).resolve().parent) / "shell.env.example").read_text(
        encoding="utf-8"
    )


def _monkeypatch_subprocess_run_raises(
    monkeypatch: pytest.MonkeyPatch, raised: BaseException
) -> None:
    def _raise(*_args: object, **_kwargs: object) -> None:
        raise raised

    monkeypatch.setattr(subprocess, "run", _raise)


def test_shell_env_line_detector_flags_matching_line() -> None:
    """A line present in the `shell.env` lines handed over is reported."""
    shell_env_line = f"SOME_VAR=example-value-{uuid.uuid4().hex}"

    findings = _scan_lines([(3, shell_env_line)], shell_env_lines=(shell_env_line,))

    assert len(findings) == 1
    assert findings[0].detector_id == "shell-env-line"
    assert findings[0].description == "shell.env line"
    assert findings[0].line_number == 3
    assert findings[0].matched_text == shell_env_line
    assert findings[0].printable is False


def test_shell_env_line_detector_ignores_unrelated_line() -> None:
    findings = _scan_lines(
        [(1, "an unrelated line of code")],
        shell_env_lines=(f"SOME_VAR=example-value-{uuid.uuid4().hex}",),
    )

    assert findings == ()


def test_hostcreds_value_detector_flags_line_containing_the_value() -> None:
    """A line containing a resolved hostcreds value yields exactly one finding that
    names the credential -- and neither the finding nor its redacted render ever
    contains the value itself."""
    scan = _import_scan()
    name = "ZAI_API_KEY"
    probe = uuid.uuid4().hex

    findings = _scan_lines([(5, f"export TOKEN={probe}")], hostcreds_values=((name, probe),))

    assert len(findings) == 1
    finding = findings[0]
    assert finding.detector_id == "hostcreds-value"
    assert finding.description == "hostcreds credential value"
    assert finding.line_number == 5
    assert finding.matched_text == f"{name} value"
    assert finding.printable is False
    rendered = scan.render_finding(finding)
    rendered_report_line = f"src/leak.py:5: {finding.description}: {rendered}"
    assert probe not in finding.matched_text
    assert probe not in rendered
    assert probe not in rendered_report_line
    assert name in finding.matched_text


def test_hostcreds_value_detector_catches_value_embedded_mid_line() -> None:
    """A forty-character value embedded in longer surrounding text is caught."""
    probe = (uuid.uuid4().hex + uuid.uuid4().hex)[:40]
    line = f"curl -H 'Authorization: Basic {probe}' https://example.test/v1/data"

    findings = _scan_lines([(1, line)], hostcreds_values=(("LONG_TOKEN", probe),))

    assert len(findings) == 1
    assert findings[0].detector_id == "hostcreds-value"


def test_hostcreds_value_detector_matches_a_short_value_only_whole() -> None:
    """A value under the segment threshold is matched whole, never in part."""
    probe = uuid.uuid4().hex[:8]
    assert len(probe) < 12
    values = (("SHORT_TOKEN", probe),)

    whole = _scan_lines([(1, f"key={probe}")], hostcreds_values=values)
    partial = _scan_lines([(1, f"key={probe[:5]}")], hostcreds_values=values)

    assert len(whole) == 1
    assert whole[0].detector_id == "hostcreds-value"
    assert partial == ()


def test_hostcreds_value_detector_matches_a_multiline_value_per_long_segment() -> None:
    """A newline-bearing value is matched per maximal segment at least the threshold
    long, from any qualifying segment; shorter segments are never matched, because a
    fragment that small collides with ordinary content."""
    first_segment = (uuid.uuid4().hex + uuid.uuid4().hex)[:40]
    second_segment = uuid.uuid4().hex + "tail-of-second"
    value = f"{first_segment}\nshort\n{second_segment}"
    values = (("MULTI_LINE", value),)

    first = _scan_lines([(1, f"data: {first_segment}")], hostcreds_values=values)
    second = _scan_lines([(2, f"data: {second_segment}")], hostcreds_values=values)
    short = _scan_lines([(3, "a line that merely mentions short things")], hostcreds_values=values)

    assert len(first) == 1
    assert first[0].detector_id == "hostcreds-value"
    assert len(second) == 1
    assert second[0].detector_id == "hostcreds-value"
    assert short == ()


def test_hostcreds_value_detector_matches_a_crlf_value_on_every_segment() -> None:
    """A `\\r\\n`-separated value is matched on every qualifying segment once staged
    split into its lines: scanned lines are `str.splitlines` output, which breaks on
    `\\r\\n` and keeps no trailing `\\r`, so a segment split on `\\n` alone -- still
    carrying its `\\r` -- could never match any scanned line but the value's last."""
    first_segment = (uuid.uuid4().hex + uuid.uuid4().hex)[:40]
    second_segment = uuid.uuid4().hex + "tail-of-second"
    value = f"{first_segment}\r\n{second_segment}"

    findings = _scan_lines(
        [(1, first_segment), (2, second_segment)], hostcreds_values=(("CRLF_TOKEN", value),)
    )

    assert [finding.line_number for finding in findings] == [1, 2]
    assert {finding.detector_id for finding in findings} == {"hostcreds-value"}


def test_hostcreds_value_detector_matches_a_carriage_return_bearing_single_line_value() -> None:
    """A value holding a `\\r` but no `\\n` is still matched: under the
    `str.splitlines` grammar it spans two segments, and the segment a scanned line
    actually contains is found, where comparing the value whole -- `\\r` included --
    could match nothing, no scanned line ever carrying a `\\r`."""
    head = (uuid.uuid4().hex + uuid.uuid4().hex)[:24]
    value = f"{head}\r{uuid.uuid4().hex}"

    findings = _scan_lines([(1, f"token={head}")], hostcreds_values=(("CR_TOKEN", value),))

    assert len(findings) == 1
    assert findings[0].detector_id == "hostcreds-value"


def test_hostcreds_value_detector_never_matches_a_value_of_only_short_segments() -> None:
    """A value whose every segment is under the threshold matches nothing, so its
    fragments cannot collide with ordinary lines."""
    findings = _scan_lines(
        [(1, "here: tiny"), (2, "there: fragment"), (3, "and: elsewhere")],
        hostcreds_values=(
            ("FRAGMENTS", "tiny\nfragment"),
            ("TRAILING", f"{uuid.uuid4().hex[:6]}\n"),
        ),
    )

    assert findings == ()


def test_hostcreds_value_detector_ignores_unrelated_lines() -> None:
    findings = _scan_lines(
        [(1, "an unrelated line of code")],
        hostcreds_values=(("ZAI_API_KEY", uuid.uuid4().hex),),
    )

    assert findings == ()


def test_the_two_sources_run_after_every_generic_detector_and_alongside_a_selection() -> None:
    secrets = _import_secrets()
    scan = _import_scan()
    extras = secrets.source_detectors(shell_env_lines=("A=1",), hostcreds_values=(("N", "v"),))

    assert [detector.identifier for detector in extras] == ["hostcreds-value", "shell-env-line"]
    selected = scan.select_detectors(["account-id"], extra=extras)
    assert [detector.identifier for detector in selected] == [
        "account-id",
        "hostcreds-value",
        "shell-env-line",
    ]


def test_a_selection_by_name_runs_the_hostcreds_detector_with_the_others() -> None:
    scan = _import_scan()
    secrets = _import_secrets()
    probe = uuid.uuid4().hex
    extras = secrets.source_detectors(
        shell_env_lines=(), hostcreds_values=(("ZAI_API_KEY", probe),)
    )
    lines = [(1, _sample_sso_portal_url()), (2, f"token={probe}")]

    findings = scan.scan_lines(lines, scan.select_detectors(["sso-portal-url"], extra=extras))

    assert [(finding.line_number, finding.detector_id) for finding in findings] == [
        (1, "sso-portal-url"),
        (2, "hostcreds-value"),
    ]


def test_source_detectors_reject_a_blank_shell_env_line() -> None:
    """A blank `shell_env_lines` entry would equal every blank scanned line, turning the
    detector into a permanent denial; it is refused naming the field and the index."""
    secrets = _import_secrets()

    with pytest.raises(_import_scan().SecretScanError, match="shell_env_lines") as exc_info:
        secrets.source_detectors(shell_env_lines=("VALID=1", "   "), hostcreds_values=())

    assert "index 1" in str(exc_info.value).lower()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        pytest.param("", "a-resolved-value", id="empty-name"),
        pytest.param("   ", "a-resolved-value", id="whitespace-name"),
        pytest.param("SOME_NAME", "", id="empty-value"),
        pytest.param("SOME_NAME", " \t ", id="whitespace-value"),
    ],
)
def test_source_detectors_reject_blank_hostcreds_entries(name: str, value: str) -> None:
    """A blank value would be a substring of nearly every scanned line and a blank name
    could not name the credential a finding reports; both are refused naming the field
    and the index."""
    secrets = _import_secrets()

    with pytest.raises(_import_scan().SecretScanError, match="hostcreds_values") as exc_info:
        secrets.source_detectors(shell_env_lines=(), hostcreds_values=((name, value),))

    assert "index 0" in str(exc_info.value).lower()


def test_source_detectors_require_shell_env_lines_explicitly() -> None:
    """Omitting `shell_env_lines` is a TypeError, not a silent default."""
    secrets = _import_secrets()
    kwargs: dict[str, tuple[tuple[str, str], ...]] = {"hostcreds_values": ()}

    with pytest.raises(TypeError, match="shell_env_lines"):
        secrets.source_detectors(**kwargs)


def test_source_detectors_require_hostcreds_values_explicitly() -> None:
    """Omitting `hostcreds_values` is a TypeError, not a silent default."""
    secrets = _import_secrets()
    kwargs: dict[str, tuple[str, ...]] = {"shell_env_lines": ()}

    with pytest.raises(TypeError, match="hostcreds_values"):
        secrets.source_detectors(**kwargs)


def test_scan_lines_end_to_end_multiple_detectors_and_lines() -> None:
    """Several lines and detector kinds, scanned in one call."""
    hostcreds_name = "SOME_HOSTCREDS_CRED"
    hostcreds_probe = uuid.uuid4().hex
    shell_env_line = f"SOME_VAR=example-{uuid.uuid4().hex}"
    lines = [
        (1, _sample_sso_portal_url()),
        (2, "nothing interesting here"),
        (3, shell_env_line),
        (4, f"token = {hostcreds_probe}"),
    ]

    findings = _scan_lines(
        lines,
        shell_env_lines=(shell_env_line,),
        hostcreds_values=((hostcreds_name, hostcreds_probe),),
    )

    by_line = {finding.line_number: finding.detector_id for finding in findings}
    assert by_line[1] == "sso-portal-url"
    assert 2 not in by_line
    assert by_line[3] == "shell-env-line"
    assert by_line[4] == "hostcreds-value"
    assert len(findings) == 3


def _own_source_lines(path: Path) -> list[tuple[int, str]]:
    """`path`'s source text, numbered like `scan_lines` expects."""
    return list(enumerate(path.read_text(encoding="utf-8").splitlines(), start=1))


@pytest.mark.parametrize("path", [Path(__file__).resolve(), _secrets_module_path()])
def test_own_source_yields_no_findings_from_the_scanner_it_tests(path: Path) -> None:
    """This file's and the module's own committed bytes must not trip the very scanner they
    use. Every positive sample here is composed at run time, so no physical line matches."""
    assert _scan_lines(_own_source_lines(path)) == ()


def _imported_top_level_modules(tree: ast.Module) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    return modules


def _defined_or_referenced_identifiers(tree: ast.Module) -> set[str]:
    """Every name a bypass mechanism would need: a parameter, an attribute, or a constant.

    Walking the AST instead of grepping raw text means this only inspects actual code identifiers,
    never docstring prose that legitimately describes the absence of these mechanisms in English.
    """
    identifiers: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            identifiers.add(node.id)
        elif isinstance(node, ast.arg):
            identifiers.add(node.arg)
        elif isinstance(node, ast.Attribute):
            identifiers.add(node.attr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            identifiers.add(node.name)
    return identifiers


def test_module_source_has_no_allowlist_or_bypass_mechanism() -> None:
    """No allowlist, inline marker or environment variable disables a detector."""
    tree = ast.parse(_secrets_module_path().read_text(encoding="utf-8"))

    assert "os" not in _imported_top_level_modules(tree)

    forbidden_substrings = ("allowlist", "allow_list", "ignorelist", "ignore_list", "suppress")
    offending = {
        identifier
        for identifier in _defined_or_referenced_identifiers(tree)
        if any(bad in identifier.lower() for bad in forbidden_substrings)
    }
    assert offending == set()


def test_run_staged_scan_reports_clean_when_shell_env_example_edit_is_staged(
    tmp_path: Path,
) -> None:
    """AC-TEST-001: staging a shell.env.example edit, with shell.env seeded from the
    template's own content (the documented `cp shell.env.example shell.env`
    workflow), reports no findings for every line the edit does not touch.

    Uses this repository's own `shell.env.example` (`_real_shell_env_example_text`)
    instead of a synthetic all-comment/all-empty-assignment fixture (E2-F1-S1-T4
    review round 4, test_review FAIL): a synthetic fixture built only from
    placeholder-shaped lines cannot observe a false positive on a concrete-default
    line such as `export DEFAULT_GIT_BRANCH='main'` or `unset GIT_EDITOR`, which the
    real template ships and which the reported defect (AC-CODE-001, "87
    false-positive findings") was measured against.

    Also pins `shell_env_excluded_line_count` and the rendered
    "(N template lines excluded)" text (E2-F1-S1-T4 security review round 4 LOW,
    test_review FAIL): every one of the template's non-blank lines is untouched by
    the trivial staged edit below, so all of them, and none besides, must be
    excluded."""
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    init_repo(root)
    template = _real_shell_env_example_text()
    template_line_count = len([line for line in template.splitlines() if line.strip()])
    commit_text(root, "shell.env.example", template, "add shell.env.example")
    (root / "shell.env").write_text(template, encoding="utf-8")
    stage_text(root, "shell.env.example", template + "# a trivial, unrelated template edit\n")

    report = secrets.run_staged_scan(root)

    assert report.findings == ()
    assert report.shell_env_excluded_line_count == template_line_count
    assert f"({template_line_count} template lines excluded)" in secrets.render_lint_report(report)


def test_run_staged_scan_still_denies_a_shell_env_value_absent_from_the_template(
    tmp_path: Path,
) -> None:
    """AC-TEST-001 negative case: a value a developer actually typed into shell.env,
    that does not trace back to a line shared between shell.env.example's index and
    HEAD versions, is still caught when that same value leaks into staged content
    elsewhere."""
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "shell.env.example", "AWS_PROFILE=\n", "add shell.env.example")
    filled_in = f"AWS_PROFILE=prod-{uuid.uuid4().hex}"
    (root / "shell.env").write_text(filled_in + "\n", encoding="utf-8")
    stage_text(root, "src/leaked.py", filled_in + "\n")

    report = secrets.run_staged_scan(root)

    assert len(report.findings) == 1
    assert report.findings[0].path == "src/leaked.py"
    assert report.findings[0].finding.detector_id == "shell-env-line"


def test_shell_env_example_lines_raises_when_git_is_not_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`shell_env_example_lines` reads tracked content through git; a missing git
    binary must surface as SecretScanError, never as an empty (zero-exclusion)
    result standing in for it."""
    secrets = _import_secrets()
    _monkeypatch_subprocess_run_raises(monkeypatch, FileNotFoundError())

    with pytest.raises(_import_scan().SecretScanError, match="git is not installed"):
        secrets.shell_env_example_lines(tmp_path)


def test_shell_env_example_lines_raises_on_non_utf8_staged_content(tmp_path: Path) -> None:
    """A staged `shell.env.example` blob that is not valid UTF-8 fails the scan instead
    of silently narrowing the exclusion set to zero lines."""
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    init_repo(root)
    stage_bytes(root, "shell.env.example", b"\xff\xfe\x00not-utf8")

    with pytest.raises(_import_scan().SecretScanError, match="not valid UTF-8"):
        secrets.shell_env_example_lines(root)


def test_shell_env_example_lines_raises_on_a_genuine_git_failure_not_a_missing_path(
    tmp_path: Path,
) -> None:
    """Review round 2 regression (E2-F1-S1-T4): a genuine git failure -- `root` is not a
    git work tree at all -- must not be conflated with "shell.env.example is tracked
    nowhere". The latter is a legitimate empty exclusion set (a fresh repo, or one that
    never added shell.env.example); the former is a condition this scanner's own
    docstring says must never be silently swallowed as an empty result standing in for
    an error."""
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    # Deliberately never init_repo(root): there is no `.git` here at all, so every git
    # invocation against `root` fails the same way `staged_paths` fails against a
    # non-work-tree root, not the way a legitimately untracked path fails.

    with pytest.raises(_import_scan().SecretScanError, match="cannot determine whether"):
        secrets.shell_env_example_lines(root)


def test_committed_text_raises_when_git_show_fails_after_rev_parse_confirms_existence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A TOCTOU race between the `rev-parse --verify` existence probe and the `git
    show` read -- the object existed when probed, but `git show` still fails -- must
    raise `SecretScanError`, never fall through as though the path were untracked."""
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "shell.env.example", "AWS_PROFILE=\n", "add shell.env.example")
    real_run = subprocess.run

    def _fake_run(
        cmd: list[str],
        *,
        input: bytes | None = None,
        capture_output: bool = True,
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        if "show" in cmd:
            raise subprocess.CalledProcessError(
                128, cmd, output=b"", stderr=b"synthetic show failure"
            )
        return real_run(cmd, input=input, capture_output=capture_output, check=check)

    monkeypatch.setattr(subprocess, "run", _fake_run)

    with pytest.raises(_import_scan().SecretScanError, match="cannot read tracked content"):
        secrets.shell_env_example_lines(root)


def test_run_staged_scan_ignores_a_worktree_only_shell_env_example_edit(
    tmp_path: Path,
) -> None:
    """Review-round-1 regression (E2-F1-S1-T4): the exclusion set built by
    shell_env_example_lines must trace back to tracked (index or HEAD) content
    only. A line pasted into the developer's uncommitted, unstaged working copy of
    shell.env.example has no footprint in the commit this scan is about to allow,
    so it must not widen the exclusion set and silently blind the shell-env-line
    detector for the same value leaking into staged content elsewhere."""
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "shell.env.example", "AWS_PROFILE=\n", "add shell.env.example")
    leaked = f"MY_API_KEY=super-real-value-{uuid.uuid4().hex}"
    (root / "shell.env").write_text(f"AWS_PROFILE=\n{leaked}\n", encoding="utf-8")
    # Worktree-only edit: written directly, never `git add`-ed or committed.
    (root / "shell.env.example").write_text(f"AWS_PROFILE=\n{leaked}\n", encoding="utf-8")
    stage_text(root, "src/leaked.py", leaked + "\n")

    report = secrets.run_staged_scan(root)

    assert len(report.findings) == 1
    assert report.findings[0].path == "src/leaked.py"
    assert report.findings[0].finding.detector_id == "shell-env-line"


def test_run_staged_scan_still_flags_a_leak_staged_into_shell_env_example_itself(
    tmp_path: Path,
) -> None:
    """HIGH security regression (E2-F1-S1-T4 security review round 4): the previous
    test proves a *worktree-only* template edit cannot widen the exclusion set, but
    that test passes even when the exclusion set is built from every tracked
    shell.env.example line, because the edit is never staged there. This test
    poisons the template the same way but `git add`-s it, so the poisoned line IS
    tracked (index-resolved) content -- the scenario the worktree-only test cannot
    reach. A developer copies their filled-in shell.env over shell.env.example and
    stages it, and the same real value also leaks into src/leaked.py; both staged
    occurrences of that value must still be reported, because the poisoned line has
    no counterpart in HEAD (it was never committed before this staged edit), so the
    HEAD-and-index intersection this unit's fix builds the exclusion set from can
    never contain it, regardless of what it looks like."""
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "shell.env.example", "AWS_PROFILE=\n", "add shell.env.example")
    leaked = f"DB_PASSWORD=really-secret-{uuid.uuid4().hex}"
    (root / "shell.env").write_text(f"AWS_PROFILE=\n{leaked}\n", encoding="utf-8")
    # Poisoned template, staged (not worktree-only): the developer's shell.env
    # content copied verbatim over shell.env.example and `git add`-ed.
    stage_text(root, "shell.env.example", f"AWS_PROFILE=\n{leaked}\n")
    stage_text(root, "src/leaked.py", leaked + "\n")

    report = secrets.run_staged_scan(root)

    assert {(finding.path, finding.finding.detector_id) for finding in report.findings} == {
        ("shell.env.example", "shell-env-line"),
        ("src/leaked.py", "shell-env-line"),
    }


class _QueuedRunner:
    """A `hostcreds.Runner` double answering from a queue; spawns nothing.

    The hermetic stand-in for `hostcreds.subprocess_runner`, twin of
    `tests/test_hostcreds.py`'s `_FakeRunner` (kept local rather than
    shared because `tests/gitfixtures.py` is outside this unit's files):
    every hostcreds resolution in this file goes through it, so no test
    touches the real keychain, the real git credential store, aws or any
    network.
    """

    def __init__(self, *results: subprocess.CompletedProcess[str]) -> None:
        self._results = list(results)
        self.calls: list[tuple[tuple[str, ...], str | None]] = []

    def __call__(self, argv: Sequence[str], stdin: str | None) -> subprocess.CompletedProcess[str]:
        self.calls.append((tuple(argv), stdin))
        assert self._results, "_QueuedRunner was invoked with no queued response"
        return self._results.pop(0)


def _runner_ok(stdout: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


def _runner_failed(stderr: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr=stderr)


def _write_hostcreds_manifest(root: Path, payload: str) -> None:
    """Write `payload` as `root`'s hostcreds manifest, at the path hostcreds spells.

    Uses `hostcreds.manifest_path` rather than a hard-coded filename so the
    manifest location stays declared in exactly one place, the same way the
    loader under test resolves it.
    """
    hostcreds = importlib.import_module("devcontainer_config.hostcreds")
    path = hostcreds.manifest_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload, encoding="utf-8")


def test_hostcreds_values_with_no_manifest_resolves_nothing(tmp_path: Path) -> None:
    """An absent manifest is the fresh-clone state: no values, nothing unavailable,
    and the runner is never handed a command at all."""
    secrets = _import_secrets()
    runner = _QueuedRunner()  # empty queue: any invocation fails the assertion inside

    source = secrets.hostcreds_values(tmp_path, runner)

    assert source.values == ()
    assert source.unavailable_names == ()
    assert source.manifest_present is False
    assert runner.calls == []


def test_hostcreds_values_with_an_empty_manifest_present_resolves_nothing(
    tmp_path: Path,
) -> None:
    """An explicitly empty manifest is present but holds no credentials, distinct
    from no manifest at all."""
    secrets = _import_secrets()
    _write_hostcreds_manifest(tmp_path, "{}")
    runner = _QueuedRunner()

    source = secrets.hostcreds_values(tmp_path, runner)

    assert source.values == ()
    assert source.unavailable_names == ()
    assert source.manifest_present is True
    assert runner.calls == []


def test_hostcreds_values_resolves_each_manifest_spec_through_the_runner(
    tmp_path: Path,
) -> None:
    """Each spec resolves exactly once, in manifest order, under the injected runner."""
    secrets = _import_secrets()
    first_value, second_value = uuid.uuid4().hex, uuid.uuid4().hex
    _write_hostcreds_manifest(
        tmp_path,
        json.dumps({"ZAI_API_KEY": {"source": "keychain"}, "GH_TOKEN": {"source": "keychain"}}),
    )
    runner = _QueuedRunner(_runner_ok(first_value + "\n"), _runner_ok(second_value + "\n"))

    source = secrets.hostcreds_values(tmp_path, runner)

    assert source.values == (("ZAI_API_KEY", first_value), ("GH_TOKEN", second_value))
    assert source.unavailable_names == ()
    assert source.manifest_present is True
    assert len(runner.calls) == 2


def test_hostcreds_values_skips_a_failed_resolution_and_records_its_name(
    tmp_path: Path,
) -> None:
    """A ResolutionError skips exactly that credential -- a scan's availability must
    not depend on live credentials -- while the resolved siblings still load, and the
    skipped name is recorded so the report can show the gap."""
    secrets = _import_secrets()
    probe = uuid.uuid4().hex
    payload = json.dumps(
        {"ZAI_API_KEY": {"source": "keychain"}, "LEGACY_TOKEN": {"source": "keychain"}}
    )
    _write_hostcreds_manifest(tmp_path, payload)
    runner = _QueuedRunner(_runner_ok(probe + "\n"), _runner_failed("synthetic: no such item\n"))

    source = secrets.hostcreds_values(tmp_path, runner)

    assert source.values == (("ZAI_API_KEY", probe),)
    assert source.unavailable_names == ("LEGACY_TOKEN",)
    assert source.manifest_present is True


def test_hostcreds_values_treats_a_whitespace_only_resolution_as_unavailable(
    tmp_path: Path,
) -> None:
    """A resolution that succeeds but yields a whitespace-only value is skipped and
    named unavailable, the same policy as a ResolutionError: `source_detectors` rejects
    a blank value outright with a `SecretScanError`, and its remedy (remove the entry)
    is an action no caller of this loader can take, so the loader never hands one over
    and the scan proceeds with the resolved sibling."""
    secrets = _import_secrets()
    probe = uuid.uuid4().hex
    payload = json.dumps(
        {"ZAI_API_KEY": {"source": "keychain"}, "BLANK_TOKEN": {"source": "keychain"}}
    )
    _write_hostcreds_manifest(tmp_path, payload)
    runner = _QueuedRunner(_runner_ok(probe + "\n"), _runner_ok(" \n"))

    source = secrets.hostcreds_values(tmp_path, runner)

    assert source.values == (("ZAI_API_KEY", probe),)
    assert source.unavailable_names == ("BLANK_TOKEN",)
    assert source.manifest_present is True


def test_hostcreds_values_fails_fast_on_a_manifest_that_cannot_be_loaded(
    tmp_path: Path,
) -> None:
    """A manifest that exists but cannot be parsed fails the scan rather than
    silently narrowing it to zero hostcreds values."""
    secrets = _import_secrets()
    _write_hostcreds_manifest(tmp_path, "{ not json")

    with pytest.raises(_import_scan().SecretScanError, match="cannot load the hostcreds manifest"):
        secrets.hostcreds_values(tmp_path, _QueuedRunner())


def test_run_staged_scan_still_flags_a_leak_staged_as_a_comment_into_shell_env_example(
    tmp_path: Path,
) -> None:
    """Finding B (E2-F1-S1-T4 review round 4, code_review HIGH): the placeholder-shape
    design's comment branch treated ANY line starting with `#` as excludable, so a
    real, filled-in value staged into shell.env.example as a commented-out
    assignment -- a shape this repository's own template already ships (`#
    export REMOTE_INSTANCE_ID=...`) -- silently blinded the shell-env-line detector
    for that same value leaking anywhere else in the same commit. The
    HEAD-and-index intersection rule closes this regardless of shape: the poisoned
    line was never committed before this staged edit, so it can never appear in
    both HEAD and the index, comment or not."""
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "shell.env.example", "AWS_PROFILE=\n", "add shell.env.example")
    leaked_comment = f"# export DB_PASSWORD='really-secret-{uuid.uuid4().hex}'"
    (root / "shell.env").write_text(f"AWS_PROFILE=\n{leaked_comment}\n", encoding="utf-8")
    # Poisoned template, staged as a comment (not an assignment): the developer's
    # shell.env content copied verbatim, `#`-prefix included, and `git add`-ed.
    stage_text(root, "shell.env.example", f"AWS_PROFILE=\n{leaked_comment}\n")
    stage_text(root, "src/leaked.py", leaked_comment + "\n")

    report = secrets.run_staged_scan(root)

    assert {(finding.path, finding.finding.detector_id) for finding in report.findings} == {
        ("shell.env.example", "shell-env-line"),
        ("src/leaked.py", "shell-env-line"),
    }


def _lint_report(**fields: object) -> object:
    """A `LintReport` for one finding, with every hostcreds field overridable by `fields`."""
    secrets = _import_secrets()
    scan = _import_scan()
    finding = scan.Finding(
        detector_id="shell-env-line",
        description="shell.env line",
        line_number=4,
        matched_text="X" * 20,
        printable=False,
        safe_prefix_len=4,
    )
    arguments: dict[str, object] = {
        "staged_path_count": 2,
        "findings": (scan.StagedFinding(path="src/a.py", finding=finding),),
        "shell_env_line_count": 3,
        "shell_env_excluded_line_count": 1,
        "hostcreds_value_count": 1,
        "hostcreds_unavailable_names": (),
        "hostcreds_manifest_present": True,
    }
    arguments.update(fields)
    return secrets.LintReport(**arguments)


def test_render_lint_report_is_the_kits_report_with_this_repositorys_two_lines() -> None:
    """The output of `make lint-secrets`: the kit's counts, then the `shell.env` and hostcreds
    lines, then every finding redacted."""
    secrets = _import_secrets()

    rendered = secrets.render_lint_report(_lint_report())

    assert rendered.splitlines() == [
        "[LINT] secrets in staged content",
        "  staged paths scanned: 2",
        "  shell.env lines: 3 (1 template lines excluded)",
        "  hostcreds values: 1",
        "src/a.py:4: shell.env line: XXXX... (16 chars withheld)",
    ]


@pytest.mark.parametrize(
    ("fields", "line"),
    [
        pytest.param(
            {"hostcreds_manifest_present": False, "hostcreds_value_count": 0},
            "  hostcreds values: 0 (no manifest)",
            id="no-manifest",
        ),
        pytest.param(
            {"hostcreds_unavailable_names": ("LEGACY", "OTHER")},
            "  hostcreds values: 1 (2 unavailable: LEGACY, OTHER)",
            id="some-unavailable",
        ),
    ],
)
def test_the_hostcreds_line_tells_the_three_states_apart(
    fields: dict[str, object], line: str
) -> None:
    secrets = _import_secrets()

    assert line in secrets.render_lint_report(_lint_report(**fields)).splitlines()


def test_render_range_report_is_the_kits_report_with_the_hostcreds_line() -> None:
    secrets = _import_secrets()
    report = secrets.RangeReport(
        revision_range="a..b",
        range_base="a",
        commit_count=1,
        findings=(),
        full_history=False,
        hostcreds_value_count=0,
        hostcreds_unavailable_names=(),
        hostcreds_manifest_present=False,
    )

    assert secrets.render_range_report(report).splitlines() == [
        "[LINT] secrets in pushed range a..b",
        "  commits scanned: 1",
        "  hostcreds values: 0 (no manifest)",
    ]


def test_scan_range_flags_a_shell_env_line_added_in_history(tmp_path: Path) -> None:
    """The `shell.env` lines reach a range scan as an extra detector, so a value a developer
    typed into `shell.env` is still found after it was committed and removed."""
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    init_repo(root)
    leaked = f"MY_API_KEY=really-secret-{uuid.uuid4().hex}"
    (root / "shell.env").write_text(f"{leaked}\n", encoding="utf-8")
    base = commit_text(root, "README.md", "base\n", "base")
    adding = commit_text(root, "src/leaked.py", f"{leaked}\n", "add the value")
    tip = commit_text(root, "src/leaked.py", "removed\n", "remove the value")

    report = secrets.scan_range(root, f"{base}..{tip}")

    assert [(item.commit, item.path, item.finding.detector_id) for item in report.findings] == [
        (adding, "src/leaked.py", "shell-env-line")
    ]
    assert report.commit_count == 2
    assert report.revision_range == f"{base}..{tip}"
    assert report.range_base == base
    assert report.hostcreds_manifest_present is False


def test_scan_range_flags_a_hostcreds_value_and_never_prints_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    init_repo(root)
    probe = uuid.uuid4().hex
    _write_hostcreds_manifest(root, json.dumps({"ZAI_API_KEY": {"source": "keychain"}}))
    monkeypatch.setattr(
        "devcontainer_config.hostcreds.subprocess_runner", _QueuedRunner(_runner_ok(probe + "\n"))
    )
    base = commit_text(root, "README.md", "base\n", "base")
    adding = commit_text(root, "src/leaked.py", f"token = {probe}\n", "add the value")

    report = secrets.scan_range(root, f"{base}..{adding}")

    assert [(item.commit, item.finding.detector_id) for item in report.findings] == [
        (adding, "hostcreds-value")
    ]
    assert report.hostcreds_value_count == 1
    assert report.hostcreds_unavailable_names == ()
    assert report.hostcreds_manifest_present is True
    assert probe not in secrets.render_range_report(report)


def test_scan_range_refuses_a_malformed_range_with_the_kits_error(tmp_path: Path) -> None:
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    init_repo(root)

    with pytest.raises(_import_scan().SecretScanError, match="malformed"):
        secrets.scan_range(root, "not-a-range")


def _unreadable_shell_env(root: Path) -> Path:
    """A `shell.env` that exists and cannot be opened, so loading it raises."""
    path = root / "shell.env"
    path.write_text("MY_KEY=value\n", encoding="utf-8")
    path.chmod(0)
    return path


@pytest.mark.parametrize(
    ("revision_range", "message"),
    [
        pytest.param("not-a-range", "malformed", id="malformed"),
        pytest.param(f"{uuid.uuid4().hex}..HEAD", "cannot resolve range", id="unresolvable"),
    ],
)
def test_scan_range_checks_the_range_before_it_reads_shell_env_or_resolves_hostcreds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revision_range: str, message: str
) -> None:
    """A bad range is the first error, whatever else is wrong with the sources."""
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "README.md", "base\n", "base")
    _write_hostcreds_manifest(root, json.dumps({"ZAI_API_KEY": {"source": "keychain"}}))
    shell_env = _unreadable_shell_env(root)

    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("hostcreds must not be resolved before the range is checked")

    monkeypatch.setattr("devcontainer_config.hostcreds.subprocess_runner", forbidden)
    try:
        with pytest.raises(_import_scan().SecretScanError, match=message) as exc_info:
            secrets.scan_range(root, revision_range)
    finally:
        shell_env.chmod(0o600)

    assert "shell.env" not in str(exc_info.value)


def test_scan_range_still_reports_an_unreadable_shell_env_for_a_good_range(
    tmp_path: Path,
) -> None:
    """The reorder moves the range check first; it does not skip the sources after it."""
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    init_repo(root)
    base = commit_text(root, "README.md", "base\n", "base")
    tip = commit_text(root, "README.md", "next\n", "next")
    shell_env = _unreadable_shell_env(root)

    try:
        with pytest.raises(_import_scan().SecretScanError, match="cannot read"):
            secrets.scan_range(root, f"{base}..{tip}")
    finally:
        shell_env.chmod(0o600)


def test_run_staged_scan_checks_the_work_tree_before_it_reads_shell_env(tmp_path: Path) -> None:
    """Outside a repository the first error is that, not an unreadable `shell.env`."""
    secrets = _import_secrets()
    root = generated_root(tmp_path)
    shell_env = _unreadable_shell_env(root)

    try:
        with pytest.raises(_import_scan().SecretScanError, match="not a git work tree"):
            secrets.run_staged_scan(root)
    finally:
        shell_env.chmod(0o600)


def test_the_staged_scan_report_is_a_kit_staged_scan(tmp_path: Path) -> None:
    """`LintReport` extends the kit's staged result, so the kit renders it unchanged."""
    secrets = _import_secrets()
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    stage_text(root, "README.md", "nothing sensitive here\n")

    report = secrets.run_staged_scan(root)

    assert isinstance(report, scan.StagedScan)
    assert report.staged_path_count == 1
    assert report.hostcreds_manifest_present is False
