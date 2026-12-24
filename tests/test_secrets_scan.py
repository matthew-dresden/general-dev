"""Tests for gd_kit.secrets_scan: the Scanner suite for the kit's generic detectors.

The kit ships eleven pattern detectors (AWS access key ids and secret assignments,
private key blocks, GitHub tokens, Slack tokens, Anthropic and OpenRouter API keys,
bearer tokens, SSO portal URLs, twelve-digit account ids and EC2 instance ids). A caller
selects among them by name, adds detectors of its own, and scans lines, the git index,
or a commit range with the resulting set. There is no ignore list and no inline
suppression, and a credential-bearing finding is always rendered redacted.

The `gd_kit` import is deferred into function bodies (via `_import_scan`) instead of
done once at module scope, and the case table at `tests/data/secret_scanner_cases.json`
is loaded with plain `json.loads` that never imports `gd_kit`. Both choices exist for
the same reason documented in `tests/test_repo.py`: the TDD RED gate stashes this unit's
production-source files and re-runs a single named test node, and a module-level `from
gd_kit.secrets_scan import ...` would fail collection for the whole file (pytest exit 2,
no test outcome recorded) instead of failing the one test for the real reason.

Positive samples are never stored pre-assembled in the case table. Each case holds a
`positive_prefix` (a literal string, or `null` meaning "pull every candidate from
`gd_kit.secrets_scan.SAMPLE_PREFIXES`") and a `positive_suffix`; only the tests that
reuse `_POSITIVE_CASES` concatenate them, at run time, in memory. Storing the
concatenated result as a single JSON literal would itself be a credential-shaped string
this very scanner would flag the next time it ran over this repository.
"""

from __future__ import annotations

import ast
import importlib
import json
import re
import socket
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from gitfixtures import commit_text, generated_root, init_repo, stage_bytes, stage_text


def _import_scan() -> ModuleType:
    """Import gd_kit.secrets_scan from inside a function body.

    See the module docstring for why this is not a module-level import.
    """
    return importlib.import_module("gd_kit.secrets_scan")


def _module_path() -> Path:
    return (
        Path(__file__).resolve().parents[1]
        / "packages/gd-kit/src/gd_kit/secrets_scan.py"
    )


def _load_cases() -> tuple[dict[str, object], ...]:
    path = Path(__file__).resolve().parent / "data" / "secret_scanner_cases.json"
    return tuple(json.loads(path.read_text(encoding="utf-8")))


_CASES: tuple[dict[str, object], ...] = _load_cases()


def _sample_prefixes_for(detector_id: str) -> tuple[str, ...]:
    """The registry-declared prefixes for `detector_id`, read when the case table is
    expanded."""
    prefixes: tuple[str, ...] = _import_scan().SAMPLE_PREFIXES[detector_id]
    return prefixes


def _positive_cases() -> tuple[tuple[dict[str, object], str], ...]:
    pairs: list[tuple[dict[str, object], str]] = []
    for case in _CASES:
        literal_prefix = case["positive_prefix"]
        prefixes = (
            _sample_prefixes_for(str(case["detector_id"]))
            if literal_prefix is None
            else (str(literal_prefix),)
        )
        pairs.extend((case, prefix) for prefix in prefixes)
    return tuple(pairs)


_POSITIVE_CASES: tuple[tuple[dict[str, object], str], ...] = _positive_cases()
_POSITIVE_CASE_IDS: list[str] = [
    f"{case['detector_id']}:{prefix}" for case, prefix in _POSITIVE_CASES
]
_NEGATIVE_CASE_IDS: list[str] = [str(case["detector_id"]) for case in _CASES]


def _composed_sample(case: dict[str, object], prefix: str) -> str:
    return f"{prefix}{case['positive_suffix']}"


def _sample_sso_portal_url() -> str:
    """A sso-portal-url-shaped sample, composed at run time (never stored assembled)."""
    return f"https://{uuid.uuid4().hex}.awsapps.com/start"


def _sample_account_id() -> str:
    """A twelve-digit account-id-shaped sample, composed at run time (never stored
    assembled)."""
    return str(uuid.uuid4().int)[:12]


