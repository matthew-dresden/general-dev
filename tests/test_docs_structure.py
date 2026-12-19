"""A document describes the structure it has, and names only what exists.

The Markdown linter runs at its default line length, so the tables that did not
fit in 80 columns became lists. A sentence that still calls such a list a table,
or one of its items a row, a column or a cell, sends a reader looking for
structure that is gone. This module reads every tracked Markdown file for:

- the words row, column and cell in prose. A table line, a fenced block and an
  inline code span are not prose, and a number of columns (`80 columns`) is a
  width, not a structure. The few sentences that describe a table a command
  prints are listed once in `_PRINTED_TABLES`, each with the command, and each
  must still occur in its file, so the list cannot go stale itself;
- a `## Heading` followed by the word table, and the roster called a table,
  which are the forms the converted lists were called by;
- the `make <target>` commands the documents name, which must exist;
- three pins that came out of review: the shape of the `gd-env-doctor` sample
  report, the labels of the mermaid diagrams, and what the lint section of
  `docs/devcontainer.md` says about the two scopes that are narrower than
  "every tracked file".

The scanner is tested on its own first, so a pass is not the scanner finding
nothing.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import hermetic_git_env
from markdown_blocks import collapse

_ROOT = find_root(Path(__file__).resolve().parent)
_TIMEOUT_ENV_VAR = "DOCS_STRUCTURE_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0


def _tracked_markdown() -> list[str]:
    listing = subprocess.run(
        ["git", "-C", str(_ROOT), "ls-files", "-z", "--", "*.md"],
        capture_output=True,
        text=True,
        check=True,
        env=hermetic_git_env(os.environ),
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    ).stdout
    return sorted(name for name in listing.split("\0") if name)


def _read(name: str) -> str:
    return (_ROOT / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The scanner
# ---------------------------------------------------------------------------

_STRUCTURE_WORD = re.compile(r"\b(?:rows?|columns?|cells?)\b", re.IGNORECASE)
# `80 columns` is a width and `column 0` a position; neither is a table's column.
_WIDTH_OR_POSITION = re.compile(r"\b\d+ columns?\b|\bcolumn \d+\b", re.IGNORECASE)
# A list that was a table, still called one: the `## Checks` table, the `## Checks`'s
# table, and the roster table.
_LIST_CALLED_A_TABLE = re.compile(
    r"`##[^`\n]*`(?:'s)?\s+tables?\b" + r"|\broster\s+tables?\b", re.IGNORECASE
)

# The sentences that describe a table a command prints, not a Markdown table. Each is
# matched with any whitespace, line breaks included, between its words.
_PRINTED_TABLES: dict[str, tuple[tuple[str, str], ...]] = {
    "README.md": (("one row per container", "make list-containers prints one per container"),),
}


def _blank_out(text: str, pattern: re.Pattern[str]) -> str:
    """`text` with every match of `pattern` replaced by spaces, line breaks kept."""
    return pattern.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)), text)


def _phrase(words: str) -> re.Pattern[str]:
    return re.compile(r"\s+".join(re.escape(word) for word in words.split()), re.IGNORECASE)


def _prose(text: str) -> str:
    """`text` with fenced blocks, table lines and inline code blanked, line numbers kept."""
    lines: list[str] = []
    fenced = False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            lines.append("")
        elif fenced or line.lstrip().startswith("|"):
            lines.append("")
        else:
            lines.append(line)
    return _blank_out("\n".join(lines), re.compile(r"`[^`\n]*`"))


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def stale_references(name: str, text: str) -> list[str]:
    """Every sentence of `text` that calls a list a table, or names a row, column or cell."""
    for words, _why in _PRINTED_TABLES.get(name, ()):
        text = _blank_out(text, _phrase(words))
    findings = [
        f"{name}:{_line_of(text, match.start())}: {collapse(match.group(0))!r}"
        for match in _LIST_CALLED_A_TABLE.finditer(_blank_out(text, re.compile(r"```.*?```", re.S)))
    ]
    prose = _blank_out(_prose(text), _WIDTH_OR_POSITION)
    findings.extend(
        f"{name}:{_line_of(prose, match.start())}: {match.group(0)!r}"
        for match in _STRUCTURE_WORD.finditer(prose)
    )
    return findings


def _words(findings: list[str]) -> list[str]:
    return [finding.split(": ", 1)[1] for finding in findings]


def test_the_scanner_flags_a_row_a_column_and_a_cell_in_prose() -> None:
    text = "Each row names it.\nThe Drives column says so.\nEvery cell is set.\n"
    assert _words(stale_references("a.md", text)) == ["'row'", "'column'", "'cell'"]


def test_the_scanner_reports_the_line_the_word_is_on() -> None:
    assert stale_references("a.md", "Fine.\n\nThe row is stale.\n") == ["a.md:3: 'row'"]


def test_the_scanner_flags_a_plural_and_a_capital() -> None:
    assert len(stale_references("a.md", "Rows, Columns and CELLS.\n")) == 3


def test_the_scanner_flags_a_list_called_a_table_under_its_heading() -> None:
    findings = stale_references("a.md", "The `## Checks` table and the `## Verdict`'s tables.\n")
    assert _words(findings) == ["'`## Checks` table'", '"`## Verdict`\'s tables"']


def test_the_scanner_flags_the_roster_called_a_table() -> None:
    assert len(stale_references("a.md", "The roster table lists them.\n")) == 1


def test_the_scanner_reads_a_phrase_that_wraps_over_a_line_break() -> None:
    assert len(stale_references("a.md", "See the `## Checks`\ntable here.\n")) == 1


@pytest.mark.parametrize(
    "text",
    [
        "```sh\naz vm list -o table  # the restrictions column\n```\n",
        "| Flow | Row | Column |\n|---|---|---|\n| a | b | c |\n",
        "Run `az vm list -o table` to see it.\n",
        "The `row` and `column` identifiers.\n",
        "A line is at most 80 columns, and a tab starts at column 8.\n",
        "The process table and the route table are not Markdown.\n",
        "A table above, and the Flows table below.\n",
    ],
    ids=["fence", "table", "inline-code", "code-words", "width", "other-tables", "real-tables"],
)
def test_the_scanner_leaves_what_is_not_prose_structure_alone(text: str) -> None:
    assert stale_references("a.md", text) == []


def test_a_printed_table_sentence_is_skipped_only_in_its_own_file() -> None:
    sentence = "It prints one row\nper container.\n"
    assert stale_references("README.md", sentence) == []
    assert stale_references("docs/other.md", sentence) == ["docs/other.md:1: 'row'"]


@pytest.mark.parametrize(("name", "sentences"), sorted(_PRINTED_TABLES.items()))
def test_every_printed_table_sentence_still_occurs_in_its_file(
    name: str, sentences: tuple[tuple[str, str], ...]
) -> None:
    text = _read(name)
    for words, why in sentences:
        assert _phrase(words).search(text), f"{name} no longer says {words!r} ({why})"


@pytest.mark.parametrize("name", _tracked_markdown())
def test_no_document_calls_a_list_a_table_or_names_a_row_column_or_cell(name: str) -> None:
    found = stale_references(name, _read(name))
    assert not found, "stale structure words:\n" + "\n".join(found)


# ---------------------------------------------------------------------------
# The make targets a document names exist
# ---------------------------------------------------------------------------

_TARGET_IN_CODE = re.compile(r"`make ([a-z][a-z0-9-]*)(?![a-z0-9*-])")
_TARGET_IN_FENCE = re.compile(r"(?:^|[$;&|]\s*)make ([a-z][a-z0-9-]*)(?![a-z0-9*-])")


def _named_targets(text: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    fenced = False
    for number, line in enumerate(text.split("\n"), start=1):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        pattern = _TARGET_IN_FENCE if fenced else _TARGET_IN_CODE
        found.extend((number, target) for target in pattern.findall(line.lstrip()))
    return found


def _defined_targets() -> set[str]:
    return set(re.findall(r"^([A-Za-z0-9_.-]+):(?!=)", _read("Makefile"), re.MULTILINE))


def test_the_target_scanner_reads_inline_code_and_fenced_commands() -> None:
    text = "Run `make build` or `make proxy-*`.\n```sh\n$ make test\nmake sure\n```\n"
    assert _named_targets(text) == [(1, "build"), (3, "test")]


@pytest.mark.parametrize(
    "text",
    [
        "Run `make connectt` now.\n",
        "Run `INSTANCE=x make connectt` now.\n",
        "```sh\nINSTANCE=x make connectt\n```\n",
        "Then run make connectt to open it.\n",
    ],
    ids=["inline", "env-prefix-inline", "env-prefix-fenced", "prose"],
)
def test_the_target_scanner_finds_a_misspelled_target_in_every_form(text: str) -> None:
    assert [target for _number, target in _named_targets(text)] == ["connectt"]


def test_the_target_scanner_leaves_the_english_verb_alone() -> None:
    text = "To make sure it works, make the change, make it so and make a plan.\n"
    assert _named_targets(text) == []


@pytest.mark.parametrize("name", _tracked_markdown())
def test_every_make_target_a_document_names_exists(name: str) -> None:
    defined = _defined_targets()
    assert defined, "no Makefile target parsed; this check would pass on nothing"
    missing = [
        f"{name}:{number}: make {target}"
        for number, target in _named_targets(_read(name))
        if target not in defined
    ]
    assert not missing, "targets the Makefile does not define:\n" + "\n".join(missing)


# ---------------------------------------------------------------------------
# The gd-env-doctor sample report keeps the finding first
# ---------------------------------------------------------------------------

_DOCTOR = ".agents/skills/gd-env-doctor/SKILL.md"
_STATUS = re.compile(r"^(?:ok|NOT RUN)\b")


def _section(text: str, heading: str) -> str:
    start = text.index(f"\n{heading}\n") + 1
    following = re.search(r"^## ", text[start + len(heading) :], re.MULTILINE)
    end = start + len(heading) + following.start() if following else len(text)
    return text[start:end]


def _sample_report() -> list[str]:
    section = _section(_read(_DOCTOR), "## Report shape")
    match = re.search(r"```console\n(.*?)\n```", section, re.DOTALL)
    assert match is not None, "the report shape has no console block"
    return match.group(1).split("\n")


def _sample_entries(lines: list[str]) -> list[tuple[str, list[str]]]:
    """Each finding of a sample: the line indented two spaces, and the lines under it."""
    entries: list[tuple[str, list[str]]] = []
    for line in lines:
        indent = len(line) - len(line.lstrip())
        if indent == 2:
            entries.append((line.strip(), []))
        elif indent > 2 and entries:
            entries[-1][1].append(line.strip())
    return entries


def test_the_entry_reader_splits_a_finding_from_the_lines_under_it() -> None:
    lines = ["ENGINE   1 ok", "         (more)", "", "GROUP", "  the finding", "      ok  detail"]
    assert _sample_entries(lines) == [("the finding", ["ok  detail"])]


def test_each_finding_of_the_sample_report_leads_with_its_text() -> None:
    entries = _sample_entries(_sample_report())
    assert len(entries) >= 10, "the sample report shows too few findings to pin its shape"
    for finding, under in entries:
        assert not _STATUS.match(finding), f"the finding line leads with its status: {finding!r}"
        assert under and _STATUS.match(under[0]), (
            f"the line under {finding!r} does not start with its status: {under[:1]}"
        )


def test_step_six_describes_the_shape_the_sample_shows() -> None:
    match = re.search(r"^6\. (.*?)(?=\n\n)", _read(_DOCTOR), re.MULTILINE | re.DOTALL)
    assert match is not None, "the procedure has no step 6"
    step = collapse(match.group(1))
    assert "one line per row" not in step
    assert "on the line under it" in step
    assert step.index("the finding text") < step.index("`ok`")


# ---------------------------------------------------------------------------
# A mermaid label does not break a line inside a plain quoted string
# ---------------------------------------------------------------------------


def _plain_labels_with_a_line_break(diagram: str) -> list[str]:
    """The quoted strings of `diagram` that span lines without being markdown strings."""
    found: list[str] = []
    opened: int | None = None
    for index, character in enumerate(diagram):
        if character != '"':
            continue
        if opened is None:
            opened = index
            continue
        label = diagram[opened + 1 : index]
        opened = None
        markdown_string = label.startswith("`") and label.endswith("`")
        if "\n" in label and not markdown_string:
            found.append(collapse(label))
    return found


def test_the_label_reader_finds_a_plain_string_that_spans_lines() -> None:
    diagram = 'flowchart TD\n  a["one\n      two"]\n  b["fits\\nhere"]\n  c["`md\n   string`"]\n'
    assert _plain_labels_with_a_line_break(diagram) == ["one two"]


def _mermaid_blocks(name: str) -> list[str]:
    return re.findall(r"```mermaid\n(.*?)\n```", _read(name), re.DOTALL)


@pytest.mark.parametrize("name", [n for n in _tracked_markdown() if _mermaid_blocks(n)])
def test_no_mermaid_label_breaks_a_line_inside_a_plain_quoted_string(name: str) -> None:
    broken = [
        label for block in _mermaid_blocks(name) for label in _plain_labels_with_a_line_break(block)
    ]
    assert not broken, f"{name} has labels that span lines in a plain string: {broken}"


# ---------------------------------------------------------------------------
# One owner for each fact
# ---------------------------------------------------------------------------


def test_the_quality_skill_points_at_the_owner_of_the_default_markdown_rules() -> None:
    text = _read(".agents/skills/gd-quality/SKILL.md")
    entry = collapse(text[text.index("- `lint-md`") : text.index("- `lint-spell`")])
    assert "docs/devcontainer.md" in entry
    for repeated in ("80 columns", "standing in for a heading", "heading that repeats"):
        assert repeated not in entry, f"the lint-md entry repeats the owner's fact: {repeated!r}"


def test_the_owner_still_states_the_default_markdown_rules() -> None:
    text = collapse(_read("docs/devcontainer.md"))
    assert "a line is at most 80 columns" in text


def test_the_lint_section_names_the_two_scopes_narrower_than_every_tracked_file() -> None:
    text = _read("docs/devcontainer.md")
    section = collapse(
        text[
            text.index("Every linter runs with its rules intact.") : text.index(
                "Installing is idempotent"
            )
        ]
    )
    assert "bandit" in section and "tests/" in section, "the bandit exclusion is not named"
    assert "#66" in section, "the bandit exclusion of tests/ is not tied to its issue"
    assert "mypy" in section, "the section does not name the scope of the type check"
