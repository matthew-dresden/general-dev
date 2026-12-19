"""Skill lint: frontmatter, roster, and bare-name reference correspondence.

Section 10.2 of `spec/devcontainer-platform.md` names the "Skill lint" suite:
"Frontmatter valid; plugin and marketplace JSON well formed; every `answers`
field covered by a skill and no skill inventing one." The plugin's one manifest,
at the repository root, is linted by `tests/test_release_manifest.py`; this
module covers the rest. Section 5.1 states the
schema side of the same requirement: `devcontainer_config.answers` is the
single source of truth for the interview, a skill asks the questions
declared there and no others, and a test asserts the correspondence in both
directions. Section 4.2.1 and 4.2.2 describe the per-check and
failure-semantics table shape that AC-4.1 (Section 4.2) requires every check
to have a distinct failure message; rule 4 below makes that requirement
machine-checkable at the document level.

The canonical skills home is `.agents/skills/<name>/SKILL.md` (every name
`gd-`-prefixed), the directory the released plugin's root manifest names, so
this module lints that directory against the roster in
`docs/skills.md`.

`check_plugin` is the checker. It takes the canonical skills root, the two
documentation paths and the `answers` module, and
returns a list of findings rather than raising, the same "report everything
at once" contract `answers.validate` already uses (Section 4.2.2's "report
every failing field at once"). It runs five rules, each named below with
the spec section it enforces:

1. Every `SKILL.md` has a delimited frontmatter block with a `name` that is
   non-empty, matches its directory, and matches the roster pattern
   `^gd-[a-z0-9]+(-[a-z0-9]+)*$`, plus a non-empty `description` no longer
   than 1024 characters (opencode's cap) and no longer than 500 characters
   (house style; both limits produce their own finding) (Section 10.2's
   "Frontmatter valid").
2. The skill roster list under `## The roster` in `docs/skills.md` and the
   directories under the canonical skills root are the same set (the roster
   cannot drift from what is installed).
3. A skill declaring `Interview backend: <backend>` has a `## Questions`
   list of `field: prompt` items whose field names, as a set, equal
   `answers.required_fields({"backend": backend, "aws_config_enabled":
   True, "host_proxy": True})` (Section 5.1's bidirectional correspondence),
   and `<backend>` is one of `answers.BACKENDS`.
4. A `## Checks` list has one item per check, each carrying exactly the
   `Prevents`, `Failure message` and `Remedy` labels nested under it, with
   unique check names, unique `Failure message` values, and a non-empty
   `Remedy` label in every item (Section 4.2.1, 4.2.2, AC-4.1's
   distinctness requirement).
5. Every bare `gd-<name>` cross-reference, in any `SKILL.md`, in
   `docs/skills.md`, or in `docs/devcontainer.md`, names a skill present in
   the roster (the reference rule, repointed from the plugin-only
   `/devcontainer:<name>` form to the agent-agnostic bare name; a dangling
   reference is the same defect either way).

The roster, the questions and the checks are lists, not tables, because a
table row that long would not fit the 80-column line the markdown lint
enforces. `markdown_blocks.records` reads them: `- first: second` is an
item with one value, and `- first` with nested `- Header: value` items is one
with several. Their descriptions are folded for the same reason: a
`description` too long for one line is written `description: >-` with its
words on indented lines, and `_read_frontmatter` joins them with single
spaces.

Frontmatter is parsed by `_read_frontmatter`, restricted to scalar
`key: value` lines (a value folded with `>-` or `>` onto indented lines
included) inside the delimited block, and fails loudly (one finding naming
the file and the offending line) on anything else. Section 3.4
requires standard library only unless a dependency is justified in
Section 6, and no dependency is justified for parsing this small a format,
so no YAML package is used.

The negative cases below build synthesized repo trees under `tmp_path`,
using `_default_spec` and `_default_skill` as the single valid baseline and
a `mutate` callable that breaks exactly one rule, and assert the exact
finding text produced. The positive case (`test_real_...`) runs
`check_plugin` over the real repository and asserts an empty list.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import _generated_dir
from devcontainer_config import answers, repo
from markdown_blocks import records, strip_code

# ---------------------------------------------------------------------------
# The checker
# ---------------------------------------------------------------------------

_FRONTMATTER_DELIMITER = "---"
_FRONTMATTER_LINE_PATTERN = re.compile(r"^([A-Za-z0-9_]+):\s*(.*)$")

_SKILL_NAME_PATTERN = re.compile(r"^gd-[a-z0-9]+(-[a-z0-9]+)*$")
# opencode caps skill descriptions at 1024 characters; house style keeps them
# well under a tighter 500-character bound. Both limits are enforced, each
# producing its own finding.
_DESCRIPTION_LIMIT_OPENCODE = 1024
_DESCRIPTION_LIMIT_HOUSE = 500

# The folded-scalar indicators `_read_frontmatter` accepts after a key: the value is
# the indented lines that follow, joined by single spaces.
_FOLDED_INDICATORS = frozenset({">", ">-"})

_ROSTER_HEADING = "## The roster"
# A roster item opens with one token, the skill name; a prose item opens with words.
_ROSTER_NAME_TOKEN = re.compile(r"[\w-]+")
_QUESTIONS_HEADING = "## Questions"
_CHECKS_HEADING = "## Checks"
# The labels nested under each check item of a `## Checks` list.
_CHECKS_FIELDS = frozenset({"Prevents", "Failure message", "Remedy"})

_INTERVIEW_BACKEND_PATTERN = re.compile(r"^Interview backend:\s*(\S+)\s*$", re.MULTILINE)
# A bare cross-reference: `gd-` plus at least one name segment, not preceded
# or followed by a character that would make it a different word or a longer
# name. `gd-<name>` placeholders and a bare `gd-` prefix never match. The shared
# package is named like a skill without being one, so exactly two spellings of
# `gd-kit` are not references: the directory `packages/gd-kit` and the page
# `gd-kit.md`. Every other `gd-` name is still checked, whatever its directory
# or extension, and a bare `gd-kit` in prose still is.
_REFERENCE_PATTERN = re.compile(
    r"""
    (?<![\w-])                      # not the tail of a longer word or name
    (?:(?<!packages/)|(?!gd-kit(?![\w-])))  # not the kit directory: `packages/` then `gd-kit`
    (?!gd-kit\.md\b)                # not the kit page
    gd-[a-z0-9]+(?:-[a-z0-9]+)*     # the name
    (?![\w-])                       # not the head of a longer name
    """,
    re.VERBOSE,
)


def _parse_markdown_table(
    source_path: Path, text: str, header_line: str
) -> tuple[list[dict[str, str]], list[str]]:
    """`(rows, findings)` for the `| a | b |`-style table starting with `header_line`.

    Each returned row dict is keyed by the header row's column names, values
    stripped of surrounding whitespace. Returns `([], [])` when `header_line`
    is not found in `text` at all, since several callers use that to mean
    "this document has no such table" rather than a bug in the document
    under lint.

    A data row whose cell count disagrees with the header's (a missing
    column, or an unescaped `|` inside a cell splitting it into extra ones)
    produces one finding naming `source_path`, the 1-based line number, the
    offending row text and the column-count mismatch, and is excluded from
    the returned rows -- it is never allowed to raise, matching every other
    sub-check in this module (AC-FUNC-001).
    """
    lines = text.splitlines()
    start: int | None = None
    for index, line in enumerate(lines):
        if line.strip() == header_line.strip():
            start = index
            break
    if start is None:
        return [], []
    header_cells = [cell.strip() for cell in lines[start].strip().strip("|").split("|")]
    rows: list[dict[str, str]] = []
    findings: list[str] = []
    for offset, line in enumerate(lines[start + 2 :]):
        if not line.strip().startswith("|"):
            break
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != len(header_cells):
            line_number = start + 3 + offset
            findings.append(
                f"{source_path}: line {line_number}: table row {line.strip()!r} has "
                f"{len(cells)} cell(s), header {header_line.strip()!r} declares "
                f"{len(header_cells)} column(s)"
            )
            continue
        rows.append(dict(zip(header_cells, cells, strict=True)))
    return rows, findings


def _read_text(path: Path) -> tuple[str | None, list[str]]:
    """`(text, findings)`: `text` is `None` exactly when `findings` is non-empty.

    Every read of a repository-authored file (a `SKILL.md` or a document)
    goes through this one function rather than calling `Path.read_text`
    directly, so a file containing bytes that are not valid UTF-8, or one
    that becomes unreadable between the `is_file()` check and the read
    (permissions, a race with a concurrent delete), produces a finding
    naming the path and, for a decode failure, the byte offset -- instead of
    raising and aborting the whole `check_plugin` run (AC-FUNC-001). This is
    the same defect class `_parse_markdown_table`'s `zip(strict=True)` fix
    addressed for malformed table rows, generalized to every text read in
    this module.
    """
    try:
        return path.read_text(encoding="utf-8"), []
    except UnicodeDecodeError as exc:
        return None, [f"{path}: is not valid UTF-8 at byte offset {exc.start}: {exc.reason}"]
    except OSError as exc:
        return None, [f"{path}: could not be read: {exc}"]


def _read_frontmatter(skill_md_path: Path, text: str) -> tuple[dict[str, str] | None, list[str]]:
    """The scalar `key: value` frontmatter block of `text` (already-read `skill_md_path`
    content), or findings explaining why not.

    Restricted to scalar lines inside a `---`-delimited block at the top of
    the file: an absent, unterminated, or non-scalar block each produce
    their own finding naming the file (and, for a non-scalar line, the line
    number and its text) rather than being silently treated as empty
    frontmatter. A value too long for one line is folded: `key: >-` (or `>`)
    followed by indented lines, which are joined with single spaces into the
    value, so a description's length is the length of the text a reader
    gets. An indented line outside a folded value is a non-scalar line.
    `text` is passed in rather than read here so `check_plugin`
    reads each `SKILL.md` exactly once and reports a decode failure exactly
    once, instead of every rule that inspects the file re-reading it and
    each producing its own copy of the same finding.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != _FRONTMATTER_DELIMITER:
        return None, [f"{skill_md_path}: no frontmatter block found (expected '---' delimited)"]

    end: int | None = None
    for index in range(1, len(lines)):
        if lines[index].strip() == _FRONTMATTER_DELIMITER:
            end = index
            break
    if end is None:
        return None, [f"{skill_md_path}: frontmatter block is not terminated with '---'"]

    fields: dict[str, str] = {}
    findings: list[str] = []
    folded_key: str | None = None
    folded_words: list[str] = []

    def close_folded() -> None:
        nonlocal folded_key
        if folded_key is not None:
            fields[folded_key] = " ".join(folded_words)
            folded_key = None
            folded_words.clear()

    for index in range(1, end):
        line = lines[index]
        if not line.strip():
            continue
        if folded_key is not None and line[0] in " \t":
            folded_words.append(line.strip())
            continue
        close_folded()
        match = _FRONTMATTER_LINE_PATTERN.match(line)
        if match is None:
            findings.append(
                f"{skill_md_path}: frontmatter line {index + 1} is not a scalar "
                f"'key: value' pair: {line!r}"
            )
            continue
        value = match.group(2).strip()
        if value in _FOLDED_INDICATORS:
            folded_key = match.group(1)
            continue
        fields[match.group(1)] = value
    close_folded()
    return fields, findings


