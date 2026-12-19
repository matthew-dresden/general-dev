"""What only this repository knows about secrets: the two sources the kit's scanner is given.

`gd_kit.secrets_scan` owns the generic detectors, their selection by name, and the staged-index and
commit-range scans. Two more detectors need what only this repository holds, so they are built here
and handed to the kit as extra detectors:

- every resolved hostcreds credential value (whole when the value holds no newline, per maximal
  newline-free segment of at least twelve characters otherwise);
- any line also present in the developer's own `shell.env`, excluding a line that also appears,
  verbatim, in both the git index and `HEAD` version of the tracked `shell.env.example`: a line this
  commit does not introduce or change. A line a developer stages into `shell.env.example` itself,
  whatever its shape (an assignment, a comment, anything), has no counterpart in `HEAD` yet, so it
  can never enter that exclusion set and can never blind the detector for that same value leaking
  anywhere else in the same commit.

There is no ignore list and no suppression mechanism, here or in the kit. A finding is either real,
and fixed, or a false positive, which needs human approval per `CLAUDE.md`.

`shell_env_example_lines`, `shell_env_lines` and `hostcreds_values` are the impure shell around the
two detectors. `shell_env_example_lines` reads both the git index and `HEAD` (never the working
tree: only tracked `shell.env.example` content can suppress a `shell-env-line` finding) and keeps
only the lines present in both; intersecting the two, rather than trusting either alone or matching
on line shape, means a developer who stages a real, filled-in value into `shell.env.example` itself
cannot suppress that same value leaking anywhere else in the same commit. `shell_env_lines` reads
the developer's gitignored `shell.env` from disk. `hostcreds_values` loads the gitignored
`.devcontainer/hostcreds.map.json` through `devcontainer_config.hostcreds` and resolves every
credential the manifest names live from the host, on the machine the scan runs on. The manifest's
absence is the normal state of a fresh clone and resolves nothing; a credential whose source command
fails is skipped and recorded by name only, because a scan's availability must not depend on live
credentials (an expired SSO session or a not-yet-created keychain item must not block every
commit); and a manifest that exists but cannot be loaded fails the scan rather than silently
narrowing it. Resolved values live in memory only: they reach the detector, never a report, a log
line or an exception message. None of these raise on a caller's behalf silently: an unreadable or
undecodable source is a `SecretScanError`, never an empty result standing in for one.

`run_staged_scan` and `scan_range` compose the loaders with the kit's scans into a `LintReport` and
a `RangeReport`, which extend the kit's results with how many of each source were compared, and
`render_lint_report` and `render_range_report` hand those counts to the kit's renderers as context
lines, so the text `make lint-secrets` prints is the kit's report with those lines between its
counts and its findings.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from gd_kit.gitcmd import run_git
from gd_kit.secrets_scan import (
    Detector,
    RangeScan,
    SecretScanError,
    StagedScan,
    commits_in_range,
    render_staged_report,
    scan_staged,
    select_detectors,
    staged_paths,
)
from gd_kit.secrets_scan import render_range_report as render_kit_range_report
from gd_kit.secrets_scan import scan_range as scan_kit_range

from devcontainer_config import hostcreds, repo

# The number of leading characters of a redacted match that are safe to print, for the two
# credential-bearing detectors below; the kit's own detectors declare theirs beside their patterns.
_REDACTED_SAFE_PREFIX_LEN = 4

# The way out of a range finding this repository names beside the kit's rebase hint: the kit names
# none of its own, because which one is right belongs to the repository that runs the scan.
_RANGE_REMEDY = (
    "rotate the exposed value, then remove it from history as "
    "docs/environment-files.md#the-secrets-scanner describes."
)

# The shortest fragment of a multi-line hostcreds value the detector below
# compares a scanned line against. Segments shorter than this are dropped:
# a fragment this small matches ordinary content (a stray word, a brace, a
# JSON punctuation run) often enough that matching it would trade a
# near-certain false positive for a marginal chance of catching a leak the
# value's longer segments do not already cover.
_HOSTCREDS_SEGMENT_MIN_LEN = 12


def _hostcreds_value_segments(value: str) -> tuple[str, ...]:
    """The substrings of `value` the hostcreds-value detector compares a line against.

    A value that is a single line under `str.splitlines`' grammar is
    compared whole, however short: the thing being detected is an exact
    secret the host resolved, not a shape, so even a short value appearing
    verbatim in scanned content is a leak. A value spanning more than one
    line under that grammar can never appear verbatim in one scanned line
    (scanned lines are line-free), so it is compared per maximal
    line-free segment, keeping only the segments at least
    `_HOSTCREDS_SEGMENT_MIN_LEN` characters long (see that constant's own
    comment for why the short ones are dropped rather than matched).

    The value is split with `str.splitlines`, not with a bare `\\n` split,
    because scanned content is itself broken into lines by
    `str.splitlines`, whose break set also holds `\\r`, `\\v`, `\\f`,
    `\\x85`, `\\u2028` and `\\u2029`. Splitting the value by the same
    grammar is what makes a segment comparable to a scanned line as that
    line actually reads: under a `\\n`-only split a `\\r\\n`-separated
    value's segments keep a trailing `\\r` no scanned line can contain
    (so only the value's last segment could ever match), and a
    single-`\\n`-line value with a `\\r` inside would be compared whole,
    `\\r` included, and could match nothing.
    """
    segments = value.splitlines()
    if len(segments) == 1:
        return (segments[0],)
    return tuple(segment for segment in segments if len(segment) >= _HOSTCREDS_SEGMENT_MIN_LEN)


@dataclass(frozen=True)
class HostCredsValueDetector:
    """A detector that matches when `line` contains a resolved hostcreds value.

    The values are `(name, value)` pairs injected by `hostcreds_values`, never discovered here:
    this record stays a pure comparison.

    Returns the credential's name plus the word "value", never any part of the value itself, not
    even a prefix, so a finding names which credential leaked while a redacted render cannot
    disclose what it leaked. The name is a label, not a secret, but it travels the same
    withheld-prefix rendering as every other credential-bearing finding so no render path ever
    special-cases printing more of a match.
    """

    identifier: str
    description: str
    printable: bool
    safe_prefix_len: int
    hostcreds_values: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        for index, (name, value) in enumerate(self.hostcreds_values):
            if not name.strip():
                raise SecretScanError(
                    "ERROR: hostcreds_values contains a blank name\n"
                    f"Index {index} has an empty or whitespace-only credential name.\n"
                    "A blank name cannot name the credential a finding reports. Remove the "
                    "blank entry from the hostcreds values passed to source_detectors."
                )
            if not value.strip():
                raise SecretScanError(
                    "ERROR: hostcreds_values contains a blank value\n"
                    f"Index {index} (name {name!r}) has an empty or whitespace-only value.\n"
                    "A blank value is a substring of nearly every scanned line, turning the "
                    "hostcreds-value detector into a permanent denial. Remove the blank entry "
                    "from the hostcreds values passed to source_detectors."
                )

    def find(self, line: str) -> str | None:
        for name, value in self.hostcreds_values:
            if any(segment in line for segment in _hostcreds_value_segments(value)):
                return f"{name} value"
        return None


@dataclass(frozen=True)
class ShellEnvLineDetector:
    """A detector that matches when `line` is exactly one already in `shell.env`.

    Comparison is a single membership test against `shell_env_lines`, not a per-character search,
    because the thing being detected is line identity, not a substring shape. `shell_env_lines`
    has already been filtered before it reaches this detector, so a line that also appears,
    verbatim, in both the index and `HEAD` version of the tracked `shell.env.example` is never a
    member here; this detector matches only a value a developer actually typed in, including one a
    developer stages into `shell.env.example` itself: that value has no counterpart in `HEAD` yet,
    so it is never excluded, whatever shape it takes.
    """

    identifier: str
    description: str
    printable: bool
    safe_prefix_len: int
    shell_env_lines: tuple[str, ...]

    def __post_init__(self) -> None:
        for index, line in enumerate(self.shell_env_lines):
            if not line.strip():
                raise SecretScanError(
                    "ERROR: shell_env_lines contains a blank entry\n"
                    f"Index {index} is blank or whitespace-only.\n"
                    "A blank entry would compare equal to every scanned line, turning the "
                    "shell-env-line detector into a permanent denial. Remove the blank entry "
                    "from the shell.env lines passed to source_detectors."
                )

    def find(self, line: str) -> str | None:
        return line if line in self.shell_env_lines else None


def source_detectors(
    *, shell_env_lines: tuple[str, ...], hostcreds_values: tuple[tuple[str, str], ...]
) -> tuple[Detector, ...]:
    """The two detectors this repository adds to the kit's: hostcreds values, then `shell.env`.

    Both arguments are required with no default, so a caller cannot omit a source without the
    omission being visible in the call itself.

    Raises:
        SecretScanError: a `shell.env` line is blank, or a hostcreds entry has a blank name or
            value. Each would match nearly every scanned line.
    """
    return (
        HostCredsValueDetector(
            identifier="hostcreds-value",
            description="hostcreds credential value",
            printable=False,
            safe_prefix_len=_REDACTED_SAFE_PREFIX_LEN,
            hostcreds_values=hostcreds_values,
        ),
        ShellEnvLineDetector(
            identifier="shell-env-line",
            description="shell.env line",
            printable=False,
            safe_prefix_len=_REDACTED_SAFE_PREFIX_LEN,
            shell_env_lines=shell_env_lines,
        ),
    )


def _non_blank_lines(text: str) -> tuple[str, ...]:
    """Every line of `text` with content once whitespace is stripped, in order.

    The one filtering rule `shell_env_lines` and `shell_env_example_lines` both
    apply to whatever they load, kept here once instead of copy-pasted at each
    call site (E2-F1-S1-T4 REFACTOR).
    """
    return tuple(line for line in text.splitlines() if line.strip())


def _committed_text(root: Path, path: str, object_name: str) -> str | None:
    """UTF-8 text of `path` as recorded in the single git object `object_name`
    under `root` (`:<path>` for the index, `HEAD:<path>` for the last commit), or
    `None` if `object_name` does not resolve.

    Reads exactly the one object it is given rather than falling back from one to
    the other: `shell_env_example_lines`, the single caller, calls this once for
    the index object and once for the `HEAD` object so it can tell "committed but
    not currently staged this way" apart from "staged this way" and intersect the
    two (E2-F1-S1-T4 review round 4) -- a function that silently substituted one
    object's content for the other's absence could never make that distinction.
    Never reads `root / path` directly either way: the working tree is not a
    trust boundary this function accepts. A developer who edits a tracked file's
    on-disk copy without staging or committing that edit has produced content
    with no footprint in the commit this scan is about to allow; resolving
    `path`'s trusted content through the working tree instead of the index or
    `HEAD` would let that same uncommitted edit count as "trusted" (E2-F1-S1-T4
    review round 1).

    `object_name` is probed with `run_git` twice: `git rev-parse --verify
    --quiet <object_name>` first, tolerating only that subcommand's own exit code
    1 ("this object does not resolve", no stderr printed), and `git show
    <object_name>` second, only once the probe confirms the object exists. This
    tells "`path` does not resolve at `object_name`" (a legitimate, empty-result
    outcome for an unborn branch or a template that was never added there --
    apart from every other git failure (an unreadable repository, a corrupt
    object, `root` not being a work tree at all), which still raises
    `SecretScanError` rather than being folded into the same empty result
    (E2-F1-S1-T4 review round 2). Both probes go through the module's shared
    `run_git` wrapper rather than a second raw `subprocess.run` call site,
    keeping the not-installed/nonzero-exit handling in the one place `run_git`'s
    own docstring describes.

    Raises:
        SecretScanError: if the `git` binary is not on PATH; if `root` is not a
            git work tree or another git failure occurs that is not "this
            object does not resolve"; or if a blob this function does find
            does not decode as UTF-8.
    """

    def _not_installed_message() -> str:
        return (
            "ERROR: git is not installed\n"
            f"_committed_text needs the git binary to read the tracked "
            f"content of {path} under {root} and none was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        )

    def _probe_failure_message(stderr: str) -> str:
        return (
            f"ERROR: cannot determine whether {path} is tracked\n"
            f"_committed_text ran 'git rev-parse --verify --quiet "
            f"{object_name}' in {root} and git reported: {stderr}\n"
            "Run this from inside a git checkout, or pass the checkout "
            "root explicitly instead of relying on discovery."
        )

    def _read_failure_message(stderr: str) -> str:
        return (
            f"ERROR: cannot read tracked content of {path}\n"
            f"_committed_text ran 'git show {object_name}' in {root} and "
            f"git reported: {stderr}\n"
            "Investigate why git could not read an object it just "
            "confirmed exists, then retry."
        )

    exists = run_git(
        ["rev-parse", "--verify", "--quiet", object_name],
        root=root,
        error_type=SecretScanError,
        not_installed_message=_not_installed_message,
        failure_message=_probe_failure_message,
        tolerated_exit_code=1,
    )
    if exists is None:
        return None
    stdout = run_git(
        ["show", object_name],
        root=root,
        error_type=SecretScanError,
        not_installed_message=_not_installed_message,
        failure_message=_read_failure_message,
    )
    try:
        return stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SecretScanError(
            f"ERROR: tracked content of {path} is not valid UTF-8\n"
            f"_committed_text could not decode git object {object_name}: {exc}\n"
            "Fix the tracked file's encoding, then retry."
        ) from exc


def shell_env_example_lines(root: Path) -> tuple[str, ...]:
    """Lines of `root`'s tracked `shell.env.example` present, verbatim, in *both*
    the git index and `HEAD` -- the lines this commit does not introduce or
    change -- or empty when the index does not resolve the path at all (it is
    tracked nowhere, or a staged deletion removed it from the index).

    Intersecting the index and `HEAD` versions, rather than matching on line
    shape (E2-F1-S1-T4 security review round 4), is what makes this exclusion
    set safe: `shell.env` (spec Section 1.7) is documented as seeded by
    `cp shell.env.example shell.env`, so every line the template ships with
    also lands, verbatim, in a fresh `shell.env`, and an untouched template
    line is scaffolding, not a secret a developer typed in -- `shell_env_lines`
    uses this loader's result to tell the two apart. A line a developer stages
    into `shell.env.example` itself, in this same commit, has no counterpart in
    `HEAD` yet, so the intersection never contains it, whatever it looks like:
    an assignment, a comment, or anything else. Comparing shape instead of
    provenance let a real, filled-in value staged into the template -- as a
    plain assignment or hidden behind a `#` -- blind the detector for that
    same value staged anywhere else in the same commit; comparing provenance
    closes that regardless of shape, because no line this commit introduces
    can ever have already been in `HEAD`.

    Reads both objects through `_committed_text`: `:shell.env.example` for the
    index and `HEAD:shell.env.example` for the last commit, neither ever
    falling back to the other or to the working tree. Resolved with
    `repo.example_for(repo.SHELL_ENV)` rather than a hard-coded name, so the
    private-file/example naming convention stays declared in exactly one
    place.

    Raises:
        SecretScanError: if `git` is not on PATH; if `root` is not a git work
            tree or another git failure occurs (`_committed_text` never folds
            that into the same empty result "does not resolve" returns); or if
            a tracked blob this finds does not decode as UTF-8. Treating an
            unreadable source as an empty one would silently narrow the
            exclusion set without telling the operator why.
    """
    path = repo.example_for(repo.SHELL_ENV)
    index_text = _committed_text(root, path, f":{path}")
    if index_text is None:
        return ()
    head_text = _committed_text(root, path, f"HEAD:{path}")
    head_lines = frozenset(_non_blank_lines(head_text)) if head_text is not None else frozenset()
    return tuple(line for line in _non_blank_lines(index_text) if line in head_lines)


def _shell_env_comparison_lines(root: Path) -> tuple[tuple[str, ...], int]:
    """`root`'s `shell.env` non-blank lines with every line the tracked
    `shell.env.example` shares between the index and `HEAD` removed, paired with
    how many lines that removal excluded.

    Shared by `shell_env_lines` (the tuple `run_staged_scan` / `scan_range` hand
    to `source_detectors`) and `run_staged_scan` (the excluded-line count
    `LintReport` / `render_lint_report` surfaces to the operator, E2-F1-S1-T4
    security review round 4 LOW), so both read `shell.env` once and agree on what
    "excluded" means instead of computing the split twice.

    Absence of `shell.env` is the normal state of a fresh clone (spec Section 1.7)
    and contributes zero lines and zero exclusions; an unreadable file that does
    exist is a different condition, so it is not folded into the same empty
    result.

    Raises:
        SecretScanError: if `shell.env` exists but cannot be opened. Treating an
            unreadable source as an empty one would silently narrow the scan
            without telling the operator why.
    """
    path = repo.private_paths(root)[repo.SHELL_ENV]
    if not path.is_file():
        return (), 0
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SecretScanError(
            f"ERROR: cannot read {path}\n"
            f"{path} exists but could not be opened: {exc}\n"
            "Fix the file's permissions, then retry."
        ) from exc
    template_lines = frozenset(shell_env_example_lines(root))
    raw_lines = _non_blank_lines(text)
    compared = tuple(line for line in raw_lines if line not in template_lines)
    return compared, len(raw_lines) - len(compared)


def shell_env_lines(root: Path) -> tuple[str, ...]:
    """Non-blank lines of `root`'s `shell.env` that are not also a line
    `shell_env_example_lines` returns for the tracked `shell.env.example`, or
    empty when `shell.env` is absent.

    Resolved through `repo.private_paths` rather than a new root walk (AC-3.1).
    `shell.env` is gitignored (spec Section 1.7) and never tracked, so this reads
    it straight from the working tree -- the working tree is the only copy that
    exists, unlike `shell_env_example_lines`, which never trusts it.

    A line also returned by `shell_env_example_lines` is excluded from the
    comparison set built here (AC-CODE-001, E2-F1-S1-T4): `shell_env_example_lines`
    only ever returns a line present, verbatim, in both the index and `HEAD`
    version of the tracked template, so a line is excluded because it demonstrably
    predates this commit, never merely because the template happens to repeat that
    exact value some other way. Every one of `run_staged_scan` / `scan_range`
    shares this one loader (via `_shell_env_comparison_lines`), so the exclusion
    cannot be forgotten at one call site while present at another.

    Raises:
        SecretScanError: see `_shell_env_comparison_lines`.
    """
    compared, _excluded_count = _shell_env_comparison_lines(root)
    return compared


@dataclass(frozen=True)
class HostCredsSource:
    """One hostcreds load's outcome: the resolved values plus the printable record.

    `values` holds `(name, value)` pairs whose second element is the
    secret itself: it exists in memory only, feeds the `hostcreds_values`
    argument of `source_detectors`, and never reaches a report, an
    exception message or a log line. `unavailable_names` (credentials
    whose resolution was skipped) and `manifest_present` (whether a
    manifest existed at all) are everything about this load a report may
    print, because a credential name is a label, not a secret.
    """

    values: tuple[tuple[str, str], ...]
    unavailable_names: tuple[str, ...]
    manifest_present: bool


def hostcreds_values(root: Path, runner: hostcreds.Runner) -> HostCredsSource:
    """Every credential `root`'s hostcreds manifest names, resolved live via `runner`.

    Loads the manifest through `devcontainer_config.hostcreds.load_manifest`
    and resolves each spec through `hostcreds.resolve`, both under the
    injected `runner`, so a test drives the whole load with a fake runner
    and never touches the real keychain, the real git credential store,
    aws or any network. An absent manifest is the normal state of a fresh
    clone, not an error: it resolves nothing and reports
    `manifest_present=False`. A manifest that exists but cannot be loaded
    fails the scan, because treating an unreadable manifest as an empty
    one would silently narrow the scan without telling the operator why.

    A `ResolutionError` skips exactly that credential and records its name
    in `unavailable_names`: a scan's availability must not depend on live
    credentials -- an expired SSO session, a keychain item not created
    yet, a source binary not installed -- none of those may block every
    commit, and the report names what it could not check so the gap is
    visible rather than silent. Any other `HostCredsError` (a structural
    failure no manifest-loaded spec can produce) fails the scan rather
    than being skipped, for the same reason a malformed manifest does.

    A resolution that succeeds but yields an empty or whitespace-only
    value is treated the same way as a `ResolutionError` -- skipped, with
    its name recorded in `unavailable_names`: `source_detectors` rejects a
    blank value outright with a `SecretScanError`, and that rejection's
    remedy (remove the entry) names a place this loader's callers cannot
    reach, so the blank value must be resolved away here instead, under the
    same skip-and-name policy.

    Resolved values live in memory only, in this record's `values`: they
    never appear in a report, an exception message or any other printed
    text. The names in `unavailable_names` are labels, safe to print.

    Raises:
        SecretScanError: if the manifest exists but `load_manifest`
            rejects it, or a resolver raises a `HostCredsError` that is
            not a `ResolutionError` -- never for a missing manifest, and
            never for a failed source command.
    """
    if not hostcreds.manifest_path(root).is_file():
        return HostCredsSource(values=(), unavailable_names=(), manifest_present=False)
    try:
        specs = hostcreds.load_manifest(root)
    except hostcreds.HostCredsError as exc:
        raise SecretScanError(
            f"ERROR: cannot load the hostcreds manifest under {root}\n"
            f"hostcreds_values reported: {exc}\n"
            "A manifest that exists but cannot be loaded must not silently "
            "narrow this scan. Fix the manifest (the committed example shows "
            "the expected shape), or remove it, then retry."
        ) from exc
    values: list[tuple[str, str]] = []
    unavailable: list[str] = []
    for spec in specs:
        try:
            resolved = hostcreds.resolve(spec, runner)
        except hostcreds.ResolutionError:
            unavailable.append(spec.name)
            continue
        except hostcreds.HostCredsError as exc:
            raise SecretScanError(
                f"ERROR: cannot resolve the hostcreds credential {spec.name}\n"
                f"hostcreds_values reported: {exc}\n"
                "This is a structural failure, not a failed source command; "
                "fix the manifest entry, then retry."
            ) from exc
        if not resolved.value.strip():
            unavailable.append(spec.name)
            continue
        values.append((spec.name, resolved.value))
    return HostCredsSource(
        values=tuple(values), unavailable_names=tuple(unavailable), manifest_present=True
    )


@dataclass(frozen=True)
class LintReport(StagedScan):
    """The kit's staged result, plus every source's entry count from one `run_staged_scan` call.

    `shell_env_line_count` is `shell_env_lines`' result, which already excludes any line also
    present, verbatim, in both the index and `HEAD` version of the tracked `shell.env.example`: it
    is the count of lines actually compared, not the raw line count of `shell.env` on disk.
    `shell_env_excluded_line_count` is how many lines that exclusion removed:
    `render_lint_report` prints both counts so an operator reading `shell.env lines: 0` can tell a
    genuinely empty `shell.env` apart from one whose entire comparison set the template exclusion
    suppressed, rather than the label alone standing in for a number the report never showed.

    `hostcreds_value_count`, `hostcreds_unavailable_names` and `hostcreds_manifest_present` carry
    the hostcreds load's outcome the same way: how many values were actually compared against,
    which named credentials could not be resolved (names are labels, safe to print, values never
    are), and whether a manifest existed at all, so a rendered `hostcreds values: 0` is
    distinguishable from `hostcreds values: 0 (no manifest)`.
    """

    shell_env_line_count: int
    shell_env_excluded_line_count: int
    hostcreds_value_count: int
    hostcreds_unavailable_names: tuple[str, ...]
    hostcreds_manifest_present: bool


@dataclass(frozen=True)
class RangeReport(RangeScan):
    """The kit's range result, plus the hostcreds load's outcome, as `LintReport` carries it.

    Without the hostcreds fields a skipped entry (an expired SSO session, a missing keychain item)
    would silently narrow a `--range` or pre-push scan; the range report prints the same hostcreds
    line staged mode does, so the gap is visible instead.
    """

    hostcreds_value_count: int
    hostcreds_unavailable_names: tuple[str, ...]
    hostcreds_manifest_present: bool


def _scan_detectors(shell_env: tuple[str, ...], creds: HostCredsSource) -> tuple[Detector, ...]:
    """Every generic detector of the kit, then this repository's two, built from what was loaded.

    `run_staged_scan` and `scan_range` both reach the kit through this helper, so a source added
    here is present in both modes and cannot be wired into one while being forgotten in the other.
    """
    return select_detectors(
        extra=source_detectors(shell_env_lines=shell_env, hostcreds_values=creds.values)
    )


def _load_hostcreds(root: Path) -> HostCredsSource:
    """The hostcreds load, with the production runner wired directly.

    No `runner` parameter threads through `run_staged_scan` or `scan_range`, matching how the
    shell.env loaders are wired, so a test injects through the `hostcreds_values` function or the
    `hostcreds.subprocess_runner` attribute instead of a parameter. The attribute is read on every
    call, so replacing it takes effect.
    """
    return hostcreds_values(root, hostcreds.subprocess_runner)


def run_staged_scan(root: Path) -> LintReport:
    """Scan every path staged for the next commit under `root`; the full report.

    Reads the git index, never the working tree: the kit's `scan_staged` lists what is staged and
    reads each path from the index, so a file edited after being staged is still scanned as it
    will actually be committed. The extra detectors come from the developer's `shell.env` lines
    (template intersection already applied) and the hostcreds values resolved live from the host,
    whose resolved count, unavailable names and manifest presence the report carries so an
    operator can tell "nothing to resolve" apart from "could not resolve" apart from "fresh clone,
    no manifest".

    The work tree is checked before any source is read, so a root that is not a git work tree is
    the first error, not a `shell.env` or manifest problem found on the way. The kit lists the
    staged paths again when it scans; that is one cheap git call, paid so the order is fixed here.
    """
    staged_paths(root)
    shell_env, shell_env_excluded_count = _shell_env_comparison_lines(root)
    creds = _load_hostcreds(root)
    staged = scan_staged(root, _scan_detectors(shell_env, creds))
    return LintReport(
        staged_path_count=staged.staged_path_count,
        findings=staged.findings,
        shell_env_line_count=len(shell_env),
        shell_env_excluded_line_count=shell_env_excluded_count,
        hostcreds_value_count=len(creds.values),
        hostcreds_unavailable_names=creds.unavailable_names,
        hostcreds_manifest_present=creds.manifest_present,
    )


def _render_hostcreds_report_line(
    value_count: int, unavailable_names: tuple[str, ...], manifest_present: bool
) -> str:
    """The `hostcreds values:` context line, written once for both report modes.

    `render_lint_report` (staged mode) and `render_range_report` (range mode) call this with their
    report's hostcreds fields, so the two reports cannot grow different spellings of the same
    fact. The line prints the resolved count, and only when relevant how many named credentials
    could not be resolved or that no manifest existed at all: three states an operator must be able
    to tell apart ("resolved none because there are none to resolve", "resolved none because the
    sources failed", "fresh clone, no manifest") that one bare number could not distinguish.
    Credential names are labels and are printed; values never are.
    """
    if not manifest_present:
        return "  hostcreds values: 0 (no manifest)"
    if unavailable_names:
        unavailable = ", ".join(unavailable_names)
        return (
            f"  hostcreds values: {value_count} "
            f"({len(unavailable_names)} unavailable: {unavailable})"
        )
    return f"  hostcreds values: {value_count}"


def render_lint_report(report: LintReport) -> str:
    """The `[LINT]` report text for `report`: the kit's staged report with two context lines.

    The context names every source and its entry count, even when nothing was staged. The
    `shell.env` line prints both the compared count and how many lines the template exclusion
    removed, so an operator reading `shell.env lines: 0` can tell a genuinely empty `shell.env`
    apart from one whose entire comparison set the tracked `shell.env.example` intersection
    excluded. The hostcreds line comes from `_render_hostcreds_report_line`, the same line range
    mode prints.
    """
    return render_staged_report(
        report,
        context_lines=(
            f"  shell.env lines: {report.shell_env_line_count} "
            f"({report.shell_env_excluded_line_count} template lines excluded)",
            _render_hostcreds_report_line(
                report.hostcreds_value_count,
                report.hostcreds_unavailable_names,
                report.hostcreds_manifest_present,
            ),
        ),
    )


def scan_range(root: Path, revision_range: str) -> RangeReport:
    """Scan every commit in `revision_range`, oldest first; the full range report.

    The same detectors staged mode uses, through the same helper, run over each commit's added
    lines, so no second set exists for history. The hostcreds load outcome travels into the report
    on the same fields `LintReport` carries, so a credential the host could not resolve is named
    by the rendered range report rather than narrowing the scan silently.

    The range is checked before any source is read, so a malformed or unresolvable range is the
    first error, not a `shell.env` or manifest problem found on the way and not a hostcreds
    credential resolved for nothing. The kit lists the commits again when it scans; that is one
    cheap git call, paid so the order is fixed here.

    Raises:
        SecretScanError: the range is malformed or cannot be resolved, a source cannot be loaded,
            or git cannot read a commit.
    """
    commits_in_range(root, revision_range)
    shell_env = shell_env_lines(root)
    creds = _load_hostcreds(root)
    scan = scan_kit_range(root, revision_range, _scan_detectors(shell_env, creds))
    return RangeReport(
        revision_range=scan.revision_range,
        range_base=scan.range_base,
        commit_count=scan.commit_count,
        findings=scan.findings,
        full_history=scan.full_history,
        hostcreds_value_count=len(creds.values),
        hostcreds_unavailable_names=creds.unavailable_names,
        hostcreds_manifest_present=creds.manifest_present,
    )


def render_range_report(report: RangeReport) -> str:
    """The `[LINT]` range report text for `report`: the kit's range report with the hostcreds line.

    A credential the host could not resolve narrows a range scan visibly here too, on the line
    `_render_hostcreds_report_line` writes for staged mode.
    """
    return render_kit_range_report(
        report,
        context_lines=(
            _render_hostcreds_report_line(
                report.hostcreds_value_count,
                report.hostcreds_unavailable_names,
                report.hostcreds_manifest_present,
            ),
        ),
        remedy=_RANGE_REMEDY,
    )