@dataclass(frozen=True)
class _ContainsDetector:
    """A caller-supplied detector: matches a line that holds `needle`, reports the
    needle."""

    identifier: str
    description: str
    printable: bool
    safe_prefix_len: int
    needle: str

    def find(self, line: str) -> str | None:
        return self.needle if self.needle in line else None


def _contains(
    needle: str, *, identifier: str = "contains-needle", printable: bool = False
) -> _ContainsDetector:
    return _ContainsDetector(
        identifier=identifier,
        description=f"a line holding {identifier}",
        printable=printable,
        safe_prefix_len=2,
        needle=needle,
    )


# ---------------------------------------------------------------------------
# the case table: every generic detector
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case,prefix", _POSITIVE_CASES, ids=_POSITIVE_CASE_IDS)
def test_positive_sample_yields_one_finding(
    case: dict[str, object], prefix: str
) -> None:
    scan = _import_scan()
    sample = _composed_sample(case, prefix)

    findings = scan.scan_lines([(1, sample)], scan.select_detectors())

    assert len(findings) == 1
    assert findings[0].detector_id == case["detector_id"]
    assert findings[0].line_number == 1
    assert findings[0].printable == case["printable"]
    assert findings[0].description == case["description"]


@pytest.mark.parametrize("case", _CASES, ids=_NEGATIVE_CASE_IDS)
def test_negative_lookalike_yields_no_findings(case: dict[str, object]) -> None:
    scan = _import_scan()

    assert (
        scan.scan_lines([(1, str(case["negative_sample"]))], scan.select_detectors())
        == ()
    )


@pytest.mark.parametrize("case", _CASES, ids=_NEGATIVE_CASE_IDS)
def test_detector_description_matches_case_table(case: dict[str, object]) -> None:
    detector = _import_scan().GENERIC_DETECTORS_BY_ID[str(case["detector_id"])]

    assert detector.description == case["description"]
    assert detector.printable == case["printable"]


def test_the_generic_detectors_are_exactly_the_case_tables_detectors() -> None:
    scan = _import_scan()

    assert {detector.identifier for detector in scan.GENERIC_DETECTORS} == {
        str(case["detector_id"]) for case in _CASES
    }
    assert len(scan.GENERIC_DETECTORS) == len(_CASES)


@pytest.mark.parametrize("case,prefix", _POSITIVE_CASES, ids=_POSITIVE_CASE_IDS)
def test_render_finding_never_contains_the_full_composed_sample(
    case: dict[str, object], prefix: str
) -> None:
    scan = _import_scan()
    sample = _composed_sample(case, prefix)
    finding = scan.scan_lines([(1, sample)], scan.select_detectors())[0]

    rendered = scan.render_finding(finding)

    if case["printable"]:
        assert rendered == finding.matched_text
    else:
        assert sample not in rendered
        assert finding.matched_text not in rendered
        assert rendered.endswith(
            f"... ({len(finding.matched_text) - finding.safe_prefix_len} chars "
            "withheld)"
        )


# ---------------------------------------------------------------------------
# selection by name, and extra detectors
# ---------------------------------------------------------------------------


def test_with_no_names_every_generic_detector_runs_in_registry_order() -> None:
    scan = _import_scan()

    assert scan.select_detectors() == scan.GENERIC_DETECTORS


def test_names_select_only_those_detectors_in_registry_order_each_once() -> None:
    scan = _import_scan()
    registry = [detector.identifier for detector in scan.GENERIC_DETECTORS]
    wanted = [registry[4], registry[1], registry[4]]

    selected = scan.select_detectors(wanted)

    assert [detector.identifier for detector in selected] == [registry[1], registry[4]]


def test_a_selected_subset_scans_with_that_subset_only() -> None:
    scan = _import_scan()
    lines = [(1, _sample_sso_portal_url()), (2, _sample_account_id())]

    findings = scan.scan_lines(lines, scan.select_detectors(["sso-portal-url"]))

    assert [(finding.detector_id, finding.line_number) for finding in findings] == [
        ("sso-portal-url", 1)
    ]