def _check_frontmatter(skill_md_path: Path, text: str) -> list[str]:
    """Rule 4: a valid frontmatter block -- a `name` that is non-empty, matches the
    directory and the roster pattern, and a `description` that is non-empty
    and within both length limits.
    """
    fields, findings = _read_frontmatter(skill_md_path, text)
    if fields is None:
        return findings

    name = fields.get("name", "")
    if not name:
        findings.append(f"{skill_md_path}: frontmatter 'name' must not be empty")
    else:
        if name != skill_md_path.parent.name:
            findings.append(
                f"{skill_md_path}: frontmatter 'name' is {name!r}, does not match "
                f"the skill directory name {skill_md_path.parent.name!r}"
            )
        if not _SKILL_NAME_PATTERN.match(name):
            findings.append(
                f"{skill_md_path}: frontmatter 'name' is {name!r}, does not match "
                f"the roster pattern {_SKILL_NAME_PATTERN.pattern!r}"
            )

    description = fields.get("description", "")
    if not description:
        findings.append(f"{skill_md_path}: frontmatter 'description' must not be empty")
    else:
        if len(description) > _DESCRIPTION_LIMIT_OPENCODE:
            findings.append(
                f"{skill_md_path}: frontmatter 'description' is {len(description)} "
                f"characters, over the {_DESCRIPTION_LIMIT_OPENCODE}-character limit"
            )
        if len(description) > _DESCRIPTION_LIMIT_HOUSE:
            findings.append(
                f"{skill_md_path}: frontmatter 'description' is {len(description)} "
                f"characters, over the {_DESCRIPTION_LIMIT_HOUSE}-character house limit"
            )

    return findings


def _section(text: str, heading: str) -> str | None:
    """The body of `text`'s `heading` section, up to the next `## ` heading.

    `None` when `text` has no such heading, so a caller can tell "no section"
    from "a section with nothing in it".
    """
    match = re.search(
        rf"^{re.escape(heading)}[ \t]*\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL
    )
    return match.group(1) if match is not None else None


