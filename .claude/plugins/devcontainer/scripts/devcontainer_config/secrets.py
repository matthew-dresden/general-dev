"""What only this repository knows about secrets: the two sources the kit's scanner is
given.

`gd_kit.secrets_scan` owns the generic detectors, their selection by name, and the
staged-index and commit-range scans. Two more detectors need what only this repository
holds, so they are built here and handed to the kit as extra detectors:

- the value of every keychain secret a profile declares (whole when the value holds no
  newline, per maximal newline-free segment of at least twelve characters otherwise);
- any line also present in the developer's own `shell.env`, excluding a line that also
  appears, verbatim, in both the git index and `HEAD` version of the tracked
  `shell.env.example`: a line this commit does not introduce or change. A line a
  developer stages into `shell.env.example` itself, whatever its shape (an assignment, a
  comment, anything), has no counterpart in `HEAD` yet, so it can never enter that
  exclusion set and can never blind the detector for that same value leaking anywhere
  else in the same commit.

There is no ignore list and no suppression mechanism, here or in the kit. A finding is
either real, and fixed, or a false positive, which needs human approval per `CLAUDE.md`.

`shell_env_example_lines`, `shell_env_lines` and `profile_secret_values` are the impure
shell around the two detectors. `shell_env_example_lines` reads both the git index and
`HEAD` (never the working tree: only tracked `shell.env.example` content can suppress a
`shell-env-line` finding) and keeps only the lines present in both; intersecting the
two, rather than trusting either alone or matching on line shape, means a developer who
stages a real, filled-in value into `shell.env.example` itself cannot suppress that same
value leaking anywhere else in the same commit. `shell_env_lines` reads the developer's
gitignored `shell.env` from disk. `profile_secret_values` reads every profile under
`GD_PROFILES_DIR` and resolves the keychain secrets each declares live from this
machine, on the machine the scan runs on, each item once however many profiles declare
it. When the variable is not set no profile is read, nothing is asked of the keychain,
and the report says `0 profiles`. A profile that is not valid, a profile whose secrets
cannot be read as credentials, a folder that holds a `profile.json` under a name the
schema refuses, and a profiles folder that cannot be read fail the scan, naming the
profile, the folder or the variable: those are structure, as a malformed manifest was. A
declared secret the keychain cannot give, or gives blank, does not fail it. It is
skipped and recorded by its label `<profile>/<NAME>` only, because a scan's availability
must not depend on live credentials (an item not stored yet, on a second machine or
before `make creds-init PROFILE=<name>`, must not block every commit), and the report
line names every label it could not check so the gap is visible and not silent. Every
profile is read before any value is, so a scan that fails on a profile asks the keychain
for nothing. Resolved values live in memory only: they reach the detector, never a
report, a log line or an exception message. None of these raise on a caller's behalf
silently: an unreadable or undecodable source of structure is a `SecretScanError`, never
an empty result standing in for one.

`run_staged_scan` and `scan_range` compose the loaders with the kit's scans into a
`LintReport` and a `RangeReport`, which extend the kit's results with how many of each
source were compared, and `render_lint_report` and `render_range_report` hand those
counts to the kit's renderers as context lines, so the text `make lint-secrets` prints
is the kit's report with those lines between its counts and its findings.
"""

from __future__ import annotations

import os
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from gd_kit.gitcmd import run_git
from gd_kit.profile import Profile, ProfileError, load_profile
from gd_kit.profile.redaction import credential_kind, quoted
from gd_kit.profile.validate import name_problems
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

from devcontainer_config import hostcreds, profile_select, repo

# The number of leading characters of a redacted match that are safe to print, for the
# two credential-bearing detectors below; the kit's own detectors declare theirs beside
# their patterns.
_REDACTED_SAFE_PREFIX_LEN = 4

# The way out of a range finding this repository names beside the kit's rebase hint: the
# kit names none of its own, because which one is right belongs to the repository that
# runs the scan.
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
    return tuple(
        segment for segment in segments if len(segment) >= _HOSTCREDS_SEGMENT_MIN_LEN
    )