def test_an_unknown_name_is_refused_with_every_known_name_listed() -> None:
    scan = _import_scan()

    with pytest.raises(scan.SecretScanError, match="unknown-detector-id") as exc_info:
        scan.select_detectors(["account-id", "unknown-detector-id"])

    for identifier in scan.GENERIC_DETECTORS_BY_ID:
        assert identifier in str(exc_info.value)


def test_selecting_nothing_is_refused_rather_than_scanning_clean() -> None:
    scan = _import_scan()

    with pytest.raises(scan.SecretScanError, match="no detector"):
        scan.select_detectors([])


def _scan_with(entry_point: str, detectors: object, tmp_path: Path) -> object:
    """Run one scan entry point over content that holds a credential, with `detectors`
    as given."""
    scan = _import_scan()
    sample = _credential_sample()
    if entry_point == "scan_lines":
        return scan.scan_lines([(1, sample)], detectors)
    root = generated_root(tmp_path)
    init_repo(root)
    base = commit_text(root, "a.txt", "base\n", "base")
    stage_text(root, "src/config.py", sample)
    if entry_point == "scan_staged":
        return scan.scan_staged(root, detectors)
    tip = commit_text(root, "b.txt", sample, "add a credential")
    return scan.scan_range(root, f"{base}..{tip}", detectors)


_SCAN_ENTRY_POINTS = ("scan_lines", "scan_staged", "scan_range")


@pytest.mark.parametrize("entry_point", _SCAN_ENTRY_POINTS)
@pytest.mark.parametrize(
    "empty",
    [
        pytest.param((), id="empty-tuple"),
        pytest.param(iter(()), id="exhausted-iterator"),
    ],
)
def test_a_scan_with_no_detector_is_refused_rather_than_reporting_a_clean_result(
    tmp_path: Path, entry_point: str, empty: object
) -> None:
    """A staged credential must never come back as `findings=()` because nothing looked
    for it."""
    scan = _import_scan()

    with pytest.raises(scan.SecretScanError, match="no detector") as exc_info:
        _scan_with(entry_point, empty, tmp_path)

    message = str(exc_info.value)
    assert message.startswith("ERROR:")
    assert "select_detectors" in message


def _scan_nothing(entry_point: str, detectors: object, tmp_path: Path) -> Any:
    """Run a repository scan entry point where there is nothing to scan: an empty index,
    and a range that holds no commit. Only the entry point's own guard can notice the
    empty detectors."""
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    if entry_point == "scan_staged":
        return scan.scan_staged(root, detectors)
    tip = commit_text(root, "a.txt", "base\n", "base")
    return scan.scan_range(root, f"{tip}..{tip}", detectors)


@pytest.mark.parametrize("entry_point", ["scan_staged", "scan_range"])
@pytest.mark.parametrize(
    "empty",
    [
        pytest.param((), id="empty-tuple"),
        pytest.param(iter(()), id="exhausted-iterator"),
    ],
)
def test_the_repository_scans_refuse_no_detector_even_with_nothing_to_scan(
    tmp_path: Path, entry_point: str, empty: object
) -> None:
    """The guard sits at the entry point, so it is not the line scanner that refuses
    here."""
    scan = _import_scan()

    with pytest.raises(scan.SecretScanError, match="no detector") as exc_info:
        _scan_nothing(entry_point, empty, tmp_path)

    assert str(exc_info.value).startswith("ERROR:")
    assert "select_detectors" in str(exc_info.value)


@pytest.mark.parametrize("entry_point", ["scan_staged", "scan_range"])
def test_the_repository_scans_with_a_detector_and_nothing_to_scan_are_clean(
    tmp_path: Path, entry_point: str
) -> None:
    scan = _import_scan()

    result = _scan_nothing(entry_point, scan.select_detectors(), tmp_path)

    assert result.findings == ()


def test_every_scan_entry_point_refuses_an_empty_detector_set_with_the_same_message(
    tmp_path: Path,
) -> None:
    scan = _import_scan()
    messages = set()
    for entry_point in _SCAN_ENTRY_POINTS:
        with pytest.raises(scan.SecretScanError) as exc_info:
            _scan_with(entry_point, (), tmp_path)
        messages.add(str(exc_info.value))

    assert len(messages) == 1


