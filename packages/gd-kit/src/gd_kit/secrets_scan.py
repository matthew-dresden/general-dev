"""Secret detection for a git repository: detectors, the staged index, and a commit
range.

A detector is anything with an identifier, a description, a rendering policy and a
`find(line)` method. The kit ships eleven pattern detectors: AWS access key identifiers
(`AKIA` and `ASIA` prefixes), AWS secret access key assignments, private key blocks,
GitHub tokens (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`, `github_pat_`), Slack tokens
(`xoxb-`, `xoxp-`), Anthropic API keys (`sk-ant-`), OpenRouter API keys (`sk-or-`),
bearer tokens, SSO portal URLs, twelve-digit account identifiers and EC2 instance
identifiers.
`select_detectors` picks among them by name and appends detectors the caller supplies,
so a repository adds the detectors only it can build, such as one that compares a line
against a value read from its own keychain, without a change here.

There is no ignore list and no suppression mechanism. A finding is either real, and
fixed, or a false positive, which needs a human decision. Nothing in this module accepts
an allowlist, an inline suppression marker, or an environment variable that disables a
detector, and the only way to scan with fewer detectors is to name the ones to run.

`scan_lines` is pure: it opens no file, spawns no subprocess and reaches no network. Its
inputs are the numbered lines and the detectors handed to it, so the Scanner suite runs
with no AWS, no docker and no network at all.

Every finding carries the rendering decision of the detector that made it. The SSO
portal URL, the account identifier and the EC2 instance identifier are printable; every
other detector is credential-bearing and is redacted: `render_finding` emits only the
detector-declared safe prefix of the match plus the length of what it withheld, so a
report stays actionable without ever returning a full credential value. Because a
finding is self-describing, a report needs no detector registry to print it.

`staged_paths` and `staged_blob` read the git index, never the working tree, and
`scan_staged` scans every staged path with them. `commits_in_range` and `added_lines`
walk a pushed range instead of the index, so a credential introduced early and removed
later is still scanned rather than missed because the tip is clean, and `scan_range`
scans each commit's added lines on its own. It scans each commit's message too, since a
squash commit that lands on the default branch carries the pull request title, and
reports a finding in one against `COMMIT_MESSAGE_PATH`. A range whose base is the empty
tree covers the whole history and the report says so (`RangeScan.full_history`). An
unreadable or undecodable source is a `SecretScanError`, never an empty result standing
in for one. `render_staged_report` and `render_range_report` turn the results into text;
each takes optional context lines that a caller places between the counts and the
findings, such as how many values a detector of its own compared against. The range
report closes a finding with the way out the caller names (`remedy`), because which way
out is right belongs to the repository that runs the scan.

The module is also a command, `python3 -m gd_kit.secrets_scan`, so a repository calls
the kit and writes no glue: `staged` scans the index and `range <a>..<b>` scans a commit
range, each with every generic detector. `--root` names the repository and defaults to
the one the working directory is in. An exit of 0 is clean, 1 is a finding, and 2 is a
scan that could not run, with `ERROR:` and a remedy on standard error.

Every git call goes through `gd_kit.gitcmd.run_git`, the one subprocess wrapper the
kit's modules share, with `SecretScanError` as the error type.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from re import Pattern
from types import MappingProxyType
from typing import Protocol

from gd_kit.gitcmd import (
    END_OF_OPTIONS,
    PLAIN_LOG_OPTIONS,
    empty_tree_object_id,
    repository_root,
    run_git,
)

# The number of leading characters of a redacted match that are safe to print. Declared
# once and reused by every credential-bearing detector below, so the redaction policy is
# one value instead of several that could drift apart.
_REDACTED_SAFE_PREFIX_LEN = 4

# Printable detectors show the whole match, so their safe-prefix length is unused; it is
# still set explicitly (never left to a default) so every detector construction states
# its redaction policy in the same place.
_PRINTABLE_SAFE_PREFIX_LEN = 0


class SecretScanError(RuntimeError):
    """Raised when a scan cannot proceed, or a caller misuses the scanner.

    Every raise site names the offending value and, where relevant, what the caller
    should pass instead, so the operator does not have to guess which input was wrong.
    """


class Detector(Protocol):
    """What every detector carries, however it matches.

    `scan_lines` depends on this protocol and on no concrete record, so adding a new
    kind of detector never requires changing it. Every member is a read-only
    `@property`, because a frozen dataclass satisfies a read-only member and does not
    satisfy a settable attribute.
    """

    @property
    def identifier(self) -> str: ...

    @property
    def description(self) -> str: ...

    @property
    def printable(self) -> bool: ...

    @property
    def safe_prefix_len(self) -> int: ...

    def find(self, line: str) -> str | None:
        """The matched text in `line`, or `None` if this detector does not match."""
        ...


@dataclass(frozen=True)
class PatternDetector:
    """A detector that matches by searching `line` with a compiled expression.

    When `pattern` declares exactly one capturing group, `find` returns that group
    instead of the whole match, so a detector such as the AWS secret access key
    assignment can report the value alone rather than the variable name and operator
    that precede it.
    """

    identifier: str
    description: str
    printable: bool
    safe_prefix_len: int
    pattern: Pattern[str]

    def find(self, line: str) -> str | None:
        match = self.pattern.search(line)
        if match is None:
            return None
        return match.group(1) if self.pattern.groups else match.group(0)


@dataclass(frozen=True)
class Finding:
    """One detector's match on one line, with the rendering decision attached.

    The description and the redaction policy are copied from the detector that produced
    the finding, so a finding can be reported, grouped and rendered without the detector
    in hand.
    """

    detector_id: str
    description: str
    line_number: int
    matched_text: str
    printable: bool
    safe_prefix_len: int


# Literal prefixes each of these five detectors recognizes. The compiled patterns below
# build their alternation from these same tuples, and the Scanner suite composes its
# positive fixtures from them too (via `SAMPLE_PREFIXES`), so the prefix set is declared
# exactly once. A test fixture that instead stored an assembled credential-shaped
# literal would be detected by this very scanner the next time it ran over a repository
# that holds it.
#
# The GitHub token prefixes, and what has to follow one, are public: a check that runs
# in a container looks for a token with `awk`, which has no `\b`, and builds what it
# looks for from these three so that it finds what this detector finds and nothing is
# declared twice. The body is the characters that a token holds and the least number of
# them that follow a prefix, and the pattern is written in the part of the syntax that
# Python's regular expressions and POSIX extended ones share.
_AWS_ACCESS_KEY_PREFIXES: tuple[str, ...] = ("AKIA", "ASIA")
GITHUB_TOKEN_PREFIXES: tuple[str, ...] = (
    "ghp_",
    "gho_",
    "ghu_",
    "ghs_",
    "ghr_",
    "github_pat_",
)
GITHUB_TOKEN_BODY_CHARS = "A-Za-z0-9_"
GITHUB_TOKEN_LEAST_BODY = 20
_SLACK_TOKEN_PREFIXES: tuple[str, ...] = ("xoxb-", "xoxp-")
_ANTHROPIC_KEY_PREFIXES: tuple[str, ...] = ("sk-ant-",)
_OPENROUTER_KEY_PREFIXES: tuple[str, ...] = ("sk-or-",)

SAMPLE_PREFIXES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "aws-access-key-id": _AWS_ACCESS_KEY_PREFIXES,
        "github-token": GITHUB_TOKEN_PREFIXES,
        "slack-token": _SLACK_TOKEN_PREFIXES,
        "anthropic-key": _ANTHROPIC_KEY_PREFIXES,
        "openrouter-key": _OPENROUTER_KEY_PREFIXES,
    }
)


def _alternation(prefixes: tuple[str, ...]) -> str:
    """A regex alternation group over literal `prefixes`, each escaped."""
    return "(?:" + "|".join(re.escape(prefix) for prefix in prefixes) + ")"


_AWS_ACCESS_KEY_PATTERN = re.compile(
    r"\b" + _alternation(_AWS_ACCESS_KEY_PREFIXES) + r"[0-9A-Z]{16}\b"
)
_AWS_SECRET_KEY_PATTERN = re.compile(
    r"(?i)aws[_-]?secret[_-]?access[_-]?key\s*[:=]\s*[\"']?([A-Za-z0-9/+=]{40})[\"']?"
)
_PRIVATE_KEY_BLOCK_PATTERN = re.compile(r"-----BEGIN(?: [A-Z0-9]+)? PRIVATE KEY-----")
_GITHUB_TOKEN_PATTERN = re.compile(
    r"\b"
    + _alternation(GITHUB_TOKEN_PREFIXES)
    + f"[{GITHUB_TOKEN_BODY_CHARS}]{{{GITHUB_TOKEN_LEAST_BODY},}}"
    + r"\b"
)
_SLACK_TOKEN_PATTERN = re.compile(
    r"\b" + _alternation(_SLACK_TOKEN_PREFIXES) + r"[A-Za-z0-9-]{10,}\b"
)
_ANTHROPIC_KEY_PATTERN = re.compile(
    r"\b" + _alternation(_ANTHROPIC_KEY_PREFIXES) + r"[A-Za-z0-9_-]{20,}"
)
_OPENROUTER_KEY_PATTERN = re.compile(
    r"\b" + _alternation(_OPENROUTER_KEY_PREFIXES) + r"[A-Za-z0-9_-]{20,}"
)
_BEARER_TOKEN_PATTERN = re.compile(r"(?i)\bBearer\s+([A-Za-z0-9\-._~+/]{20,}={0,2})\b")
_SSO_PORTAL_URL_PATTERN = re.compile(r"https://[A-Za-z0-9.-]+\.awsapps\.com/start\b")
_ACCOUNT_ID_PATTERN = re.compile(r"\b\d{12}\b")
_EC2_INSTANCE_ID_PATTERN = re.compile(r"\bi-(?:[0-9a-f]{8}|[0-9a-f]{17})\b")


def build_registry(detectors: Iterable[Detector]) -> tuple[Detector, ...]:
    """`detectors`, unchanged, after asserting every identifier is unique.

    Called once at import time to build `GENERIC_DETECTORS`, by `select_detectors` over
    the set it returns, and directly by the Scanner suite to prove the
    duplicate-identifier error path, without a second construction function that could
    drift from this one.

    Raises:
        SecretScanError: if two detectors share an identifier. A duplicate would make a
            finding ambiguous to the report and to any caller that filters by
            identifier.
    """
    ordered = tuple(detectors)
    seen: dict[str, Detector] = {}
    for detector in ordered:
        first = seen.get(detector.identifier)
        if first is not None:
            raise SecretScanError(
                f"ERROR: duplicated detector identifier '{detector.identifier}'\n"
                f"First declared for: {first.description}\n"
                f"Duplicated by: {detector.description}\n"
                "Every detector in the registry must have a unique "
                "identifier; rename one of the two detectors above."
            )
        seen[detector.identifier] = detector
    return ordered


GENERIC_DETECTORS: tuple[Detector, ...] = build_registry(
    (
        PatternDetector(
            identifier="aws-access-key-id",
            description="AWS access key identifier",
            printable=False,
            safe_prefix_len=_REDACTED_SAFE_PREFIX_LEN,
            pattern=_AWS_ACCESS_KEY_PATTERN,
        ),
        PatternDetector(
            identifier="aws-secret-access-key",
            description="AWS secret access key assignment",
            printable=False,
            safe_prefix_len=_REDACTED_SAFE_PREFIX_LEN,
            pattern=_AWS_SECRET_KEY_PATTERN,
        ),
        PatternDetector(
            identifier="private-key-block",
            description="Private key block",
            printable=False,
            safe_prefix_len=_REDACTED_SAFE_PREFIX_LEN,
            pattern=_PRIVATE_KEY_BLOCK_PATTERN,
        ),
        PatternDetector(
            identifier="github-token",
            description="GitHub token",
            printable=False,
            safe_prefix_len=_REDACTED_SAFE_PREFIX_LEN,
            pattern=_GITHUB_TOKEN_PATTERN,
        ),
        PatternDetector(
            identifier="slack-token",
            description="Slack token",
            printable=False,
            safe_prefix_len=_REDACTED_SAFE_PREFIX_LEN,
            pattern=_SLACK_TOKEN_PATTERN,
        ),
        PatternDetector(
            identifier="anthropic-key",
            description="Anthropic API key",
            printable=False,
            safe_prefix_len=_REDACTED_SAFE_PREFIX_LEN,
            pattern=_ANTHROPIC_KEY_PATTERN,
        ),
        PatternDetector(
            identifier="openrouter-key",
            description="OpenRouter API key",
            printable=False,
            safe_prefix_len=_REDACTED_SAFE_PREFIX_LEN,
            pattern=_OPENROUTER_KEY_PATTERN,
        ),
        PatternDetector(
            identifier="bearer-token",
            description="Bearer token",
            printable=False,
            safe_prefix_len=_REDACTED_SAFE_PREFIX_LEN,
            pattern=_BEARER_TOKEN_PATTERN,
        ),
        PatternDetector(
            identifier="sso-portal-url",
            description="SSO portal URL",
            printable=True,
            safe_prefix_len=_PRINTABLE_SAFE_PREFIX_LEN,
            pattern=_SSO_PORTAL_URL_PATTERN,
        ),
        PatternDetector(
            identifier="account-id",
            description="Twelve-digit account identifier",
            printable=True,
            safe_prefix_len=_PRINTABLE_SAFE_PREFIX_LEN,
            pattern=_ACCOUNT_ID_PATTERN,
        ),
        PatternDetector(
            identifier="ec2-instance-id",
            description="EC2 instance identifier",
            printable=True,
            safe_prefix_len=_PRINTABLE_SAFE_PREFIX_LEN,
            pattern=_EC2_INSTANCE_ID_PATTERN,
        ),
    )
)

GENERIC_DETECTORS_BY_ID: Mapping[str, Detector] = MappingProxyType(
    {detector.identifier: detector for detector in GENERIC_DETECTORS}
)


def select_detectors(
    names: Sequence[str] | None = None, extra: Iterable[Detector] = ()
) -> tuple[Detector, ...]:
    """The detectors a scan runs: the generic ones named (default: all), then `extra`.

    The generic detectors come back in registry order, each once, whatever order or
    repetition `names` carries. `extra` follows them in the order given. An empty
    `names` selects no generic detector, which is how a caller runs only its own.

    Raises:
        SecretScanError: if `names` holds an identifier that is not a generic detector
            (the message lists every known one); if nothing at all is selected, because
            a scan with no detector would report a clean result for content it never
            examined; or if two selected detectors share an identifier.
    """
    if names is None:
        generic = GENERIC_DETECTORS
    else:
        unknown = sorted(
            {name for name in names if name not in GENERIC_DETECTORS_BY_ID}
        )
        if unknown:
            raise SecretScanError(
                f"ERROR: unknown detector identifier(s): {', '.join(unknown)}\n"
                f"Known identifiers: {', '.join(sorted(GENERIC_DETECTORS_BY_ID))}\n"
                "Pass only identifiers of the generic detectors, or omit the names to "
                "run every one of them."
            )
        generic = tuple(
            detector for detector in GENERIC_DETECTORS if detector.identifier in names
        )
    selected = build_registry((*generic, *extra))
    if not selected:
        raise SecretScanError(
            "ERROR: no detector selected\n"
            "A scan with no detector would report a clean result for content it never "
            "examined. Name at least one generic detector or pass an extra detector."
        )
    return selected


def _require_detectors(detectors: Iterable[Detector]) -> tuple[Detector, ...]:
    """`detectors` as a tuple, once it is known to hold at least one.

    Every scan entry point passes its detectors through here, so none of them can come
    back clean because nothing looked: a scan with no detector examines nothing and
    would report no finding for a credential sitting in the content it was asked to
    check.

    Raises:
        SecretScanError: `detectors` is empty.
    """
    active = tuple(detectors)
    if not active:
        raise SecretScanError(
            "ERROR: no detector to scan with\n"
            "A scan with no detector reports a clean result for content it never "
            "examined. Pass the detectors select_detectors returns."
        )
    return active


def scan_lines(
    lines: Iterable[tuple[int, str]], detectors: Iterable[Detector]
) -> tuple[Finding, ...]:
    """Every finding across `lines`, from every detector in `detectors`.

    Pure: opens no file, spawns no subprocess, reaches no network.

    Args:
        lines: numbered line content to scan, in `(line_number, text)` pairs. Numbered
            rather than a plain sequence so a caller scanning a diff hunk or a partial
            file can report the real line number, not a position relative to only what
            was handed in.
        detectors: what to run, normally the result of `select_detectors`.

    Raises:
        SecretScanError: `detectors` is empty.
    """
    active = _require_detectors(detectors)
    findings: list[Finding] = []
    for line_number, text in lines:
        for detector in active:
            matched_text = detector.find(text)
            if matched_text is not None:
                findings.append(
                    Finding(
                        detector_id=detector.identifier,
                        description=detector.description,
                        line_number=line_number,
                        matched_text=matched_text,
                        printable=detector.printable,
                        safe_prefix_len=detector.safe_prefix_len,
                    )
                )
    return tuple(findings)


def render_finding(finding: Finding) -> str:
    """`finding.matched_text`, in full if printable, otherwise redacted.

    A redacted render is the safe prefix of the matched text plus the count of
    characters withheld, never the value itself: the scanner holds matched text in
    memory only long enough to render this string.
    """
    if finding.printable:
        return finding.matched_text
    prefix = finding.matched_text[: finding.safe_prefix_len]
    withheld = len(finding.matched_text) - len(prefix)
    return f"{prefix}... ({withheld} chars withheld)"


def staged_paths(root: Path) -> tuple[str, ...]:
    """Repo-relative paths staged for the next commit under `root`.

    Reads `git diff --cached --name-only -z --diff-filter=ACMRT`: the `-z` terminator
    survives any path, including one containing a newline, and the filter is restricted
    to added, copied, modified, renamed and type-changed entries, a symlink replaced by
    a file or the reverse, because a staged deletion leaves no index blob for
    `staged_blob` to read.

    Raises:
        SecretScanError: if the `git` binary is not on PATH, or if `root` is not inside
            a git work tree.
    """
    stdout = run_git(
        ["diff", "--cached", "--name-only", "-z", "--diff-filter=ACMRT"],
        root=root,
        error_type=SecretScanError,
        not_installed_message=lambda: (
            "ERROR: git is not installed\n"
            f"staged_paths needs the git binary to list staged content under "
            f"{root} and none was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        ),
        failure_message=lambda stderr: (
            f"ERROR: {root} is not a git work tree\n"
            f"staged_paths ran 'git diff --cached' in {root} and git "
            f"reported: {stderr}\n"
            "Run this from inside a git checkout, or pass the checkout root "
            "explicitly instead of relying on discovery."
        ),
    )
    raw = stdout.decode("utf-8")
    return tuple(path for path in raw.split("\0") if path)


def staged_blob(root: Path, path: str) -> tuple[tuple[int, str], ...]:
    """Numbered lines of the index (staged) content of `path` under `root`.

    Reads `git show :<path>`, the index blob, never the working-tree copy at `root /
    path`: a developer who stages a secret and then edits the file would otherwise
    commit the staged version unchecked while this scanner reported a clean file.

    Raises:
        SecretScanError: if the `git` binary is not on PATH; if `git show` exits
            non-zero, which happens for a staged gitlink (a nested repository or
            submodule reference) because the index holds no blob for it to read, only a
            commit pointer; or if the staged blob it did read does not decode as UTF-8.
            Skipping an undecodable or unreadable blob would let a credential through
            inside content the scanner declined to read, so every one of these refuses
            the whole scan instead of narrowing it silently.
    """
    stdout = run_git(
        ["show", f":{path}"],
        root=root,
        error_type=SecretScanError,
        not_installed_message=lambda: (
            "ERROR: git is not installed\n"
            f"staged_blob needs the git binary to read the staged content of "
            f"{path} under {root} and none was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        ),
        failure_message=lambda stderr: (
            f"ERROR: cannot read staged content of {path}\n"
            f"staged_blob ran 'git show :{path}' in {root} and git "
            f"reported: {stderr}\n"
            "If this is a staged gitlink (a nested repository or "
            f"submodule reference), unstage it with 'git rm -r --cached "
            f"{path}' before committing; otherwise unstage it with "
            f"'git restore --staged {path}' and investigate why git could "
            "not read its staged content."
        ),
    )
    try:
        text = stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SecretScanError(
            f"ERROR: staged content of {path} is not valid UTF-8\n"
            f"staged_blob could not decode the staged bytes of {path}: {exc}\n"
            f"Unstage it (git restore --staged {path}) before scanning, or "
            "restage it after converting its content to UTF-8."
        ) from exc
    return tuple(enumerate(text.splitlines(), start=1))


@dataclass(frozen=True)
class StagedFinding:
    """One `Finding` together with the repo-relative staged path it came from."""

    path: str
    finding: Finding


@dataclass(frozen=True)
class StagedScan:
    """How many paths one `scan_staged` call read, and every finding in them."""

    staged_path_count: int
    findings: tuple[StagedFinding, ...]


def _grouped_findings(
    lines_by_path: Mapping[str, Sequence[tuple[int, str]]],
    detectors: Sequence[Detector],
) -> tuple[tuple[str, Finding], ...]:
    """`(path, finding)` for every finding across `lines_by_path`, one `scan_lines` call
    per path.

    `scan_staged` and `scan_range` both reduce to the same thing, for each path scan its
    numbered lines and pair every finding with that path, and differ only in how they
    collect `lines_by_path` (`staged_blob` per staged path, versus `added_lines` grouped
    per commit). This is that shared reduction, written once so the two modes cannot
    grow different versions of it.
    """
    results: list[tuple[str, Finding]] = []
    for path, lines in lines_by_path.items():
        results.extend((path, finding) for finding in scan_lines(lines, detectors))
    return tuple(results)


def scan_staged(root: Path, detectors: Iterable[Detector]) -> StagedScan:
    """Scan every path staged for the next commit under `root` with `detectors`.

    Reads the git index, never the working tree: `staged_paths` lists what is staged and
    `staged_blob` reads each one from the index, so a file edited after being staged is
    still scanned as it will actually be committed.

    Raises:
        SecretScanError: `detectors` is empty, `root` is not a git work tree, git is
            missing, or a staged path holds content that cannot be read as text.
    """
    active = _require_detectors(detectors)
    paths = staged_paths(root)
    lines_by_path = {path: staged_blob(root, path) for path in paths}
    findings = tuple(
        StagedFinding(path=path, finding=finding)
        for path, finding in _grouped_findings(lines_by_path, active)
    )
    return StagedScan(staged_path_count=len(paths), findings=findings)


def render_staged_report(scan: StagedScan, *, context_lines: Sequence[str] = ()) -> str:
    """The `[LINT]` report text for `scan`: a header, the count, any context, then each
    finding.

    The header names the count even when nothing was staged, so "zero paths were
    scanned" is a fact the report states rather than an empty screen the operator has to
    interpret. Each finding line names the staged path, the line number and the detector
    description; the value itself comes from `render_finding`, which redacts every
    non-printable detector's match.
    """
    lines = [
        "[LINT] secrets in staged content",
        f"  staged paths scanned: {scan.staged_path_count}",
        *context_lines,
    ]
    for staged in scan.findings:
        finding = staged.finding
        lines.append(
            f"{staged.path}:{finding.line_number}: {finding.description}: "
            f"{render_finding(finding)}"
        )
    return "\n".join(lines)


# --- Range mode ---
#
# Scanning only the tip would miss a secret introduced earlier in a pushed range and
# removed later, which still reaches the remote in history. Range mode enumerates every
# commit in `<a>..<b>` oldest first and scans the lines each commit adds, so that
# credential is still reported and attributed to the commit that introduced it. It
# reuses `scan_lines` unchanged: only the content collection differs from staged mode,
# so the two modes can never drift onto different detector sets.

_RANGE_SEPARATOR = ".."

_HUNK_HEADER_PATTERN = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

# `git diff-tree` emits the unquoted form below for a path with no byte an
# unquoted path cannot represent literally. It falls back to the C-quoted
# form when the path holds a double quote or a backslash, run under
# `-c core.quotepath=false` (see `added_lines`), that is the only remaining
# reason a path would be quoted, since that setting already stops a
# non-ASCII byte alone from triggering it.
_DIFF_NEW_FILE_HEADER_PATTERN = re.compile(r"^\+\+\+ b/(.+)$")
_DIFF_NEW_FILE_HEADER_QUOTED_PATTERN = re.compile(r'^\+\+\+ "((?:[^"\\]|\\.)*)"$')

# `git diff-tree` emits this exact line, rather than `+++ b/<path>`, as the
# post-image header of a file section that has no post-image: the delete
# side of a deletion, and (since `added_lines` runs `-r` without rename
# detection) the delete half of a rename as well. Neither header pattern
# above matches it, and it must not be treated as an uninterpretable
# header, because a section with no post-image contributes no `+` lines;
# there is nothing for an unresolved `current_path` to hide.
_DIFF_DELETED_FILE_HEADER = "+++ /dev/null"

# `git diff-tree -p` emits no `+++ `/hunk section at all for a file whose
# first 8000 bytes hold a NUL byte, git's own binary heuristic, only
# this one line in place of everything else a file section would
# otherwise carry. `.+` on the pre-image side is deliberately permissive
# (mirroring the two file-header patterns above): only the post-image
# side, captured as `dst`, is ever read, either the literal `/dev/null` of
# a deletion (no post-image, same as `_DIFF_DELETED_FILE_HEADER`) or a
# `b/<path>` / C-quoted `"b/<path>"` token identical in shape to what a
# `+++ ` header would carry, resolved through the very same
# `_diff_new_file_path` a text file's header goes through.
_DIFF_BINARY_FILE_HEADER_PATTERN = re.compile(
    r'^Binary files .+ and (?P<dst>/dev/null|b/.+|"(?:[^"\\]|\\.)*") differ$'
)

# Byte-for-byte the escape tokens git's quote_c_style() emits: a doubled
# backslash or double quote, one of the seven single-letter C escapes, or a
# three-digit octal byte value (matched separately in
# `_unescape_git_quoted_path`, not listed here since it is not one fixed
# token).
_GIT_QUOTE_SIMPLE_ESCAPES: Mapping[bytes, bytes] = MappingProxyType(
    {
        b"\\": b"\\",
        b'"': b'"',
        b"a": b"\a",
        b"b": b"\b",
        b"f": b"\f",
        b"n": b"\n",
        b"r": b"\r",
        b"t": b"\t",
        b"v": b"\v",
    }
)
_GIT_QUOTE_ESCAPE_PATTERN = re.compile(rb"\\([0-7]{3}|.)", re.DOTALL)


def _parse_range(revision_range: str) -> tuple[str, str]:
    """`(base, tip)` parsed from `revision_range`, which must be exactly `<a>..<b>`.

    Rejects the three-dot symmetric-difference form (`<a>...<b>`) and any
    string that does not split into exactly two non-empty endpoints on the
    two-dot separator, because `commits_in_range` and the range report's
    header both need one unambiguous base and one unambiguous tip, not a
    general git range expression this module would have to special-case.

    An endpoint that starts with `-` is refused as well. Git reads such a
    word as one of its own options (`--glob=*` made `rev-list` list nothing
    and exit clean, and `--output=<path>` made it write a file), so a range
    that carries one would scan nothing and report success. Every git call
    that takes a revision also puts `--end-of-options` before it, so this
    check is the first of two layers.

    Raises:
        SecretScanError: if `revision_range` does not have the `<a>..<b>`
            shape, naming what was received and what is expected instead.
    """
    malformed = SecretScanError(
        f"ERROR: malformed range argument: {revision_range!r}\n"
        "scan_range expects exactly '<a>..<b>', two non-empty git revisions "
        "separated by '..', for example 'main..HEAD'.\n"
        "Pass a range in that shape, not a single revision or a three-dot "
        "('...') range."
    )
    if "..." in revision_range:
        raise malformed
    parts = revision_range.split(_RANGE_SEPARATOR)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise malformed
    for endpoint in parts:
        if endpoint.startswith("-"):
            raise SecretScanError(
                f"ERROR: malformed range argument: {revision_range!r}\n"
                f"The endpoint {endpoint!r} starts with '-', so git would read it as "
                "an option and not as a revision.\n"
                "Pass a range in the form '<a>..<b>' whose endpoints are commits, "
                "branches or tags, for example 'main..HEAD'."
            )
    return parts[0], parts[1]


def commits_in_range(root: Path, revision_range: str) -> tuple[str, ...]:
    """Commit SHAs in `revision_range`, oldest first (`git rev-list --reverse`).

    Oldest first because a credential added early and removed later must be
    attributed to the commit that added it; scanning in that order is what
    lets `scan_range` group findings under the correct commit without a
    second pass to reorder them.

    Raises:
        SecretScanError: if `revision_range` is not `<a>..<b>` (see
            `_parse_range`); if the `git` binary is not on PATH; or if git
            cannot resolve one or both endpoints, naming the range and
            git's own message.
    """
    _parse_range(revision_range)
    stdout = run_git(
        ["rev-list", "--reverse", END_OF_OPTIONS, revision_range],
        root=root,
        error_type=SecretScanError,
        not_installed_message=lambda: (
            "ERROR: git is not installed\n"
            f"commits_in_range needs the git binary to enumerate {revision_range} "
            f"under {root} and none was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        ),
        failure_message=lambda stderr: (
            f"ERROR: cannot resolve range {revision_range}\n"
            f"commits_in_range ran 'git rev-list --reverse {revision_range}' "
            f"in {root} and git reported: {stderr}\n"
            "Confirm both endpoints exist in this repository, for example "
            "with 'git rev-parse <endpoint>', then retry."
        ),
    )
    text = stdout.decode("utf-8")
    return tuple(line for line in text.splitlines() if line)


def _first_parent(root: Path, commit: str) -> str | None:
    """`commit`'s first parent SHA, or `None` if `commit` is a root commit.

    Reads `git rev-list --parents -n1 <commit>`, whose output is the commit
    itself followed by zero or more parent SHAs; a root commit has none, so
    the split has exactly one token.

    Raises:
        SecretScanError: if the `git` binary is not on PATH, or if `commit`
            cannot be inspected.
    """
    stdout = run_git(
        ["rev-list", "--parents", "-n1", END_OF_OPTIONS, commit],
        root=root,
        error_type=SecretScanError,
        not_installed_message=lambda: (
            "ERROR: git is not installed\n"
            f"_first_parent needs the git binary to inspect {commit} under "
            f"{root} and none was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        ),
        failure_message=lambda stderr: (
            f"ERROR: cannot inspect commit {commit}\n"
            f"_first_parent ran 'git rev-list --parents -n1 {commit}' in "
            f"{root} and git reported: {stderr}\n"
            f"Confirm {commit} exists in this repository."
        ),
    )
    tokens = stdout.decode("utf-8").split()
    return tokens[1] if len(tokens) > 1 else None


def _unescape_git_quoted_path(quoted: str, *, commit: str, header: str) -> str:
    """Reverse git's C-style quoting of one diff header path.

    Git quotes a path in a diff header whenever it holds a byte an unquoted
    path cannot represent literally: a double quote or a backslash, escaped
    here as `\\"` or `\\\\`, or (absent `core.quotepath=false`, which
    `added_lines` already sets) a non-ASCII byte, escaped as a three-digit
    octal value. `quoted` is the text between the outer double quotes, not
    including them.

    Raises:
        SecretScanError: naming `commit` and `header`, if an escape token in
            `quoted` is not one git's own `quote_c_style` ever emits, or the
            unescaped bytes do not decode as UTF-8.
    """

    def _replace(match: re.Match[bytes]) -> bytes:
        token = match.group(1)
        if len(token) == 3 and all(0x30 <= byte <= 0x37 for byte in token):
            return bytes([int(token, 8)])
        simple = _GIT_QUOTE_SIMPLE_ESCAPES.get(token)
        if simple is not None:
            return simple
        raise SecretScanError(
            f"ERROR: cannot parse the diff header for commit {commit}\n"
            "added_lines found an escape sequence 'git diff-tree' does not "
            f"emit in this quoted path: {header!r}\n"
            f"Review the commit by hand with 'git show {commit}' before "
            "trusting this range scan."
        )

    try:
        unescaped = _GIT_QUOTE_ESCAPE_PATTERN.sub(_replace, quoted.encode("utf-8"))
        return unescaped.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SecretScanError(
            f"ERROR: cannot parse the diff header for commit {commit}\n"
            f"added_lines decoded a quoted path from {header!r} that is not "
            f"valid UTF-8: {exc}\n"
            f"Review the commit by hand with 'git show {commit}' before "
            "trusting this range scan."
        ) from exc


def _diff_new_file_path(line: str, *, commit: str) -> str:
    """The repo-relative path named by one `+++ ...` diff file header line.

    Handles both the plain `+++ b/<path>` form and the C-quoted
    `+++ "b/<escaped>"` form git falls back to whenever a path holds a
    literal double quote or backslash -- the non-ASCII case is already
    avoided by running the diff under `core.quotepath=false` (see
    `added_lines`), but a real quote or backslash in a path still triggers
    quoting regardless of that setting.

    Raises:
        SecretScanError: naming `commit` and `line`, if neither form
            matches. A caller must never narrow its scan to whatever it
            could parse when a header cannot be interpreted.
    """
    plain_match = _DIFF_NEW_FILE_HEADER_PATTERN.match(line)
    if plain_match:
        return plain_match.group(1)
    quoted_match = _DIFF_NEW_FILE_HEADER_QUOTED_PATTERN.match(line)
    if quoted_match:
        unescaped = _unescape_git_quoted_path(
            quoted_match.group(1), commit=commit, header=line
        )
        if unescaped.startswith("b/"):
            return unescaped[len("b/") :]
    raise SecretScanError(
        f"ERROR: cannot parse the diff header for commit {commit}\n"
        f"added_lines could not interpret this 'git diff-tree' file header: {line!r}\n"
        "This scanner refuses to narrow its scan to whatever it could parse; "
        f"review the commit by hand with 'git show {commit}' before trusting "
        "this range scan."
    )


def _binary_post_image_lines(root: Path, commit: str, path: str) -> tuple[str, ...]:
    """`path`'s full post-image content at `commit`, split into lines.

    `git diff-tree -p` never prints the content of a file section it
    classifies as binary -- only a `Binary files ... differ` line, no
    hunks -- so `_parse_added_lines` calls this to read that content the
    same way `staged_blob` already reads the index: `git show
    <commit>:<path>`, the whole post-image blob, not a diff against it.
    That keeps a binary-classified addition scanned exactly as its staged
    counterpart already is (AC-FUNC-005: staged mode and range mode must
    not diverge).

    Raises:
        SecretScanError: naming `commit` and `path`, if `git show` cannot
            read the blob, or if the blob it read does not decode as
            UTF-8. Skipping an undecodable blob would let a credential
            through inside content the scanner declined to read, so this
            refuses the whole scan instead of narrowing it silently.
    """
    stdout = run_git(
        ["show", END_OF_OPTIONS, f"{commit}:{path}"],
        root=root,
        error_type=SecretScanError,
        not_installed_message=lambda: (
            "ERROR: git is not installed\n"
            f"added_lines needs the git binary to read the blob {path} at "
            f"commit {commit} under {root} and none was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        ),
        failure_message=lambda stderr: (
            f"ERROR: cannot read blob {path} at commit {commit}\n"
            f"added_lines ran 'git show {commit}:{path}' in {root} and git "
            f"reported: {stderr}\n"
            f"Confirm {path} exists at commit {commit} in this repository."
        ),
    )
    try:
        return tuple(stdout.decode("utf-8").splitlines())
    except UnicodeDecodeError as exc:
        raise SecretScanError(
            f"ERROR: commit {commit} contains a blob that is not valid UTF-8\n"
            f"added_lines could not decode the binary-classified blob {path} "
            f"at {commit}: {exc}\n"
            "This scanner reads text content only; a binary file whose "
            "content is not valid UTF-8 cannot be scanned and must be "
            "reviewed by hand before this range is pushed."
        ) from exc


def _parse_added_lines(
    diff_text: str, *, commit: str, root: Path
) -> tuple[tuple[str, int, str], ...]:
    """`(path, post_image_line_number, text)` for every added line in `diff_text`.

    `diff_text` is `git diff-tree -p -U0`'s output: zero context means every
    non-header line is either an addition or a removal, never unrelated
    context that could be mistaken for one. The post-image line number
    comes from each hunk's `@@ -a,b +c,d @@` header and advances by one for
    every added line that follows it, so a finding names the line as it
    exists in the commit rather than an offset into the patch.

    A `+++ ...` line is read as a file header only while still inside a
    file's header block -- between its `diff --git` line and the first
    `@@` hunk header that follows. An added line whose own content starts
    with `++ ` reads back, once git prefixes it with the single `+` that
    marks every addition, as `+++ <that content>`; outside the header
    block that is content, never a header, and is scanned like any other
    added line rather than being mistaken for one and silently discarding
    the rest of the file.

    A file section whose post-image header is `+++ /dev/null` -- the
    delete side of a deletion, or the delete half of a rename, since this
    parser is fed diffs taken without rename detection -- leaves
    `current_path` unresolved rather than raising: that section has no
    post-image, so it contributes no `+` lines and there is nothing for an
    unresolved path to hide.

    A file section git classifies as binary (any NUL byte in its first
    8000 bytes) carries no `+++ `/hunk structure at all, only a `Binary
    files ... differ` line -- also read only while still inside a file's
    header block, the same guard the `+++ ` branch above uses, so an added
    line whose own content happens to start with that exact text is never
    mistaken for one. Its post-image side, resolved through
    `_diff_new_file_path` exactly as a `+++ ` header's path is, names
    `/dev/null` when the section has no post-image (a binary deletion, or
    the delete half of a rename), which contributes no lines for the same
    reason the `+++ /dev/null` case above does not; otherwise
    `_binary_post_image_lines` reads the whole post-image blob directly
    with `git show`, and every one of its lines is recorded as added,
    numbered from 1, rather than the section falling through unread.

    Raises:
        SecretScanError: naming `commit`, if a `+++ ` or binary file
            header names a path this parser cannot interpret (see
            `_diff_new_file_path`), if a binary section's post-image blob
            cannot be read or decoded (see `_binary_post_image_lines`), or
            if an added line is reached with no file path or hunk position
            resolved -- a diff shape this parser does not understand,
            never silently narrowed to whatever it could parse.
    """
    added: list[tuple[str, int, str]] = []
    current_path: str | None = None
    next_line_number: int | None = None
    in_file_header = False
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            current_path = None
            next_line_number = None
            in_file_header = True
            continue
        if in_file_header and line.startswith("+++ "):
            if line == _DIFF_DELETED_FILE_HEADER:
                current_path = None
                next_line_number = None
                in_file_header = False
                continue
            current_path = _diff_new_file_path(line, commit=commit)
            next_line_number = None
            continue
        if in_file_header and line.startswith("Binary files "):
            binary_match = _DIFF_BINARY_FILE_HEADER_PATTERN.match(line)
            if binary_match is None:
                raise SecretScanError(
                    f"ERROR: cannot parse the diff header for commit {commit}\n"
                    "added_lines could not interpret this 'git diff-tree' "
                    f"binary-file marker: {line!r}\n"
                    "This scanner refuses to narrow its scan to whatever it "
                    f"could parse; review the commit by hand with 'git show "
                    f"{commit}' before trusting this range scan."
                )
            in_file_header = False
            destination = binary_match.group("dst")
            if destination == "/dev/null":
                current_path = None
                next_line_number = None
                continue
            binary_path = _diff_new_file_path(f"+++ {destination}", commit=commit)
            for line_number, text in enumerate(
                _binary_post_image_lines(root, commit, binary_path), start=1
            ):
                added.append((binary_path, line_number, text))
            current_path = None
            next_line_number = None
            continue
        if line.startswith("--- "):
            continue
        hunk_match = _HUNK_HEADER_PATTERN.match(line)
        if hunk_match:
            next_line_number = int(hunk_match.group(1))
            in_file_header = False
            continue
        if line.startswith("+"):
            if current_path is None or next_line_number is None:
                raise SecretScanError(
                    f"ERROR: cannot parse the diff for commit {commit}\n"
                    "added_lines reached an added line before resolving both "
                    f"a file path and a hunk position: {line!r}\n"
                    "This is either a 'git diff-tree' output shape this "
                    "parser does not understand or a parser state bug; "
                    f"review the commit by hand with 'git show {commit}' "
                    "before trusting this range scan."
                )
            added.append((current_path, next_line_number, line[1:]))
            next_line_number += 1
        elif line.startswith("-") or line.startswith("\\"):
            continue
    return tuple(added)


def added_lines(root: Path, commit: str) -> tuple[tuple[str, int, str], ...]:
    """`(path, post_image_line_number, text)` for every line `commit` adds.

    Diffed against `commit`'s first parent with zero context
    (`git diff-tree -p -U0 -r`), or against the empty tree when `commit` is
    a root commit, so a repository's first commit is scanned rather than
    skipped for want of a parent (spec Section 4.6, AC-FUNC-002). For an
    ordinary commit that diff is the one line of work it adds on top of its
    parent. For a merge commit it is `git diff-tree -p <first-parent>
    <merge>`'s actual output: everything the merge's tree holds that its
    first parent's tree does not, which is the whole side branch the first
    time a merge with unresolved (fast-forwardable) content is diffed this
    way, not only a conflict resolution. That over-reports rather than
    under-reports -- a credential the side branch already introduced is
    reported twice, once against the commit that added it and once against
    the merge -- which is the safe direction for a scanner whose job is
    never missing a credential that reaches history.

    Run under `-c core.quotepath=false`, so a diff header naming a path
    with a non-ASCII byte prints that byte literally instead of quoting and
    octal-escaping the whole path (`_diff_new_file_path` still handles the
    quoted form, for a path holding a literal quote or backslash, which
    triggers quoting regardless of this setting).

    Raises:
        SecretScanError: if the `git` binary is not on PATH; if `commit`
            cannot be diffed; if the diff `git diff-tree` produced does not
            decode as UTF-8 -- which happens only for a file section git
            classified as text but whose content is not valid UTF-8, since
            a section it classified as binary never prints its bytes into
            this diff at all, only a `Binary files ... differ` marker
            (see `_parse_added_lines`) -- naming the commit rather than
            silently narrowing the scan to whatever did decode; or if a
            file header or an added line inside that diff cannot be
            parsed (see `_parse_added_lines`), for the same reason.
    """
    parent = _first_parent(root, commit)
    base = (
        parent
        if parent is not None
        else empty_tree_object_id(root, error_type=SecretScanError)
    )
    stdout = run_git(
        ["diff-tree", "-p", "--no-color", "-U0", "-r", END_OF_OPTIONS, base, commit],
        root=root,
        error_type=SecretScanError,
        config={"core.quotepath": "false"},
        not_installed_message=lambda: (
            "ERROR: git is not installed\n"
            f"added_lines needs the git binary to diff {commit} under {root} "
            "and none was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        ),
        failure_message=lambda stderr: (
            f"ERROR: cannot diff commit {commit}\n"
            f"added_lines ran 'git diff-tree -p --no-color -U0 -r {base} "
            f"{commit}' in {root} and git reported: {stderr}\n"
            f"Confirm {commit} exists in this repository."
        ),
    )
    try:
        diff_text = stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SecretScanError(
            f"ERROR: commit {commit} contains a blob that is not valid UTF-8\n"
            f"added_lines could not decode the diff for {commit}: {exc}\n"
            "This scanner reads text content only; a file in this commit "
            "that git diffed as text but whose content is not valid UTF-8 "
            "cannot be scanned and must be reviewed by hand before this "
            "range is pushed."
        ) from exc
    return _parse_added_lines(diff_text, commit=commit, root=root)


@dataclass(frozen=True)
class RangeFinding:
    """One `Finding` together with the commit and repo-relative path it came from."""

    commit: str
    path: str
    finding: Finding


@dataclass(frozen=True)
class RangeScan:
    """The range scanned, how many commits it held, and every finding from `scan_range`.

    `full_history` is true when the range's base is the empty tree: every commit
    reachable from the tip was scanned, which is not a pushed range and cannot be
    rebased onto its own base.
    """

    revision_range: str
    range_base: str
    commit_count: int
    findings: tuple[RangeFinding, ...]
    full_history: bool


# The path a finding in a commit message is reported against. It is not a path in the
# repository, so it is written the way no file name is likely to be, and a file of that
# name is scanned apart from the message and never merged into it.
COMMIT_MESSAGE_PATH = "(commit message)"


def commit_message_lines(root: Path, commit: str) -> tuple[tuple[int, str], ...]:
    """Numbered lines (from 1) of `commit`'s message, subject first.

    Reads `git log -1 --format=format:%B`, the raw message with no terminator of git's
    own, so a secret in the subject or the body is found on the line it is written on.
    `PLAIN_LOG_OPTIONS` are on the command line, so a person's `log.showSignature` does
    not put the verdict on a signed commit ahead of the message, where it would be
    scanned as part of it and shift every line number.

    Raises:
        SecretScanError: if the `git` binary is not on PATH, if `commit` cannot be read,
            or if the message does not decode as UTF-8. A message that cannot be read is
            refused rather than skipped, for the reason `staged_blob` gives: a scan that
            declines to read content would report it clean.
    """
    arguments = [
        "log",
        "-1",
        "--format=format:%B",
        *PLAIN_LOG_OPTIONS,
        END_OF_OPTIONS,
        commit,
    ]
    stdout = run_git(
        arguments,
        root=root,
        error_type=SecretScanError,
        not_installed_message=lambda: (
            "ERROR: git is not installed\n"
            "commit_message_lines needs the git binary to read the message of "
            f"{commit} under {root} and none was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        ),
        failure_message=lambda stderr: (
            f"ERROR: cannot read the message of commit {commit}\n"
            f"commit_message_lines ran 'git {' '.join(arguments)}' in "
            f"{root} and git reported: {stderr}\n"
            f"Confirm {commit} exists in this repository."
        ),
    )
    try:
        message = stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SecretScanError(
            f"ERROR: the message of commit {commit} is not valid UTF-8\n"
            f"commit_message_lines could not decode it: {exc}\n"
            "This scanner reads text only; review the message by hand, and reword the "
            "commit in valid UTF-8 before this range is pushed."
        ) from exc
    return tuple(enumerate(message.splitlines(), start=1))


def scan_range(
    root: Path, revision_range: str, detectors: Iterable[Detector]
) -> RangeScan:
    """Scan every commit in `revision_range`, oldest first, with `detectors`.

    Each commit's added lines (`added_lines`) are grouped by path and scanned with the
    same `scan_lines` staged mode uses: no second detector set exists for history. A
    credential added in one commit and removed in a later commit is still reported,
    attributed to the commit that added it, because each commit is diffed and scanned
    independently rather than the range being collapsed into one net diff. The commit's
    message is scanned the same way and reported against `COMMIT_MESSAGE_PATH`, on the
    line of the message that holds the value.

    Raises:
        SecretScanError: `detectors` is empty, the range is malformed or cannot be
            resolved, git is missing, or a commit holds content or a message that cannot
            be read as text.
    """
    active = _require_detectors(detectors)
    base, _tip = _parse_range(revision_range)
    commits = commits_in_range(root, revision_range)

    findings: list[RangeFinding] = []
    for commit in commits:
        message_lines = {COMMIT_MESSAGE_PATH: commit_message_lines(root, commit)}
        lines_by_path: dict[str, list[tuple[int, str]]] = {}
        for path, line_number, text in added_lines(root, commit):
            lines_by_path.setdefault(path, []).append((line_number, text))
        findings.extend(
            RangeFinding(commit=commit, path=path, finding=finding)
            for path, finding in (
                *_grouped_findings(message_lines, active),
                *_grouped_findings(lines_by_path, active),
            )
        )

    return RangeScan(
        revision_range=revision_range,
        range_base=base,
        commit_count=len(commits),
        findings=tuple(findings),
        full_history=base == empty_tree_object_id(root, error_type=SecretScanError),
    )


def _require_one_line_remedy(remedy: str | None) -> None:
    """Refuse a `remedy` that is blank or spans lines, since it is printed as one report
    line.

    Raises:
        SecretScanError: if `remedy` is given and is blank or holds a line break.
    """
    if remedy is not None and (not remedy.strip() or "\n" in remedy or "\r" in remedy):
        raise SecretScanError(
            f"ERROR: the remedy must be one non-blank line, got {remedy!r}\n"
            "render_range_report prints it as the last line of the report.\n"
            "Pass one line of text, or None to print no remedy line."
        )


def render_range_report(
    scan: RangeScan, *, context_lines: Sequence[str] = (), remedy: str | None = None
) -> str:
    """The `[LINT]` range report text for `scan`: a header, the count, any context, each
    finding.

    The header names the scanned range and how many commits it held, even when the range
    is empty, so "zero commits were scanned" is a fact the report states rather than an
    empty screen the operator has to interpret. A scan of the whole history
    (`RangeScan.full_history`) is headed as that and names its tip, never the empty tree
    it started from. Each finding names the commit, the path, the line and the detector
    description; the value itself comes from `render_finding`, so redaction cannot
    diverge between staged mode and range mode. When any finding exists, the report
    closes with the sentence that matters, the value is in history, so removing it now
    is not enough, followed by the interactive rebase that edits the offending commit
    out: onto the range's base, or `--root` when the base is the empty tree. `remedy`,
    when the caller supplies one, is added as a last `Or:` line; the kit names no way
    out of its own.

    Raises:
        SecretScanError: if `remedy` is blank or spans more than one line.
    """
    _require_one_line_remedy(remedy)
    if scan.full_history:
        _base, tip = _parse_range(scan.revision_range)
        header = f"[LINT] secrets in the full history up to {tip}"
        rebase_target = "--root"
    else:
        header = f"[LINT] secrets in pushed range {scan.revision_range}"
        rebase_target = scan.range_base
    lines = [header, f"  commits scanned: {scan.commit_count}", *context_lines]
    for item in scan.findings:
        finding = item.finding
        lines.append(
            f"  ERROR commit {item.commit}  {item.path}:{finding.line_number}  "
            f"{finding.description}"
        )
        lines.append(f"        {render_finding(finding)}")
    if scan.findings:
        lines.append("  The value is in history, so removing it now is not enough.")
        lines.append(
            f"  Rewrite:  git rebase -i {rebase_target}    "
            "(edit the offending commit, remove, continue)"
        )
        if remedy is not None:
            lines.append(f"  Or:       {remedy}")
    return "\n".join(lines)


# --- The command ---
#
# `python3 -m gd_kit.secrets_scan` runs the two scans with every generic detector, so a
# repository that has no detector of its own calls the kit instead of writing glue. A
# repository that has detectors of its own composes `select_detectors`, the scans and
# the renderers itself.

_EXIT_CLEAN = 0
_EXIT_FINDING = 1
_EXIT_ERROR = 2

_COMMAND_STAGED = "staged"
_COMMAND_RANGE = "range"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m gd_kit.secrets_scan",
        description=(
            "Scan content for secrets with every generic detector. Exit 0 if clean, 1 "
            "if anything was found, 2 if the scan could not run. There is no ignore "
            "list."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    staged = commands.add_parser(
        _COMMAND_STAGED,
        help="scan the content staged for the next commit",
        description="Scan the git index, never the working tree, so an edit after "
        "staging does not hide what will be committed.",
    )
    scan_range_parser = commands.add_parser(
        _COMMAND_RANGE,
        help="scan every commit in <a>..<b>, oldest first",
        description="Scan each commit in the range, its added lines and its message, "
        "so a secret added and later removed is still reported against the commit that "
        "added it.",
    )
    scan_range_parser.add_argument(
        "revision_range", metavar="<a>..<b>", help="two git revisions separated by '..'"
    )
    for command in (staged, scan_range_parser):
        command.add_argument(
            "--root",
            type=Path,
            default=None,
            help="a directory inside the repository to scan (default: the working "
            "directory)",
        )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return its exit status; see the module docstring."""
    arguments = _parser().parse_args(argv)
    try:
        root = repository_root(arguments.root or Path.cwd(), error_type=SecretScanError)
        detectors = select_detectors()
        if arguments.command == _COMMAND_STAGED:
            staged_scan = scan_staged(root, detectors)
            print(render_staged_report(staged_scan))
            found = bool(staged_scan.findings)
        else:
            range_scan = scan_range(root, arguments.revision_range, detectors)
            print(render_range_report(range_scan))
            found = bool(range_scan.findings)
    except SecretScanError as error:
        print(error, file=sys.stderr)
        return _EXIT_ERROR
    return _EXIT_FINDING if found else _EXIT_CLEAN


if __name__ == "__main__":
    raise SystemExit(main())