@dataclass(frozen=True)
class HostCredsValueDetector:
    """A detector that matches when `line` contains a resolved hostcreds value.

    The values are `(name, value)` pairs injected by `profile_secret_values`, never
    discovered here: this record stays a pure comparison.

    Returns the credential's name plus the word "value", never any part of the value
    itself, not even a prefix, so a finding names which credential leaked while a
    redacted render cannot disclose what it leaked. The name is a label, not a secret,
    but it travels the same withheld-prefix rendering as every other credential-bearing
    finding so no render path ever special-cases printing more of a match.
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
                    "A blank name cannot name the credential a finding reports. Remove "
                    "the "
                    "blank entry from the hostcreds values passed to source_detectors."
                )
            if not value.strip():
                raise SecretScanError(
                    "ERROR: hostcreds_values contains a blank value\n"
                    f"Index {index} (name {name!r}) has an empty or whitespace-only "
                    "value.\n"
                    "A blank value is a substring of nearly every scanned line, "
                    "turning the "
                    "hostcreds-value detector into a permanent denial. Remove the "
                    "blank entry "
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

    Comparison is a single membership test against `shell_env_lines`, not a
    per-character search, because the thing being detected is line identity, not a
    substring shape. `shell_env_lines` has already been filtered before it reaches this
    detector, so a line that also appears, verbatim, in both the index and `HEAD`
    version of the tracked `shell.env.example` is never a member here; this detector
    matches only a value a developer actually typed in, including one a developer stages
    into `shell.env.example` itself: that value has no counterpart in `HEAD` yet, so it
    is never excluded, whatever shape it takes.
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
                    "A blank entry would compare equal to every scanned line, turning "
                    "the "
                    "shell-env-line detector into a permanent denial. Remove the blank "
                    "entry "
                    "from the shell.env lines passed to source_detectors."
                )

    def find(self, line: str) -> str | None:
        return line if line in self.shell_env_lines else None


def source_detectors(
    *, shell_env_lines: tuple[str, ...], hostcreds_values: tuple[tuple[str, str], ...]
) -> tuple[Detector, ...]:
    """The two detectors this repository adds to the kit's: hostcreds values, then
    `shell.env`.

    Both arguments are required with no default, so a caller cannot omit a source
    without the omission being visible in the call itself.

    Raises:
        SecretScanError: a `shell.env` line is blank, or a hostcreds entry has a blank
            name or value. Each would match nearly every scanned line.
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
    head_lines = (
        frozenset(_non_blank_lines(head_text)) if head_text is not None else frozenset()
    )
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
    exist, or one that a folder without search permission keeps the disk from
    looking up, is a different condition, so it is not folded into the same empty
    result.

    Raises:
        SecretScanError: if `shell.env` cannot be looked up or opened. Treating an
            unreadable source as an empty one would silently narrow the scan
            without telling the operator why.
    """
    path = repo.private_paths(root)[repo.SHELL_ENV]
    try:
        if not profile_select.is_file(path):
            return (), 0
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SecretScanError(
            f"ERROR: cannot read {path}\n"
            f"{path} could not be looked up or opened: {exc}\n"
            "Fix the permissions of the file and of the folders above it, then retry."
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
class ProfileSecrets:
    """What one read of the profiles' secrets found: the values, the profile count and
    the gaps.

    `values` holds `(label, value)` pairs whose second element is the secret itself: it
    exists in memory only, feeds the `hostcreds_values` argument of `source_detectors`,
    and never reaches a report, an exception message or a log line. The label is
    `<profile>/<NAME>`. `profile_count` and `unavailable_names` (the labels of the
    declared secrets whose value could not be read or was blank, so they were skipped)
    are everything about the load a report may print, because a label is not a secret.
    """

    values: tuple[tuple[str, str], ...]
    profile_count: int
    unavailable_names: tuple[str, ...]


def _folder_label(name: str) -> str:
    """`profiles/<name>`, with a name that holds a character that does not print, or
    that looks like a credential, quoted or withheld as every message of a profile
    quotes one."""
    shown = (
        name if name.isprintable() and credential_kind(name) is None else quoted(name)
    )
    return f"{profile_select.PROFILES_FOLDER}/{shown}"


def _folders_a_profile_cannot_be(root: Path, usable: Collection[str]) -> list[str]:
    """One message for each folder of `root`'s `profiles` that holds a `profile.json`
    and is not one of the `usable` profiles: the folders `known_profiles` leaves out for
    their names.

    A folder with such a name was listed and scanned before the schema refused it, and
    one with an upper-case letter never was, so a secret only that profile declares is
    not compared and the report says nothing of it. The message says what the schema
    says of the name.

    Raises:
        SecretScanError: a folder cannot be looked into, so whether it holds a profile
            is unknown.
    """
    folder = root / profile_select.PROFILES_FOLDER
    refused: list[str] = []
    for name in sorted(entry.name for entry in folder.iterdir()):
        if name in usable:
            continue
        try:
            holds_a_profile = profile_select.is_file(
                folder / name / profile_select.PROFILE_FILENAME
            )
        except OSError as exc:
            raise SecretScanError(
                f"ERROR: {_folder_label(name)} cannot be read, so the scan cannot tell "
                "whether it "
                f"holds a profile: {exc.strerror or type(exc).__name__}\n"
                "Make the folder readable, or move it out of the repository "
                f"{profile_select.PROFILES_DIR_ENV} names, then retry."
            ) from exc
        if holds_a_profile:
            problems = "\n".join(name_problems(name))
            refused.append(
                f"ERROR: {_folder_label(name)} holds a "
                f"{profile_select.PROFILE_FILENAME}, but its "
                "name cannot be a profile's, so its secrets cannot be checked "
                f"for\n{problems}"
            )
    return refused


def _profiles_under(profiles_dir: str) -> list[Profile]:
    """Every profile `profiles_dir` holds, each loaded and valid.

    Raises:
        SecretScanError: the folder cannot be read as a profiles repository, a folder
            holds a profile under a name the schema refuses, or a profile in it is not
            valid, naming the variable, the folder or the profile.
    """
    try:
        names = profile_select.known_profiles(profiles_dir)
    except profile_select.ProfileSelectError as exc:
        raise SecretScanError(
            f"ERROR: {profile_select.PROFILES_DIR_ENV} cannot be read, so the secrets "
            "of the "
            f"profiles cannot be checked for\n{exc}\n"
            f"Point {profile_select.PROFILES_DIR_ENV} at your profiles repository, or "
            "unset it "
            "to scan without profiles."
        ) from exc
    root = Path(profiles_dir)
    refused = _folders_a_profile_cannot_be(root, names)
    if refused:
        raise SecretScanError(
            "\n".join(refused)
            + "\nRename each folder to a name a profile can have, or move it "
            f"out of {profile_select.PROFILES_FOLDER}/, then retry."
        )
    profiles: list[Profile] = []
    for name in names:
        file = (
            root
            / profile_select.PROFILES_FOLDER
            / name
            / profile_select.PROFILE_FILENAME
        )
        try:
            profiles.append(load_profile(file))
        except ProfileError as exc:
            raise SecretScanError(
                f"ERROR: the profile {name} cannot be read, so its secrets cannot be "
                "checked for\n"
                f"{exc}\n"
                f"Fix the profile (make profile-check PROFILE_FILE={file}), then retry."
            ) from exc
    return profiles


def profile_secret_values(
    profiles_dir: str | None, runner: hostcreds.Runner
) -> ProfileSecrets:
    """The value of every keychain secret a profile under `profiles_dir` declares, via
    `runner`.

    `profiles_dir` is the value of `GD_PROFILES_DIR`. Not set, or set to nothing, is no
    profile at all and asks nothing of the keychain. Otherwise every profile is loaded
    first, then each item is read once however many profiles declare it, under the
    injected `runner`, so a test drives the whole load with a fake and never touches the
    real keychain. Only a keychain secret is read: an exported AWS session is not a
    secret a profile declares, and reading it would make an SSO login part of a commit.

    A secret the keychain cannot give, or gives blank, is skipped, and its label is
    recorded in `unavailable_names` once for every profile that declares the item: a
    scan's availability must not depend on live credentials, so an item not stored yet
    must not block every commit, and the report names what it could not check so the gap
    is visible. The label is never a value.

    Raises:
        SecretScanError: `profiles_dir` cannot be read, a profile is not valid, a
            profile's secrets cannot be read as credentials, or a resolution fails for a
            reason that is not a failed source command. The message names the variable,
            the profile or the secret, and never a value.
    """
    if not profiles_dir:
        return ProfileSecrets(values=(), profile_count=0, unavailable_names=())
    profiles = _profiles_under(profiles_dir)
    values: list[tuple[str, str]] = []
    unavailable: list[str] = []
    read: dict[tuple[str, ...], str | None] = {}
    for profile in profiles:
        try:
            specs = hostcreds.specs_from_profile(profile, repo.PROJECT_NAME)
        except hostcreds.HostCredsError as exc:
            raise SecretScanError(
                f"ERROR: the secrets of the profile {profile.name} cannot be read as "
                "credentials\n"
                f"{exc}\nFix the profile, then retry."
            ) from exc
        for spec in specs:
            if spec.source != hostcreds.SOURCE_KEYCHAIN:
                continue
            item = hostcreds.keychain_find_argv(spec)
            label = f"{profile.name}/{spec.name}"
            first_read = item not in read
            if first_read:
                read[item] = _secret_value(profile, spec, runner)
            value = read[item]
            if value is None:
                unavailable.append(label)
            elif first_read:
                values.append((label, value))
    return ProfileSecrets(
        values=tuple(values),
        profile_count=len(profiles),
        unavailable_names=tuple(unavailable),
    )


def _secret_value(
    profile: Profile, spec: hostcreds.CredentialSpec, runner: hostcreds.Runner
) -> str | None:
    """The value of one declared secret, or `None` when it cannot be checked for.

    A source command that failed (the item is not in the keychain, `security` is not
    installed) and a blank value are both `None`: the secret is skipped and named, not a
    failure. A blank value is skipped here because `source_detectors` rejects one
    outright, and its remedy names a place this loader's callers cannot reach.

    Raises:
        SecretScanError: the resolution failed for a reason that is not a failed source
            command, which a spec built from a valid profile cannot produce. It names
            the profile and the secret, and nothing the keychain answered with.
    """
    try:
        value = hostcreds.resolve(spec, runner).value
    except hostcreds.ResolutionError:
        return None
    except hostcreds.HostCredsError as exc:
        raise SecretScanError(
            f"ERROR: the secret {spec.name} of the profile {profile.name} cannot be "
            "resolved\n"
            f"{exc}\nThis is a structural failure, not a failed source command. Fix "
            "the profile, "
            "then retry."
        ) from exc
    return value if value.strip() else None


@dataclass(frozen=True)
class LintReport(StagedScan):
    """The kit's staged result, plus every source's entry count from one
    `run_staged_scan` call.

    `shell_env_line_count` is `shell_env_lines`' result, which already excludes any line
    also present, verbatim, in both the index and `HEAD` version of the tracked
    `shell.env.example`: it is the count of lines actually compared, not the raw line
    count of `shell.env` on disk. `shell_env_excluded_line_count` is how many lines that
    exclusion removed: `render_lint_report` prints both counts so an operator reading
    `shell.env lines: 0` can tell a genuinely empty `shell.env` apart from one whose
    entire comparison set the template exclusion suppressed, rather than the label alone
    standing in for a number the report never showed.

    `hostcreds_value_count`, `hostcreds_profile_count` and `hostcreds_unavailable_names`
    carry the profiles' load the same way: how many values were actually compared
    against, how many profiles held them and which declared secrets were skipped, so a
    rendered `hostcreds values: 0 (0 profiles)` is distinguishable from a profile that
    declares no secret and from one whose secrets the keychain could not give.
    """

    shell_env_line_count: int
    shell_env_excluded_line_count: int
    hostcreds_value_count: int
    hostcreds_profile_count: int
    hostcreds_unavailable_names: tuple[str, ...]


@dataclass(frozen=True)
class RangeReport(RangeScan):
    """The kit's range result, plus the profiles' load, as `LintReport` carries it.

    The range report prints the same hostcreds line staged mode does, so how many values
    and profiles a `--range` or pre-push scan compared against, and which secrets it
    could not check, is visible, not assumed.
    """

    hostcreds_value_count: int
    hostcreds_profile_count: int
    hostcreds_unavailable_names: tuple[str, ...]


def _scan_detectors(
    shell_env: tuple[str, ...], creds: ProfileSecrets
) -> tuple[Detector, ...]:
    """Every generic detector of the kit, then this repository's two, built from what
    was loaded.

    `run_staged_scan` and `scan_range` both reach the kit through this helper, so a
    source added here is present in both modes and cannot be wired into one while being
    forgotten in the other.
    """
    return select_detectors(
        extra=source_detectors(shell_env_lines=shell_env, hostcreds_values=creds.values)
    )


def _load_profile_secrets() -> ProfileSecrets:
    """The profiles' secrets, with the production runner and the process environment
    wired directly.

    No `runner` or folder parameter threads through `run_staged_scan` or `scan_range`,
    matching how the shell.env loaders are wired, so a test injects through the
    `profile_secret_values` function, the `hostcreds.subprocess_runner` attribute or the
    environment instead of a parameter. The attribute and the variable are read on every
    call, so replacing either takes effect.
    """
    return profile_secret_values(
        os.environ.get(profile_select.PROFILES_DIR_ENV), hostcreds.subprocess_runner
    )


def run_staged_scan(root: Path) -> LintReport:
    """Scan every path staged for the next commit under `root`; the full report.

    Reads the git index, never the working tree: the kit's `scan_staged` lists what is
    staged and reads each path from the index, so a file edited after being staged is
    still scanned as it will actually be committed. The extra detectors come from the
    developer's `shell.env` lines (template intersection already applied) and the
    secrets of the profiles resolved live from the host, whose count, the number of
    profiles that held them and the labels of the secrets it could not read the report
    carries so an operator can tell "nothing declared" apart from "no profile read" and
    from "could not read".

    The work tree is checked before any source is read, so a root that is not a git work
    tree is the first error, not a `shell.env` or profile problem found on the way. The
    kit lists the staged paths again when it scans; that is one cheap git call, paid so
    the order is fixed here.
    """
    staged_paths(root)
    shell_env, shell_env_excluded_count = _shell_env_comparison_lines(root)
    creds = _load_profile_secrets()
    staged = scan_staged(root, _scan_detectors(shell_env, creds))
    return LintReport(
        staged_path_count=staged.staged_path_count,
        findings=staged.findings,
        shell_env_line_count=len(shell_env),
        shell_env_excluded_line_count=shell_env_excluded_count,
        hostcreds_value_count=len(creds.values),
        hostcreds_profile_count=creds.profile_count,
        hostcreds_unavailable_names=creds.unavailable_names,
    )


def _render_hostcreds_report_line(
    value_count: int, profile_count: int, unavailable_names: tuple[str, ...]
) -> str:
    """The `hostcreds values:` context line, written once for both report modes.

    `render_lint_report` (staged mode) and `render_range_report` (range mode) call this
    with their report's fields, so the two reports cannot grow different spellings of
    the same fact. The line prints how many values were compared and how many profiles
    they came from, which is `0 profiles` when `GD_PROFILES_DIR` is not set, and, only
    when there are any, how many declared secrets could not be checked and their labels:
    "compared none because there is none to compare" and "compared none because the
    keychain could not give them" are states an operator must tell apart, which one bare
    number could not. Labels are names and are printed; values never are.
    """
    noun = "profile" if profile_count == 1 else "profiles"
    if not unavailable_names:
        return f"  hostcreds values: {value_count} ({profile_count} {noun})"
    return (
        f"  hostcreds values: {value_count} ({profile_count} {noun}, "
        f"{len(unavailable_names)} unavailable: {', '.join(unavailable_names)})"
    )


def render_lint_report(report: LintReport) -> str:
    """The `[LINT]` report text for `report`: the kit's staged report with two context
    lines.

    The context names every source and its entry count, even when nothing was staged.
    The `shell.env` line prints both the compared count and how many lines the template
    exclusion removed, so an operator reading `shell.env lines: 0` can tell a genuinely
    empty `shell.env` apart from one whose entire comparison set the tracked
    `shell.env.example` intersection excluded. The hostcreds line comes from
    `_render_hostcreds_report_line`, the same line range mode prints.
    """
    return render_staged_report(
        report,
        context_lines=(
            f"  shell.env lines: {report.shell_env_line_count} "
            f"({report.shell_env_excluded_line_count} template lines excluded)",
            _render_hostcreds_report_line(
                report.hostcreds_value_count,
                report.hostcreds_profile_count,
                report.hostcreds_unavailable_names,
            ),
        ),
    )


def scan_range(root: Path, revision_range: str) -> RangeReport:
    """Scan every commit in `revision_range`, oldest first; the full range report.

    The same detectors staged mode uses, through the same helper, run over each commit's
    added lines, so no second set exists for history. The profiles' load travels into
    the report on the same fields `LintReport` carries, so how many values were compared
    against is in the rendered range report.

    The range is checked before any source is read, so a malformed or unresolvable range
    is the first error, not a `shell.env` or profile problem found on the way and not a
    secret read for nothing. The kit lists the commits again when it scans; that is one
    cheap git call, paid so the order is fixed here.

    Raises:
        SecretScanError: the range is malformed or cannot be resolved, a source cannot
            be loaded, or git cannot read a commit.
    """
    commits_in_range(root, revision_range)
    shell_env = shell_env_lines(root)
    creds = _load_profile_secrets()
    scan = scan_kit_range(root, revision_range, _scan_detectors(shell_env, creds))
    return RangeReport(
        revision_range=scan.revision_range,
        range_base=scan.range_base,
        commit_count=scan.commit_count,
        findings=scan.findings,
        full_history=scan.full_history,
        hostcreds_value_count=len(creds.values),
        hostcreds_profile_count=creds.profile_count,
        hostcreds_unavailable_names=creds.unavailable_names,
    )


def render_range_report(report: RangeReport) -> str:
    """The `[LINT]` range report text for `report`: the kit's range report with the
    hostcreds line.

    How many values and profiles a range scan compared against, and which secrets it
    could not check, is on the line `_render_hostcreds_report_line` writes for staged
    mode.
    """
    return render_kit_range_report(
        report,
        context_lines=(
            _render_hostcreds_report_line(
                report.hostcreds_value_count,
                report.hostcreds_profile_count,
                report.hostcreds_unavailable_names,
            ),
        ),
        remedy=_RANGE_REMEDY,
    )