def test_a_scan_with_detectors_that_match_nothing_is_still_clean() -> None:
    """An empty result is only an error when it comes from an empty detector set."""
    scan = _import_scan()

    assert scan.scan_lines([(1, "nothing here")], scan.select_detectors()) == ()


def test_extra_detectors_run_after_the_generic_ones() -> None:
    scan = _import_scan()
    extra = _contains("needle")

    selected = scan.select_detectors(extra=[extra])

    assert selected == (*scan.GENERIC_DETECTORS, extra)


def test_extra_detectors_run_alone_when_no_generic_detector_is_named() -> None:
    scan = _import_scan()
    extra = _contains("needle")

    assert scan.select_detectors([], extra=[extra]) == (extra,)


def test_an_extra_detector_finds_what_it_matches_with_its_own_rendering_policy() -> (
    None
):
    scan = _import_scan()
    needle = f"needle-{uuid.uuid4().hex}"
    detectors = scan.select_detectors(["account-id"], extra=[_contains(needle)])

    findings = scan.scan_lines([(1, "nothing here"), (2, f"x = {needle}")], detectors)

    assert len(findings) == 1
    finding = findings[0]
    assert (finding.detector_id, finding.line_number) == ("contains-needle", 2)
    assert finding.description == "a line holding contains-needle"
    assert finding.matched_text == needle
    assert finding.printable is False
    assert (
        scan.render_finding(finding)
        == f"{needle[:2]}... ({len(needle) - 2} chars withheld)"
    )


def test_a_printable_extra_detector_is_rendered_in_full() -> None:
    scan = _import_scan()
    needle = f"needle-{uuid.uuid4().hex}"
    detectors = scan.select_detectors(extra=[_contains(needle, printable=True)])

    (finding,) = scan.scan_lines([(1, needle)], detectors)

    assert scan.render_finding(finding) == needle


def test_an_extra_detector_may_not_reuse_a_selected_generic_identifier() -> None:
    scan = _import_scan()
    clash = _contains("x", identifier="account-id")

    with pytest.raises(
        scan.SecretScanError, match="duplicated detector identifier 'account-id'"
    ):
        scan.select_detectors(extra=[clash])


def test_an_extra_detector_may_reuse_the_identifier_of_a_generic_one_not_selected() -> (
    None
):
    scan = _import_scan()
    reuse = _contains("x", identifier="account-id")

    selected = scan.select_detectors(["sso-portal-url"], extra=[reuse])

    assert [detector.identifier for detector in selected] == [
        "sso-portal-url",
        "account-id",
    ]


def test_two_extra_detectors_may_not_share_an_identifier() -> None:
    scan = _import_scan()

    with pytest.raises(
        scan.SecretScanError, match="duplicated detector identifier 'twin'"
    ):
        scan.select_detectors(
            extra=[_contains("a", identifier="twin"), _contains("b", identifier="twin")]
        )


def test_build_registry_rejects_duplicated_identifier_naming_both_descriptions() -> (
    None
):
    scan = _import_scan()
    first = scan.PatternDetector(
        identifier="dup-id",
        description="First description",
        printable=False,
        safe_prefix_len=4,
        pattern=re.compile("first-marker"),
    )
    second = scan.PatternDetector(
        identifier="dup-id",
        description="Second description",
        printable=False,
        safe_prefix_len=4,
        pattern=re.compile("second-marker"),
    )

    with pytest.raises(scan.SecretScanError, match="dup-id") as exc_info:
        scan.build_registry((first, second))

    assert "First description" in str(exc_info.value)
    assert "Second description" in str(exc_info.value)


def test_a_pattern_with_one_capturing_group_reports_the_group_alone() -> None:
    scan = _import_scan()
    detector = scan.PatternDetector(
        identifier="grouped",
        description="grouped",
        printable=False,
        safe_prefix_len=4,
        pattern=re.compile(r"name=(\w+)"),
    )

    assert detector.find("a name=value b") == "value"
    assert detector.find("nothing") is None