def _roster_names(docs_skills_path: Path, text: str) -> tuple[set[str], list[str]]:
    """`(names, findings)` for `docs_skills_path`'s roster list under `## The roster`.

    `text` is `docs_skills_path`'s already-read content: `check_plugin` reads
    the roster document once (guarded by `_read_text`) and passes the result
    here and to `_check_references`, rather than each caller re-reading the
    file and risking its own copy of a decode-failure finding.

    A roster item is `- <skill name>: <invocation text>`; an item of the
    section whose text before the first colon is not a single name token (prose has spaces) is
    skipped, and a name that breaks the roster pattern is still a roster item,
    so the frontmatter rule reports it once, not twice. An
    item that names a skill and says nothing after it is a finding: the
    invocation text is what the roster is for.
    """
    section = _section(text, _ROSTER_HEADING)
    if section is None:
        return set(), [f"{docs_skills_path}: has no {_ROSTER_HEADING!r} section"]
    names: set[str] = set()
    findings: list[str] = []
    for record in records(section):
        name = strip_code(record.first)
        if not _ROSTER_NAME_TOKEN.fullmatch(name):
            continue
        names.add(name)
        if not record.second:
            findings.append(
                f"{docs_skills_path}: roster item {name!r} has no invocation text after its name"
            )
    return names, findings


def _check_roster(skills_root: Path, docs_skills_path: Path, roster: set[str]) -> list[str]:
    """Rule 5: the roster list's skill names and the canonical skills root's
    directory names are the same set.
    """
    if not docs_skills_path.is_file():
        return [f"{docs_skills_path}: no such file"]

    directories: set[str] = set()
    if skills_root.is_dir():
        directories = {entry.name for entry in skills_root.iterdir() if entry.is_dir()}

    findings: list[str] = []
    for name in sorted(roster - directories):
        findings.append(
            f"{docs_skills_path}: roster names skill '{name}' with no directory at "
            f"{skills_root / name}"
        )
    for name in sorted(directories - roster):
        findings.append(
            f"{skills_root / name}: skill directory has no roster item in {docs_skills_path}"
        )
    return findings


def _check_questions(skill_md_path: Path, text: str, answers_module: Any) -> list[str]:
    """Rule 6: `Interview backend` is valid, and `## Questions`' field names match
    `required_fields`.
    """
    match = _INTERVIEW_BACKEND_PATTERN.search(text)
    if match is None:
        return []
    backend = match.group(1)

    if backend not in answers_module.BACKENDS:
        accepted = ", ".join(sorted(answers_module.BACKENDS))
        return [
            f"{skill_md_path}: 'Interview backend: {backend}' is not one of "
            f"the accepted backends: {accepted}"
        ]

    section = _section(text, _QUESTIONS_HEADING)
    findings: list[str] = []
    declared: set[str] = set()
    for record in records(section) if section is not None else []:
        field_name = strip_code(record.first)
        declared.add(field_name)
        if not record.second:
            findings.append(f"{skill_md_path}: '## Questions' item '{field_name}' has no prompt")
    expected = set(
        answers_module.required_fields(
            {"backend": backend, "aws_config_enabled": True, "host_proxy": True}
        )
    )

    for field_name in sorted(expected - declared):
        findings.append(
            f"{skill_md_path}: '## Questions' list is missing required field "
            f"'{field_name}' for backend '{backend}'"
        )
    for field_name in sorted(declared - expected):
        if field_name not in answers_module.FIELDS_BY_NAME:
            findings.append(
                f"{skill_md_path}: '## Questions' list declares field "
                f"'{field_name}', which is not a field 'answers' declares"
            )
        else:
            findings.append(
                f"{skill_md_path}: '## Questions' list declares field "
                f"'{field_name}', which is not required for backend '{backend}'"
            )
    return findings


def _labels_found(fields: dict[str, str]) -> str:
    return f"labels {sorted(fields)}" if fields else "no labels"


def _check_checks_list(skill_md_path: Path, text: str) -> list[str]:
    """Rule 7: `## Checks` items carry exactly the `_CHECKS_FIELDS` labels, with unique
    check names, unique failure messages, and no empty `Remedy`.

    An item without exactly the expected three labelled fields is a finding naming
    the labels it has (none, for a bare line) and the labels expected, so a check
    whose fields were flattened into prose cannot pass.
    """
    section = _section(text, _CHECKS_HEADING)
    findings: list[str] = []

    seen_names: set[str] = set()
    message_owner: dict[str, str] = {}
    for record in records(section) if section is not None else []:
        name = record.first
        if set(record.fields) != _CHECKS_FIELDS:
            findings.append(
                f"{skill_md_path}: '## Checks' item '{name}' has "
                f"{_labels_found(record.fields)}, expected {sorted(_CHECKS_FIELDS)}"
            )
            continue
        message = record.fields["Failure message"]
        remedy = record.fields["Remedy"]

        if name in seen_names:
            findings.append(f"{skill_md_path}: '## Checks' list has duplicate check name '{name}'")
        else:
            seen_names.add(name)

        if message in message_owner:
            findings.append(
                f"{skill_md_path}: '## Checks' list has duplicate failure message "
                f"'{message}' (items '{message_owner[message]}' and '{name}')"
            )
        else:
            message_owner[message] = name

        if not remedy:
            findings.append(f"{skill_md_path}: '## Checks' item '{name}' has an empty remedy")

    return findings