# ---------------------------------------------------------------------------
# scan_lines
# ---------------------------------------------------------------------------


def test_scan_lines_reports_findings_in_line_order_then_detector_order() -> None:
    scan = _import_scan()
    needle = uuid.uuid4().hex
    sample_url = _sample_sso_portal_url()
    detectors = scan.select_detectors(["sso-portal-url"], extra=[_contains(needle)])

    findings = scan.scan_lines(
        [(1, f"{sample_url} {needle}"), (2, "clean"), (3, needle)], detectors
    )

    assert [(finding.line_number, finding.detector_id) for finding in findings] == [
        (1, "sso-portal-url"),
        (1, "contains-needle"),
        (3, "contains-needle"),
    ]


def test_scan_lines_touches_no_file_subprocess_or_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scan = _import_scan()
    detectors = scan.select_detectors()

    def _forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("scan_lines must not perform this operation")

    monkeypatch.setattr("builtins.open", _forbidden)
    monkeypatch.setattr(subprocess, "run", _forbidden)
    monkeypatch.setattr(socket, "socket", _forbidden)

    findings = scan.scan_lines([(1, "AKIA" + "B" * 16)], detectors)

    assert len(findings) == 1


def test_own_source_yields_no_findings_from_the_scanner_it_tests() -> None:
    """This file's own committed bytes must not trip the very scanner it tests."""
    scan = _import_scan()
    source = Path(__file__).resolve().read_text(encoding="utf-8")

    findings = scan.scan_lines(
        enumerate(source.splitlines(), start=1), scan.select_detectors()
    )

    assert findings == ()


def _imported_top_level_modules(tree: ast.Module) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    return modules


def _defined_or_referenced_identifiers(tree: ast.Module) -> set[str]:
    """Every name a bypass mechanism would need: a parameter, an attribute, or a
    constant.

    Walking the AST instead of grepping raw text means this only inspects actual code
    identifiers, never docstring prose that legitimately describes the absence of these
    mechanisms in English.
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
    tree = ast.parse(_module_path().read_text(encoding="utf-8"))

    assert "os" not in _imported_top_level_modules(tree)

    forbidden_substrings = (
        "allowlist",
        "allow_list",
        "ignorelist",
        "ignore_list",
        "suppress",
    )
    offending = {
        identifier
        for identifier in _defined_or_referenced_identifiers(tree)
        if any(bad in identifier.lower() for bad in forbidden_substrings)
    }
    assert offending == set()


def _is_the_program_guard(node: ast.stmt) -> bool:
    """Whether `node` is the module's `if __name__ == "__main__":` block."""
    return (
        isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name)
        and node.test.left.id == "__name__"
    )


def _exit_sites_outside_the_program_guard(tree: ast.Module) -> list[int]:
    """Line numbers of every way to end the process, other than in the program guard.

    A call to `exit`, `quit`, `_exit` or any `.exit` attribute, and a `raise
    SystemExit`. The scanner is a library first: only the command's own guard may end
    the process, so a function that is called by another program raises
    `SecretScanError` and never exits.
    """
    exit_names = {"exit", "quit", "_exit"}
    lines: list[int] = []
    for statement in tree.body:
        if _is_the_program_guard(statement):
            continue
        for node in ast.walk(statement):
            if isinstance(node, ast.Call):
                function = node.func
                if isinstance(function, ast.Attribute) and function.attr in exit_names:
                    lines.append(node.lineno)
                elif isinstance(function, ast.Name) and function.id in exit_names:
                    lines.append(node.lineno)
            elif isinstance(node, ast.Raise) and node.exc is not None:
                raised = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
                if isinstance(raised, ast.Name) and raised.id == "SystemExit":
                    lines.append(node.lineno)
    return lines


def test_module_exits_the_process_only_from_its_program_guard() -> None:
    tree = ast.parse(_module_path().read_text(encoding="utf-8"))

    assert _exit_sites_outside_the_program_guard(tree) == []
    guards = [statement for statement in tree.body if _is_the_program_guard(statement)]
    assert len(guards) == 1
    assert any(
        isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)
        for node in ast.walk(guards[0])
    )


def test_the_exit_check_sees_an_exit_outside_the_guard() -> None:
    """The check above can fail: each way of ending the process outside the guard is
    found."""
    source = (
        "import sys\n"
        "def a():\n    sys.exit(1)\n"
        "def b():\n    raise SystemExit(2)\n"
        "def c():\n    raise SystemExit\n"
        "def d():\n    exit(3)\n"
        "if __name__ == '__main__':\n    raise SystemExit(a())\n"
    )

    assert _exit_sites_outside_the_program_guard(ast.parse(source)) == [3, 5, 7, 9]


def test_render_finding_of_a_finding_from_another_policy_still_uses_its_own() -> None:
    """A finding carries its detector's policy, so no render can apply another
    detector's."""
    scan = _import_scan()
    printable = scan.Finding(
        detector_id="x",
        description="d",
        line_number=1,
        matched_text="X" * 20,
        printable=True,
        safe_prefix_len=3,
    )
    redacted = scan.Finding(
        detector_id="x",
        description="d",
        line_number=1,
        matched_text="X" * 20,
        printable=False,
        safe_prefix_len=3,
    )

    assert scan.render_finding(printable) == "X" * 20
    assert scan.render_finding(redacted) == "XXX... (17 chars withheld)"


# ---------------------------------------------------------------------------
# the staged index
# ---------------------------------------------------------------------------


def _credential_sample() -> str:
    """A line the AWS access key id detector matches, composed at run time."""
    scan = _import_scan()
    return (
        f"{scan.SAMPLE_PREFIXES['aws-access-key-id'][0]}"
        f"{uuid.uuid4().hex.upper()[:16]}\n"
    )


def test_the_staged_index_is_scanned_and_each_finding_names_its_path_and_line(
    tmp_path: Path,
) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    stage_text(root, "src/config.py", "clean\n" + _credential_sample())
    stage_text(root, "README.md", "nothing here\n")

    result = scan.scan_staged(root, scan.select_detectors())

    assert result.staged_path_count == 2
    assert [
        (item.path, item.finding.line_number, item.finding.detector_id)
        for item in result.findings
    ] == [("src/config.py", 2, "aws-access-key-id")]


def test_the_index_is_scanned_not_the_working_tree(tmp_path: Path) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    stage_text(root, "src/config.py", _credential_sample())
    (root / "src/config.py").write_text("clean\n", encoding="utf-8")

    result = scan.scan_staged(root, scan.select_detectors())

    assert [item.finding.detector_id for item in result.findings] == [
        "aws-access-key-id"
    ]


def test_an_empty_index_scans_zero_paths(tmp_path: Path) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)

    result = scan.scan_staged(root, scan.select_detectors())

    assert result.staged_path_count == 0
    assert result.findings == ()


def test_a_selected_subset_scans_the_staged_index_with_that_subset_only(
    tmp_path: Path,
) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    stage_text(root, "a.txt", _credential_sample() + _sample_sso_portal_url() + "\n")

    only_urls = scan.scan_staged(root, scan.select_detectors(["sso-portal-url"]))

    assert [item.finding.detector_id for item in only_urls.findings] == [
        "sso-portal-url"
    ]


def test_an_extra_detector_scans_the_staged_index_too(tmp_path: Path) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    needle = f"needle-{uuid.uuid4().hex}"
    stage_text(root, "a.txt", f"first\n{needle}\n")

    result = scan.scan_staged(
        root, scan.select_detectors([], extra=[_contains(needle)])
    )

    assert [(item.path, item.finding.line_number) for item in result.findings] == [
        ("a.txt", 2)
    ]


def test_the_staged_report_names_the_counts_the_context_and_every_finding(
    tmp_path: Path,
) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    line = _credential_sample()
    stage_text(root, "src/config.py", line)
    result = scan.scan_staged(root, scan.select_detectors())

    rendered = scan.render_staged_report(
        result, context_lines=["  a caller line", "  another"]
    )

    lines = rendered.splitlines()
    assert lines[:4] == [
        "[LINT] secrets in staged content",
        "  staged paths scanned: 1",
        "  a caller line",
        "  another",
    ]
    assert lines[4].startswith("src/config.py:1: AWS access key identifier: ")
    assert line.strip() not in rendered