def _strip_frontmatter(text: str) -> str:
    """`text` with its `---`-delimited frontmatter block removed, for reference scanning.

    Rule 8 polices cross-references, and a `SKILL.md`'s own `name:` in its
    frontmatter is not one: a skill whose name is not yet in the roster (the
    orphan-directory case) must fail the roster rule alone, not also be
    reported as a dangling reference to itself. A file with no frontmatter
    block is returned unchanged -- the frontmatter rule owns that finding.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != _FRONTMATTER_DELIMITER:
        return text
    for index in range(1, len(lines)):
        if lines[index].strip() == _FRONTMATTER_DELIMITER:
            return "\n".join(lines[index + 1 :])
    return text


def _check_references(source_path: Path, text: str, roster: set[str]) -> list[str]:
    """Rule 8: every bare `gd-<name>` reference in `source_path`'s `text` names a
    skill in `roster`.
    """
    findings: list[str] = []
    for name in sorted(set(_REFERENCE_PATTERN.findall(text))):
        if name not in roster:
            findings.append(f"{source_path}: '{name}' references a skill not in the roster")
    return findings


def check_plugin(
    skills_root: Path,
    docs_skills_path: Path,
    docs_devcontainer_path: Path,
    answers_module: Any,
) -> list[str]:
    """Every skill-lint finding for the roster at `skills_root` (spec Section 10.2).

    Never raises on malformed input: every sub-check returns findings rather
    than propagating a parse error, so one call reports every problem found
    across all five rules instead of stopping at the first (AC-FUNC-001).
    No path or field name used to build this roster's identity (the skill
    names, the documentation content) is hardcoded in this function's body;
    every one of those is read from the three paths or `answers_module`
    (AC-FUNC-002).
    """
    findings: list[str] = []

    # Each `SKILL.md` is read exactly once here (guarded by `_read_text`) and
    # the resulting text threaded into every rule that inspects it, so a
    # decode failure produces exactly one finding naming the file instead of
    # one per rule that would otherwise re-read it.
    skill_md_paths = sorted(skills_root.glob("*/SKILL.md")) if skills_root.is_dir() else []
    skill_texts: dict[Path, str] = {}
    for skill_md_path in skill_md_paths:
        text, read_findings = _read_text(skill_md_path)
        if text is None:
            findings.extend(read_findings)
            continue
        skill_texts[skill_md_path] = text
        findings.extend(_check_frontmatter(skill_md_path, text))
        findings.extend(_check_questions(skill_md_path, text, answers_module))
        findings.extend(_check_checks_list(skill_md_path, text))

    docs_text: str | None = None
    if docs_skills_path.is_file():
        docs_text, docs_read_findings = _read_text(docs_skills_path)
        findings.extend(docs_read_findings)

    roster: set[str] = set()
    if docs_text is not None:
        roster, roster_findings = _roster_names(docs_skills_path, docs_text)
        findings.extend(roster_findings)
    findings.extend(_check_roster(skills_root, docs_skills_path, roster))

    reference_sources = [(path, _strip_frontmatter(text)) for path, text in skill_texts.items()]
    if docs_text is not None:
        reference_sources.append((docs_skills_path, docs_text))
    if docs_devcontainer_path.is_file():
        devcontainer_text, devcontainer_read_findings = _read_text(docs_devcontainer_path)
        findings.extend(devcontainer_read_findings)
        if devcontainer_text is not None:
            reference_sources.append((docs_devcontainer_path, devcontainer_text))
    for source_path, text in reference_sources:
        findings.extend(_check_references(source_path, text, roster))

    return findings


# ---------------------------------------------------------------------------
# The one parameterized synthesized-tree builder every negative case uses
# ---------------------------------------------------------------------------


def _default_skill(name: str, backend: str | None) -> dict[str, Any]:
    """A skill dict that passes every rule on its own, for `name` and interview `backend`.

    `backend=None` omits the `Interview backend:` line and the `##
    Questions` list entirely, matching a skill (like `gd-env-doctor` or
    `gd-container-lifecycle`) that asks nothing from `answers.FIELDS` (spec
    Section 4.2's "Asks: Nothing").
    """
    # The description embeds no `gd-` name: the reference rule (rule 5)
    # treats every bare `gd-<name>` in the file as a cross-reference, and a
    # default skill whose description echoed its own name would make the
    # name-mutation cases below fail for a reference reason instead of the
    # frontmatter reason each isolates.
    skill: dict[str, Any] = {
        "frontmatter": {"name": name, "description": "A skill that passes every rule."},
        "checks": [
            ("check-one", "prevents one bad thing", "failure message one", "remedy one"),
            ("check-two", "prevents another bad thing", "failure message two", "remedy two"),
        ],
        "extra_body": "",
    }
    if backend is None:
        skill["interview_backend"] = None
        skill["questions"] = []
    else:
        fields = answers.required_fields(
            {"backend": backend, "aws_config_enabled": True, "host_proxy": True}
        )
        skill["interview_backend"] = backend
        skill["questions"] = [(field_name, f"Prompt for {field_name}") for field_name in fields]
    return skill


def _default_spec() -> dict[str, Any]:
    """The full valid file-content spec for one synthesized `<tmp_path>/checkout` tree.

    Every negative case in this file starts from this same spec, mutates
    exactly one thing, writes it with `_write_tree`, and asserts the one
    finding that mutation produces -- rather than each rule growing its own
    fixture-tree builder (Approach step 12).
    """
    return {
        "skills": {},
        "roster": [],
        "docs_extra": "",
        "docs_raw": None,
        "devcontainer_docs_extra": "",
    }


def _render_skill_md(skill: dict[str, Any]) -> str:
    if "raw" in skill:
        return str(skill["raw"])

    lines = [_FRONTMATTER_DELIMITER]
    for key, value in skill["frontmatter"].items():
        lines.append(f"{key}: {value}")
    lines.append(_FRONTMATTER_DELIMITER)
    lines.append("")

    if skill.get("interview_backend"):
        lines.append(f"Interview backend: {skill['interview_backend']}")
        lines.append("")
        lines.append(_QUESTIONS_HEADING)
        lines.append("")
        for field_name, prompt in skill["questions"]:
            lines.append(f"- {field_name}: {prompt}")
        lines.append("")

    lines.append(_CHECKS_HEADING)
    lines.append("")
    for check_name, prevents, message, remedy in skill["checks"]:
        lines.append(f"- {check_name}")
        lines.append(f"  - Prevents: {prevents}")
        lines.append(f"  - Failure message: {message}")
        lines.append(f"  - Remedy: {remedy}".rstrip())
    lines.append("")

    extra_body = skill.get("extra_body", "")
    if extra_body:
        lines.append(str(extra_body))

    return "\n".join(lines)


def _render_docs(roster: list[str], extra: str) -> str:
    lines = ["# Synthesized skills", "", _ROSTER_HEADING, ""]
    for name in roster:
        lines.append(f"- {name}: `{name}`")
    lines.append("")
    if extra:
        lines.append(extra)
    return "\n".join(lines)


def _write_tree(tmp_path: Path, spec: dict[str, Any]) -> tuple[Path, Path, Path]:
    """Serialize `spec` (built from `_default_spec`, then mutated) under a fresh `tmp_path` root.

    Returns `(skills_root, docs_skills_path, docs_devcontainer_path)`.

    `spec["docs_raw"]`, when not `None`, is written verbatim as
    `docs/skills.md` instead of being built from `spec["roster"]` and
    `spec["docs_extra"]` via `_render_docs`, mirroring the per-skill `"raw"`
    escape hatch `_render_skill_md` already provides. This is what lets a
    negative case write a roster item `_render_docs`'s one-name-per-item loop
    cannot produce.
    """
    root = _generated_dir(tmp_path, "checkout")
    skills_root = root / ".agents" / "skills"

    for skill_name, skill in spec["skills"].items():
        skill_dir = skills_root / skill_name
        skill_dir.mkdir(parents=True, exist_ok=True)
        skill_md_path = skill_dir / "SKILL.md"
        if "raw_bytes" in skill:
            skill_md_path.write_bytes(bytes(skill["raw_bytes"]))
        else:
            skill_md_path.write_text(_render_skill_md(skill), encoding="utf-8")

    docs_skills_path = root / "docs" / "skills.md"
    docs_skills_path.parent.mkdir(parents=True, exist_ok=True)
    docs_text = (
        spec["docs_raw"]
        if spec.get("docs_raw") is not None
        else _render_docs(spec["roster"], spec["docs_extra"])
    )
    docs_skills_path.write_text(docs_text, encoding="utf-8")

    docs_devcontainer_path = root / "docs" / "devcontainer.md"
    devcontainer_extra = spec["devcontainer_docs_extra"]
    docs_devcontainer_path.write_text(
        "# Synthesized devcontainer internals\n"
        + (f"\n{devcontainer_extra}" if devcontainer_extra else ""),
        encoding="utf-8",
    )

    return skills_root, docs_skills_path, docs_devcontainer_path


def _lint(tmp_path: Path, mutate: Callable[[dict[str, Any]], None]) -> list[str]:
    """Build the default spec, apply `mutate` in place, write it, and return the findings."""
    spec = _default_spec()
    mutate(spec)
    skills_root, docs_skills_path, docs_devcontainer_path = _write_tree(tmp_path, spec)
    return check_plugin(skills_root, docs_skills_path, docs_devcontainer_path, answers)


# ---------------------------------------------------------------------------
# Rule 1: SKILL.md frontmatter
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("frontmatter_key", "frontmatter_value", "skill_directory", "expected_substrings"),
    [
        pytest.param(
            "description",
            "",
            "gd-sample",
            ("'description' must not be empty",),
            id="empty-description",
        ),
        pytest.param(
            "name",
            "",
            "gd-sample",
            ("frontmatter 'name' must not be empty",),
            id="empty-name",
        ),
        pytest.param(
            "name",
            "gd-wrong-name",
            "gd-sample",
            ("'name' is 'gd-wrong-name'", "'gd-sample'"),
            id="name-not-matching-directory",
        ),
        pytest.param(
            "name",
            "sample",
            "sample",
            ("does not match the roster pattern",),
            id="name-without-gd-prefix",
        ),
    ],
)
def test_skill_md_frontmatter_field_is_a_finding(
    tmp_path: Path,
    frontmatter_key: str,
    frontmatter_value: str,
    skill_directory: str,
    expected_substrings: tuple[str, ...],
) -> None:
    """One default-otherwise-valid `SKILL.md` frontmatter field mutated in turn produces
    exactly one finding naming the file and the broken field (AC-TEST-004).
    """

    def mutate(spec: dict[str, Any]) -> None:
        skill = _default_skill("gd-sample", backend="local")
        skill["frontmatter"][frontmatter_key] = frontmatter_value
        spec["skills"][skill_directory] = skill
        spec["roster"] = [skill_directory]

    findings = _lint(tmp_path, mutate)
    assert len(findings) == 1
    assert "SKILL.md" in findings[0]
    for substring in expected_substrings:
        assert substring in findings[0]


@pytest.mark.parametrize(
    ("description_length", "expected_findings", "expected_substrings"),
    [
        pytest.param(
            _DESCRIPTION_LIMIT_HOUSE + 1,
            1,
            (
                f"over the {_DESCRIPTION_LIMIT_HOUSE}-character house limit",
                f"'description' is {_DESCRIPTION_LIMIT_HOUSE + 1} characters",
            ),
            id="over-house-limit-only",
        ),
        pytest.param(
            _DESCRIPTION_LIMIT_OPENCODE + 1,
            2,
            (
                f"over the {_DESCRIPTION_LIMIT_OPENCODE}-character limit",
                f"over the {_DESCRIPTION_LIMIT_HOUSE}-character house limit",
            ),
            id="over-opencode-limit",
        ),
    ],
)
def test_skill_md_description_over_a_limit_is_a_distinct_finding(
    tmp_path: Path,
    description_length: int,
    expected_findings: int,
    expected_substrings: tuple[str, ...],
) -> None:
    """Each description limit produces its own finding: a description over the house
    limit but under opencode's cap trips one rule, and one over opencode's cap
    trips both, never collapsing into a single fabricated count.
    """

    def mutate(spec: dict[str, Any]) -> None:
        skill = _default_skill("gd-sample", backend=None)
        skill["frontmatter"]["description"] = "d" * description_length
        spec["skills"]["gd-sample"] = skill
        spec["roster"] = ["gd-sample"]

    findings = _lint(tmp_path, mutate)
    assert len(findings) == expected_findings
    assert "SKILL.md" in findings[0]
    for substring in expected_substrings:
        assert any(substring in finding for finding in findings)
    if expected_findings == 2:
        assert findings[0] != findings[1]


def test_skill_md_description_at_each_limit_passes(tmp_path: Path) -> None:
    """A description of exactly the house limit produces no length finding: the
    limits are inclusive maxima, not exclusive thresholds.
    """

    def mutate(spec: dict[str, Any]) -> None:
        skill = _default_skill("gd-sample", backend=None)
        skill["frontmatter"]["description"] = "d" * _DESCRIPTION_LIMIT_HOUSE
        spec["skills"]["gd-sample"] = skill
        spec["roster"] = ["gd-sample"]

    findings = _lint(tmp_path, mutate)
    assert findings == []


@pytest.mark.parametrize(
    ("raw", "expected_substrings"),
    [
        pytest.param(
            "# No frontmatter here\n\nJust prose.\n",
            ("no frontmatter block found",),
            id="no-delimiter",
        ),
        pytest.param(
            "---\nname: gd-sample\ndescription: d\n",
            ("not terminated with '---'",),
            id="unterminated",
        ),
        pytest.param(
            "---\n"
            "name: gd-sample\n"
            "description: The gd-sample skill.\n"
            "not-a-scalar-line\n"
            "---\n\n" + _CHECKS_HEADING + "\n\n"
            "- c\n  - Prevents: p\n  - Failure message: m\n  - Remedy: r\n",
            ("is not a scalar 'key: value' pair", "not-a-scalar-line"),
            id="non-scalar-line",
        ),
        pytest.param(
            "---\nname: gd-sample\ndescription: d\n  stray continuation\n---\n",
            ("is not a scalar 'key: value' pair", "stray continuation"),
            id="indented-line-outside-a-folded-value",
        ),
    ],
)
def test_skill_md_raw_frontmatter_defect_is_a_finding(
    tmp_path: Path, raw: str, expected_substrings: tuple[str, ...]
) -> None:
    """A hand-authored `SKILL.md` whose frontmatter block is malformed at the raw-text
    level (absent, unterminated, or containing a non-scalar line) produces exactly one
    finding naming the file (AC-TEST-004).
    """

    def mutate(spec: dict[str, Any]) -> None:
        spec["skills"]["gd-sample"] = {"raw": raw}
        spec["roster"] = ["gd-sample"]

    findings = _lint(tmp_path, mutate)
    assert len(findings) == 1
    assert "SKILL.md" in findings[0]
    for substring in expected_substrings:
        assert substring in findings[0]


def test_skill_md_with_non_utf8_bytes_is_a_finding(tmp_path: Path) -> None:
    """A `SKILL.md` that is not valid UTF-8 produces one finding naming the file and
    the decode position, rather than `check_plugin` raising `UnicodeDecodeError`
    (AC-FUNC-001).
    """

    def mutate(spec: dict[str, Any]) -> None:
        spec["skills"]["gd-sample"] = {
            "raw_bytes": b"---\nname: gd-sample\ndescription: bad byte \xff here\n---\n"
        }
        spec["roster"] = ["gd-sample"]

    findings = _lint(tmp_path, mutate)
    assert len(findings) == 1
    assert "SKILL.md" in findings[0]
    assert "is not valid UTF-8" in findings[0]


def test_skill_md_unreadable_is_a_finding(tmp_path: Path) -> None:
    """A `SKILL.md` that exists but cannot be read (a permissions failure, distinct
    from a decode failure) produces one finding naming the path, exercising
    `_read_text`'s `except OSError` arm rather than its `UnicodeDecodeError` arm.
    """
    spec = _default_spec()
    spec["skills"]["gd-sample"] = _default_skill("gd-sample", backend=None)
    spec["roster"] = ["gd-sample"]
    skills_root, docs_skills_path, docs_devcontainer_path = _write_tree(tmp_path, spec)
    skill_md_path = skills_root / "gd-sample" / "SKILL.md"
    skill_md_path.chmod(0o000)

    try:
        findings = check_plugin(skills_root, docs_skills_path, docs_devcontainer_path, answers)
    finally:
        skill_md_path.chmod(0o644)

    assert len(findings) == 1
    assert str(skill_md_path) in findings[0]
    assert "could not be read" in findings[0]


# ---------------------------------------------------------------------------
# Rule 2: roster vs. canonical skills/ directories
# ---------------------------------------------------------------------------


def test_roster_item_with_no_directory_is_a_finding(tmp_path: Path) -> None:
    def mutate(spec: dict[str, Any]) -> None:
        spec["roster"] = ["gd-ghost-skill"]

    findings = _lint(tmp_path, mutate)
    assert len(findings) == 1
    assert "roster names skill 'gd-ghost-skill' with no directory" in findings[0]


def test_directory_with_no_roster_item_is_a_finding(tmp_path: Path) -> None:
    def mutate(spec: dict[str, Any]) -> None:
        spec["skills"]["gd-orphan-skill"] = _default_skill("gd-orphan-skill", backend=None)
        spec["roster"] = []

    findings = _lint(tmp_path, mutate)
    assert len(findings) == 1
    assert "gd-orphan-skill" in findings[0]
    assert "has no roster item" in findings[0]


def test_missing_docs_path_is_a_finding(tmp_path: Path) -> None:
    """A wrong `docs_skills_path` produces exactly `_check_roster`'s 'no such file'
    finding.

    `_roster_names` itself is silent on a missing path (`set(), []`) because
    `_check_roster` already owns that finding; this pins that the two
    branches agree rather than the reference check (rule 5) silently seeing
    an empty roster and reporting nothing.
    """
    skills_root, docs_skills_path, docs_devcontainer_path = _write_tree(tmp_path, _default_spec())
    missing_docs_path = docs_skills_path.parent / "does-not-exist.md"

    findings = check_plugin(skills_root, missing_docs_path, docs_devcontainer_path, answers)
    assert len(findings) == 1
    assert str(missing_docs_path) in findings[0]
    assert "no such file" in findings[0]


# ---------------------------------------------------------------------------
# Rule 3: Interview backend / ## Questions correspondence
# ---------------------------------------------------------------------------


def _questions_list_missing_required_field_mutate(spec: dict[str, Any]) -> None:
    skill = _default_skill("gd-sample", backend="local")
    skill["questions"] = [
        (name, prompt) for name, prompt in skill["questions"] if name != "developer_name"
    ]
    spec["skills"]["gd-sample"] = skill
    spec["roster"] = ["gd-sample"]


def _questions_list_invented_field_mutate(spec: dict[str, Any]) -> None:
    skill = _default_skill("gd-sample", backend="local")
    skill["questions"].append(("not_a_real_field", "Prompt for not_a_real_field"))
    spec["skills"]["gd-sample"] = skill
    spec["roster"] = ["gd-sample"]


def test_questions_list_missing_a_required_field_is_a_finding(tmp_path: Path) -> None:
    findings = _lint(tmp_path, _questions_list_missing_required_field_mutate)
    assert len(findings) == 1
    assert "missing required field 'developer_name'" in findings[0]
    assert "backend 'local'" in findings[0]


def test_questions_list_with_invented_field_is_a_finding(tmp_path: Path) -> None:
    findings = _lint(tmp_path, _questions_list_invented_field_mutate)
    assert len(findings) == 1
    assert "declares field 'not_a_real_field'" in findings[0]
    assert "not a field 'answers' declares" in findings[0]


def test_questions_list_with_field_not_required_for_backend_is_a_finding(tmp_path: Path) -> None:
    """A field `answers` declares, but that is not required for the declared backend,
    is a third distinct finding from both the missing-required-field and the
    invented-field cases (a `local`-backend skill has no business asking a
    `remote_*` field).
    """

    def mutate(spec: dict[str, Any]) -> None:
        skill = _default_skill("gd-sample", backend="local")
        skill["questions"].append(("remote_instance_id", "Prompt for remote_instance_id"))
        spec["skills"]["gd-sample"] = skill
        spec["roster"] = ["gd-sample"]

    findings = _lint(tmp_path, mutate)
    assert len(findings) == 1
    assert "declares field 'remote_instance_id'" in findings[0]
    assert "not required for backend 'local'" in findings[0]
    assert "not a field 'answers' declares" not in findings[0]


def test_missing_and_invented_field_findings_are_distinct(tmp_path: Path) -> None:
    missing_findings = _lint(tmp_path, _questions_list_missing_required_field_mutate)
    invented_findings = _lint(tmp_path, _questions_list_invented_field_mutate)
    assert len(missing_findings) == 1
    assert len(invented_findings) == 1
    assert missing_findings != invented_findings
    assert missing_findings[0] != invented_findings[0]


def test_interview_backend_outside_backends_is_a_finding(tmp_path: Path) -> None:
    def mutate(spec: dict[str, Any]) -> None:
        skill = _default_skill("gd-sample", backend="local")
        skill["interview_backend"] = "quantum"
        spec["skills"]["gd-sample"] = skill
        spec["roster"] = ["gd-sample"]

    findings = _lint(tmp_path, mutate)
    assert len(findings) == 1
    assert "'Interview backend: quantum' is not one of" in findings[0]
    assert "local" in findings[0]
    assert "remote" in findings[0]


# ---------------------------------------------------------------------------
# Rule 4: ## Checks list
# ---------------------------------------------------------------------------


def test_checks_list_duplicate_check_name_is_a_finding(tmp_path: Path) -> None:
    def mutate(spec: dict[str, Any]) -> None:
        skill = _default_skill("gd-doctor", backend=None)
        skill["checks"] = [
            ("dup-check", "prevents one", "message one", "remedy one"),
            ("dup-check", "prevents two", "message two", "remedy two"),
        ]
        spec["skills"]["gd-doctor"] = skill
        spec["roster"] = ["gd-doctor"]

    findings = _lint(tmp_path, mutate)
    assert any("duplicate check name 'dup-check'" in finding for finding in findings)
    assert not any("duplicate failure message" in finding for finding in findings)
    assert not any("empty remedy" in finding for finding in findings)


def test_checks_list_duplicate_failure_message_is_a_finding(tmp_path: Path) -> None:
    def mutate(spec: dict[str, Any]) -> None:
        skill = _default_skill("gd-doctor", backend=None)
        skill["checks"] = [
            ("check-a", "prevents one", "shared message", "remedy one"),
            ("check-b", "prevents two", "shared message", "remedy two"),
        ]
        spec["skills"]["gd-doctor"] = skill
        spec["roster"] = ["gd-doctor"]

    findings = _lint(tmp_path, mutate)
    assert any("duplicate failure message 'shared message'" in finding for finding in findings)
    assert not any("duplicate check name" in finding for finding in findings)
    assert not any("empty remedy" in finding for finding in findings)


def test_checks_list_empty_remedy_is_a_finding(tmp_path: Path) -> None:
    def mutate(spec: dict[str, Any]) -> None:
        skill = _default_skill("gd-doctor", backend=None)
        skill["checks"] = [
            ("check-a", "prevents one", "message one", ""),
            ("check-b", "prevents two", "message two", "remedy two"),
        ]
        spec["skills"]["gd-doctor"] = skill
        spec["roster"] = ["gd-doctor"]

    findings = _lint(tmp_path, mutate)
    assert len(findings) == 1
    assert "'## Checks' item 'check-a' has an empty remedy" in findings[0]


# ---------------------------------------------------------------------------
# Rule 5: bare gd-<name> references
# ---------------------------------------------------------------------------


def test_skill_md_reference_to_unknown_skill_is_a_finding(tmp_path: Path) -> None:
    def mutate(spec: dict[str, Any]) -> None:
        skill = _default_skill("gd-doctor", backend=None)
        skill["extra_body"] = "Run `gd-no-such-skill` first."
        spec["skills"]["gd-doctor"] = skill
        spec["roster"] = ["gd-doctor"]

    findings = _lint(tmp_path, mutate)
    assert len(findings) == 1
    assert "SKILL.md" in findings[0]
    assert "'gd-no-such-skill' references a skill not in the roster" in findings[0]


def test_docs_roster_reference_to_unknown_skill_is_a_finding(tmp_path: Path) -> None:
    def mutate(spec: dict[str, Any]) -> None:
        spec["docs_extra"] = "See also `gd-no-such-skill` for details."

    findings = _lint(tmp_path, mutate)
    assert len(findings) == 1
    assert "skills.md" in findings[0]
    assert "'gd-no-such-skill' references a skill not in the roster" in findings[0]


def test_devcontainer_docs_reference_to_unknown_skill_is_a_finding(tmp_path: Path) -> None:
    """The plugin-facing document is a rule-8 source alongside the roster: a
    dangling bare name there strands the same reader, so it gets the same
    finding rather than an exemption.
    """

    def mutate(spec: dict[str, Any]) -> None:
        spec["devcontainer_docs_extra"] = "See also `gd-no-such-skill` for details."

    findings = _lint(tmp_path, mutate)
    assert len(findings) == 1
    assert "devcontainer.md" in findings[0]
    assert "'gd-no-such-skill' references a skill not in the roster" in findings[0]


@pytest.mark.parametrize(
    "prose",
    [
        pytest.param("The gd- prefix marks every roster skill.", id="bare-prefix"),
        pytest.param("Invoke `gd-<name>` for the chosen backend.", id="placeholder"),
        pytest.param(
            "A skill id is gd- followed by lowercase segments.", id="bare-prefix-no-segment"
        ),
    ],
)
def test_reference_pattern_ignores_non_name_forms(tmp_path: Path, prose: str) -> None:
    """A bare `gd-` prefix, a `gd-<name>` placeholder, and a `gd-`-containing word
    that is not a name segment pattern each produce no finding: the rule
    polices names, not every appearance of the letters.
    """

    def mutate(spec: dict[str, Any]) -> None:
        skill = _default_skill("gd-doctor", backend=None)
        skill["extra_body"] = prose
        spec["skills"]["gd-doctor"] = skill
        spec["roster"] = ["gd-doctor"]

    findings = _lint(tmp_path, mutate)
    assert findings == []


# ---------------------------------------------------------------------------
# Cross-cutting: never raises, and the real repository is clean
# ---------------------------------------------------------------------------


def _roster_item_without_invocation_text_mutate(spec: dict[str, Any]) -> None:
    """A roster item that names a skill and says nothing after it.

    `_render_docs` always emits `- name: `name``, so this uses `docs_raw` to
    write an item it could never produce -- the input class a hand-authored
    roster item is most likely to get wrong.
    """
    spec["docs_raw"] = "\n".join(
        ["# Synthesized skills", "", _ROSTER_HEADING, "", "- gd-doctor", ""]
    )


def _checks_item_missing_a_label_mutate(spec: dict[str, Any]) -> None:
    """A `## Checks` item with a `Prevents` and a `Failure message` label but no `Remedy`."""
    raw = "\n".join(
        [
            _FRONTMATTER_DELIMITER,
            "name: gd-doctor",
            "description: The gd-doctor skill.",
            _FRONTMATTER_DELIMITER,
            "",
            _CHECKS_HEADING,
            "",
            "- check-a",
            "  - Prevents: prevents a",
            "  - Failure message: message",
            "",
        ]
    )
    spec["skills"]["gd-doctor"] = {"raw": raw}
    spec["roster"] = ["gd-doctor"]


def _checks_item_with_no_labels_mutate(spec: dict[str, Any]) -> None:
    """A `## Checks` item that is a bare line: no `Prevents`, `Failure message` or `Remedy`."""
    raw = "\n".join(
        [
            _FRONTMATTER_DELIMITER,
            "name: gd-doctor",
            "description: The gd-doctor skill.",
            _FRONTMATTER_DELIMITER,
            "",
            _CHECKS_HEADING,
            "",
            "- check-a",
            "",
        ]
    )
    spec["skills"]["gd-doctor"] = {"raw": raw}
    spec["roster"] = ["gd-doctor"]


def _question_without_a_prompt_mutate(spec: dict[str, Any]) -> None:
    """A `## Questions` item that names a field and asks nothing."""
    skill = _default_skill("gd-sample", backend="local")
    skill["questions"][0] = (skill["questions"][0][0], "")
    spec["skills"]["gd-sample"] = skill
    spec["roster"] = ["gd-sample"]


def _no_roster_section_mutate(spec: dict[str, Any]) -> None:
    """A roster document with no `## The roster` heading at all."""
    spec["docs_raw"] = "# Synthesized skills\n\nNo roster here.\n"


@pytest.mark.parametrize(
    ("mutate", "expected_substrings"),
    [
        pytest.param(
            _roster_item_without_invocation_text_mutate,
            ("skills.md", "roster item 'gd-doctor'", "no invocation text"),
            id="roster-item-without-invocation-text",
        ),
        pytest.param(
            _checks_item_missing_a_label_mutate,
            (
                "SKILL.md",
                "'## Checks' item 'check-a'",
                "['Failure message', 'Prevents']",
                "expected ['Failure message', 'Prevents', 'Remedy']",
            ),
            id="checks-item-missing-a-label",
        ),
        pytest.param(
            _checks_item_with_no_labels_mutate,
            (
                "SKILL.md",
                "'## Checks' item 'check-a'",
                "has no labels",
                "expected ['Failure message', 'Prevents', 'Remedy']",
            ),
            id="checks-item-with-no-labels",
        ),
        pytest.param(
            _question_without_a_prompt_mutate,
            ("SKILL.md", "'## Questions' item", "has no prompt"),
            id="question-without-a-prompt",
        ),
        pytest.param(
            _no_roster_section_mutate,
            ("skills.md", "has no '## The roster' section"),
            id="no-roster-section",
        ),
    ],
)
def test_checker_never_raises_on_malformed_input(
    tmp_path: Path,
    mutate: Callable[[dict[str, Any]], None],
    expected_substrings: tuple[str, ...],
) -> None:
    findings = _lint(tmp_path, mutate)
    assert isinstance(findings, list)
    assert all(isinstance(finding, str) for finding in findings)
    assert len(findings) > 0
    for substring in expected_substrings:
        assert any(substring in finding for finding in findings), (
            f"expected a finding containing {substring!r}, got {findings}"
        )


# ---------------------------------------------------------------------------
# Folded frontmatter values
# ---------------------------------------------------------------------------

_SKILL_PATH = Path("gd-sample") / "SKILL.md"


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        pytest.param(
            "name: gd-sample\ndescription: >-\n  First words\n  and the rest.\n",
            {"name": "gd-sample", "description": "First words and the rest."},
            id="folded-strip",
        ),
        pytest.param(
            "description: >\n  First\n  second\nname: gd-sample\n",
            {"description": "First second", "name": "gd-sample"},
            id="folded-then-another-key",
        ),
        pytest.param(
            "description: >-\n  one\n\n  two\nname: x\n",
            {"description": "one two", "name": "x"},
            id="blank-line-inside-a-folded-value",
        ),
        pytest.param(
            "name: gd-sample\ndescription: plain value\n",
            {"name": "gd-sample", "description": "plain value"},
            id="plain-scalar",
        ),
        pytest.param(
            "description: >-\n",
            {"description": ""},
            id="folded-with-no-lines",
        ),
    ],
)
def test_a_folded_frontmatter_value_is_joined_with_single_spaces(
    block: str, expected: dict[str, str]
) -> None:
    fields, findings = _read_frontmatter(_SKILL_PATH, f"---\n{block}---\n")

    assert findings == []
    assert fields == expected


def test_a_literal_block_scalar_is_not_a_supported_frontmatter_value() -> None:
    """Only `>` and `>-` fold; `|` keeps newlines, which a one-line value cannot hold."""
    fields, findings = _read_frontmatter(
        _SKILL_PATH, "---\nname: gd-sample\ndescription: |\n  kept\n  lines\n---\n"
    )

    assert fields == {"name": "gd-sample", "description": "|"}
    assert any("is not a scalar 'key: value' pair" in finding for finding in findings)
    assert any("kept" in finding for finding in findings)


def test_a_folded_description_is_measured_after_it_is_joined(tmp_path: Path) -> None:
    """The length limits apply to the text a reader gets, not to any one wrapped line."""
    words = ["w" * 99] * 6
    folded = "\n".join(f"  {word}" for word in words)
    joined_length = len(" ".join(words))
    raw = f"---\nname: gd-sample\ndescription: >-\n{folded}\n---\n"
    assert joined_length > _DESCRIPTION_LIMIT_HOUSE

    def mutate(spec: dict[str, Any]) -> None:
        spec["skills"]["gd-sample"] = {"raw": raw}
        spec["roster"] = ["gd-sample"]

    findings = _lint(tmp_path, mutate)

    assert len(findings) == 1
    assert f"'description' is {joined_length} characters" in findings[0]
    assert f"over the {_DESCRIPTION_LIMIT_HOUSE}-character house limit" in findings[0]


def test_a_folded_description_within_the_limit_passes(tmp_path: Path) -> None:
    raw = "---\nname: gd-sample\ndescription: >-\n  A short\n  folded value.\n---\n"

    def mutate(spec: dict[str, Any]) -> None:
        spec["skills"]["gd-sample"] = {"raw": raw}
        spec["roster"] = ["gd-sample"]

    assert _lint(tmp_path, mutate) == []


def test_checker_returns_no_findings_for_an_all_valid_tree(tmp_path: Path) -> None:
    def mutate(spec: dict[str, Any]) -> None:
        spec["skills"]["gd-sample"] = _default_skill("gd-sample", backend="local")
        spec["skills"]["gd-doctor"] = _default_skill("gd-doctor", backend=None)
        spec["roster"] = ["gd-sample", "gd-doctor"]

    findings = _lint(tmp_path, mutate)
    assert findings == []


def test_real_repository_has_no_findings() -> None:
    """Rules 1 through 5 hold over the real checkout: the canonical roster at
    `.agents/skills`, the roster list in `docs/skills.md`, and the two
    documents that carry bare-name references all agree. This is also the
    suite a later work unit observes fail the moment it adds a roster entry
    before adding the directory (or vice versa), and observes pass once both
    land together.
    """
    root = repo.find_root(Path(__file__).resolve().parent)
    skills_root = root / ".agents" / "skills"
    findings = check_plugin(
        skills_root,
        root / "docs" / "skills.md",
        root / "docs" / "devcontainer.md",
        answers,
    )
    assert findings == []


@pytest.mark.parametrize(
    "text",
    [
        "the package lives in packages/gd-kit",
        "see `packages/gd-kit/src/gd_kit` for the code",
        "[the kit](gd-kit.md) and docs/gd-kit.md",
        "an absolute link ../docs/gd-kit.md#modules",
    ],
)
def test_the_kit_directory_and_page_are_not_skill_references(text: str) -> None:
    assert _REFERENCE_PATTERN.findall(text) == []


@pytest.mark.parametrize(
    ("text", "names"),
    [
        pytest.param("packages/gd-other/src", ["gd-other"], id="another-package-directory"),
        pytest.param("see docs/gd-other.md", ["gd-other"], id="another-page"),
        pytest.param("the gd-kit package", ["gd-kit"], id="kit-named-as-a-skill-in-prose"),
        pytest.param("packages/gd-kit-extra", ["gd-kit-extra"], id="longer-kit-name-directory"),
        pytest.param("see gd-kit-extra.md", ["gd-kit-extra"], id="longer-kit-name-page"),
        pytest.param("gd-kit.mdx", ["gd-kit"], id="another-extension"),
        pytest.param("run gd-help then gd-quality", ["gd-help", "gd-quality"], id="skills"),
        pytest.param("/gd-quality", ["gd-quality"], id="slash-prefixed-skill"),
    ],
)
def test_every_other_gd_name_is_still_a_skill_reference(text: str, names: list[str]) -> None:
    assert _REFERENCE_PATTERN.findall(text) == names