def test_the_staged_report_without_context_lines_has_only_the_counts(
    tmp_path: Path,
) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)

    rendered = scan.render_staged_report(
        scan.scan_staged(root, scan.select_detectors())
    )

    assert rendered.splitlines() == [
        "[LINT] secrets in staged content",
        "  staged paths scanned: 0",
    ]


def test_staged_paths_refuses_a_root_that_is_not_a_git_work_tree(
    tmp_path: Path,
) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)

    with pytest.raises(scan.SecretScanError, match="not a git work tree") as exc_info:
        scan.staged_paths(root)

    assert str(root) in str(exc_info.value)


def test_staged_paths_names_a_missing_git_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)
    monkeypatch.setenv("PATH", "")

    with pytest.raises(scan.SecretScanError, match="git is not installed"):
        scan.staged_paths(root)


def test_a_staged_blob_that_is_not_valid_utf8_refuses_the_scan(tmp_path: Path) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    stage_bytes(root, "binary.dat", b"\xff\xfe\x00not-utf8")

    with pytest.raises(scan.SecretScanError, match="not valid UTF-8") as exc_info:
        scan.scan_staged(root, scan.select_detectors())

    assert "binary.dat" in str(exc_info.value)


# ---------------------------------------------------------------------------
# a commit range
# ---------------------------------------------------------------------------


def test_a_range_scan_with_an_extra_detector_reports_the_commit_that_added_the_match(
    tmp_path: Path,
) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    needle = f"needle-{uuid.uuid4().hex}"
    base = commit_text(root, "a.txt", "base\n", "base")
    adding = commit_text(root, "b.txt", f"{needle}\n", "add the needle")
    tip = commit_text(root, "b.txt", "removed\n", "remove the needle")

    result = scan.scan_range(
        root, f"{base}..{tip}", scan.select_detectors([], extra=[_contains(needle)])
    )

    assert [(item.commit, item.path) for item in result.findings] == [(adding, "b.txt")]
    assert result.commit_count == 2
    assert result.range_base == base


def test_a_range_scan_with_a_selected_subset_ignores_the_other_detectors(
    tmp_path: Path,
) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    base = commit_text(root, "a.txt", "base\n", "base")
    tip = commit_text(root, "b.txt", _credential_sample(), "add a credential")

    result = scan.scan_range(
        root, f"{base}..{tip}", scan.select_detectors(["account-id"])
    )

    assert result.findings == ()


def test_the_range_report_names_the_range_the_count_the_context_and_the_remedies(
    tmp_path: Path,
) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    base = commit_text(root, "a.txt", "base\n", "base")
    tip = commit_text(root, "b.txt", _credential_sample(), "add a credential")
    result = scan.scan_range(root, f"{base}..{tip}", scan.select_detectors())

    rendered = scan.render_range_report(result, context_lines=["  a caller line"])

    lines = rendered.splitlines()
    assert lines[:3] == [
        f"[LINT] secrets in pushed range {base}..{tip}",
        "  commits scanned: 1",
        "  a caller line",
    ]
    assert f"  ERROR commit {tip}  b.txt:1  AWS access key identifier" in rendered
    assert "The value is in history, so removing it now is not enough." in rendered
    assert f"git rebase -i {base}" in rendered


def test_a_clean_range_report_closes_without_the_history_sentence(
    tmp_path: Path,
) -> None:
    scan = _import_scan()
    root = generated_root(tmp_path)
    init_repo(root)
    base = commit_text(root, "a.txt", "base\n", "base")
    tip = commit_text(root, "b.txt", "clean\n", "clean")

    rendered = scan.render_range_report(
        scan.scan_range(root, f"{base}..{tip}", scan.select_detectors())
    )

    assert rendered.splitlines() == [
        f"[LINT] secrets in pushed range {base}..{tip}",
        "  commits scanned: 1",
    ]
