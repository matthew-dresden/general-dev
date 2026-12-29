"""A document describes the structure it has, and names only what exists.

The Markdown linter runs at its default line length, so the tables that did not
fit in 80 columns became lists. A sentence that still calls such a list a table,
or one of its items a row, a column or a cell, sends a reader looking for
structure that is gone. This module reads every tracked Markdown file for:

- the words row, column and cell in prose. A table line, a fenced block and an
  inline code span are not prose, and a number of columns (`80 columns`) is a
  width, not a structure. The few sentences that describe a table a command
  prints, or a table the document itself keeps, are listed once in
  `_ALLOWED_PHRASES`, each with its reason, and each must still occur in its
  file, so the list cannot go stale itself;
- a `## Heading` followed by the word table, and the roster called a table,
  which are the forms the converted lists were called by;
- the `make <target>` commands the documents name, which must exist. The English
  words that can follow `make` are two lists: the function words, shown by a unit
  case each, and the words the documents use, each of which must still follow
  `make` somewhere;
- three pins that came out of review: the shape of the `gd-env-doctor` sample
  report, the labels of the mermaid diagrams, and what the lint section of
  `docs/devcontainer.md` says about the one rule scoped narrower than
  "every tracked file" (the `assert_used` plugin, for the tests tree).

The scanner is tested on its own first, so a pass is not the scanner finding
nothing.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import tracked_files
from markdown_blocks import collapse

_ROOT = find_root(Path(__file__).resolve().parent)
_TIMEOUT_ENV_VAR = "DOCS_STRUCTURE_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0


def _tracked_markdown() -> list[str]:
    timeout = read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    return tracked_files(_ROOT, "*.md", timeout=timeout)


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

# The exact phrases that may use row, column or cell in prose, each with the reason, per
# file: a table a command prints, or a table the document itself still holds. Each is
# matched with any whitespace, line breaks included, between its words, in its own file
# only, and `missing_phrases` fails when one no longer occurs, so an exemption cannot
# outlive its text.
_AllowedPhrases = dict[str, tuple[tuple[str, str], ...]]
_ALLOWED_PHRASES: _AllowedPhrases = {
    "README.md": (
        ("one row per container", "make list-containers prints one per container"),
    ),
}


def _blank_out(text: str, pattern: re.Pattern[str]) -> str:
    """`text` with every match of `pattern` replaced by spaces, line breaks kept."""
    return pattern.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)), text)


def _phrase(words: str) -> re.Pattern[str]:
    return re.compile(
        r"\s+".join(re.escape(word) for word in words.split()), re.IGNORECASE
    )


def _prose(text: str) -> str:
    """`text` with fenced blocks, table lines and inline code blanked, line numbers
    kept."""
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


def stale_references(
    name: str, text: str, allowed: _AllowedPhrases = _ALLOWED_PHRASES
) -> list[str]:
    """Every sentence of `text` that calls a list a table, or names a row, column or
    cell.

    The phrases `allowed` maps to `name` are left out, and no other file's are.
    """
    for words, _why in allowed.get(name, ()):
        text = _blank_out(text, _phrase(words))
    findings = [
        f"{name}:{_line_of(text, match.start())}: {collapse(match.group(0))!r}"
        for match in _LIST_CALLED_A_TABLE.finditer(
            _blank_out(text, re.compile(r"```.*?```", re.S))
        )
    ]
    prose = _blank_out(_prose(text), _WIDTH_OR_POSITION)
    findings.extend(
        f"{name}:{_line_of(prose, match.start())}: {match.group(0)!r}"
        for match in _STRUCTURE_WORD.finditer(prose)
    )
    return findings


def _words(findings: list[str]) -> list[str]:
    return [finding.split(": ", 1)[1] for finding in findings]


def missing_phrases(
    allowed: _AllowedPhrases, read: Callable[[str], str] = _read
) -> list[str]:
    """Each `file: phrase` of `allowed` that `read(file)` no longer contains."""
    return [
        f"{name}: {words}"
        for name, phrases in sorted(allowed.items())
        for words, _why in phrases
        if not _phrase(words).search(read(name))
    ]


def test_the_scanner_flags_a_row_a_column_and_a_cell_in_prose() -> None:
    text = "Each row names it.\nThe Drives column says so.\nEvery cell is set.\n"
    assert _words(stale_references("a.md", text)) == ["'row'", "'column'", "'cell'"]


def test_the_scanner_reports_the_line_the_word_is_on() -> None:
    assert stale_references("a.md", "Fine.\n\nThe row is stale.\n") == ["a.md:3: 'row'"]


def test_the_scanner_flags_a_plural_and_a_capital() -> None:
    assert len(stale_references("a.md", "Rows, Columns and CELLS.\n")) == 3


def test_the_scanner_flags_a_list_called_a_table_under_its_heading() -> None:
    findings = stale_references(
        "a.md", "The `## Checks` table and the `## Verdict`'s tables.\n"
    )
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
    ids=[
        "fence",
        "table",
        "inline-code",
        "code-words",
        "width",
        "other-tables",
        "real-tables",
    ],
)
def test_the_scanner_leaves_what_is_not_prose_structure_alone(text: str) -> None:
    assert stale_references("a.md", text) == []


def test_a_printed_table_sentence_is_skipped_only_in_its_own_file() -> None:
    sentence = "It prints one row\nper container.\n"
    assert stale_references("README.md", sentence) == []
    assert stale_references("docs/other.md", sentence) == ["docs/other.md:1: 'row'"]


_FLOWS_SENTENCE = "Add a row to the Flows table above."
_FLOWS_PHRASES: _AllowedPhrases = {
    "docs/skills.md": (
        (_FLOWS_SENTENCE, "the Flows table is a table this document keeps"),
    )
}
_DOCUMENT_WITH_A_REAL_TABLE = (
    "| Flow | Drives |\n|---|---|\n| a | b |\n\n" + _FLOWS_SENTENCE + "\n"
)


def test_prose_about_a_real_table_is_accepted_only_where_its_phrase_is_mapped() -> None:
    text = _DOCUMENT_WITH_A_REAL_TABLE
    assert stale_references("docs/skills.md", text, _FLOWS_PHRASES) == []
    assert stale_references("docs/other.md", text, _FLOWS_PHRASES) == [
        "docs/other.md:5: 'row'"
    ]
    assert stale_references("docs/skills.md", text, {}) == ["docs/skills.md:5: 'row'"]
    reworded = text.replace("Add a row", "Insert a row")
    assert stale_references("docs/skills.md", reworded, _FLOWS_PHRASES) == [
        "docs/skills.md:5: 'row'"
    ]


def test_the_table_lines_of_a_document_are_never_prose() -> None:
    assert (
        stale_references("docs/other.md", _DOCUMENT_WITH_A_REAL_TABLE.split("\n\n")[0])
        == []
    )


def test_a_mapped_phrase_that_the_file_no_longer_says_is_reported() -> None:
    present = {"docs/skills.md": "Intro.\n" + _FLOWS_SENTENCE + "\n"}
    assert missing_phrases(_FLOWS_PHRASES, present.__getitem__) == []
    gone = {"docs/skills.md": "Intro.\nAdd a line to the Flows table above.\n"}
    assert missing_phrases(_FLOWS_PHRASES, gone.__getitem__) == [
        f"docs/skills.md: {_FLOWS_SENTENCE}"
    ]


def test_every_mapped_phrase_still_occurs_in_its_file() -> None:
    assert _ALLOWED_PHRASES, "no phrase is mapped, so this check would pass on nothing"
    assert missing_phrases(_ALLOWED_PHRASES) == []


@pytest.mark.parametrize("name", _tracked_markdown())
def test_no_document_calls_a_list_a_table_or_names_a_row_column_or_cell(
    name: str,
) -> None:
    found = stale_references(name, _read(name))
    assert not found, "stale structure words:\n" + "\n".join(found)


# ---------------------------------------------------------------------------
# The make targets a document names exist
# ---------------------------------------------------------------------------

# `make <word>` anywhere: in prose, in an inline code span, in a fence, after an
# environment prefix or a shell prompt. A glob (`make proxy-*`) names no one target, and
# a word that is English after the verb ("make sure") is not a target.
_MAKE_WORD = re.compile(r"\bmake\s+([a-z][a-z0-9-]*)(?![a-z0-9*-])")
# The words after `make` that are English and not a target come in two kinds, and each
# is kept honest its own way. The function words are what English puts after the verb
# whatever a document says (the articles, the pronouns and the idiom "make sure"), so a
# parametrized case shows the scanner leaves each alone and no document has to use it.
# The document words are the ones this repository's own documents use ("make changes",
# "make material"), and each must still follow `make` in some tracked document, so a
# word cannot outlive the sentence that needed it.
_FUNCTION_WORDS = frozenset({"a", "an", "the", "this", "that", "it", "them", "sure"})
_DOCUMENT_WORDS = frozenset(
    {
        "changes",
        "clones",
        "target",
        "targets",
        "route",
        "with",
        "for",
        "directly",
        "material",
        "expands",
        "exits",
        "speculative",
    }
)
_ENGLISH_AFTER_MAKE = _FUNCTION_WORDS | _DOCUMENT_WORDS


def _named_targets(text: str) -> list[tuple[int, str]]:
    """Each `(line, target)` that follows `make` in `text`, the line of the word
    `make`."""
    return [
        (_line_of(text, match.start()), match.group(1))
        for match in _MAKE_WORD.finditer(text)
        if match.group(1) not in _ENGLISH_AFTER_MAKE
    ]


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


def test_the_english_words_hide_no_make_target() -> None:
    assert _ENGLISH_AFTER_MAKE.isdisjoint(_defined_targets())


def stale_english_words(
    words: frozenset[str], documents: Mapping[str, str]
) -> list[str]:
    """The words in `words` that follow `make` in none of `documents`, sorted."""
    seen = {
        match.group(1)
        for text in documents.values()
        for match in _MAKE_WORD.finditer(text)
    }
    return sorted(words - seen)


def test_a_word_no_document_puts_after_make_is_reported() -> None:
    documents = {
        "a.md": "To make sure it works.\n",
        "b.md": "Then make\nclones of it.\n",
    }
    assert stale_english_words(frozenset({"sure", "clones", "gone"}), documents) == [
        "gone"
    ]
    assert stale_english_words(frozenset({"sure", "clones"}), documents) == []


def test_every_english_word_after_make_still_follows_make_in_a_document() -> None:
    documents = {name: _read(name) for name in _tracked_markdown()}
    assert documents, "no document is tracked, so this check would pass on nothing"
    assert stale_english_words(_DOCUMENT_WORDS, documents) == []


def test_no_english_word_is_listed_as_both_kinds() -> None:
    assert _FUNCTION_WORDS.isdisjoint(_DOCUMENT_WORDS)


@pytest.mark.parametrize("word", sorted(_FUNCTION_WORDS))
def test_the_target_scanner_leaves_each_function_word_after_make_alone(
    word: str,
) -> None:
    assert _named_targets(f"Then make {word} work.\n") == []


def test_the_target_scanner_reads_a_target_that_wraps_onto_the_next_line() -> None:
    assert _named_targets("Run `make\nconnectt` now.\n") == [(1, "connectt")]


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
    """Each finding of a sample: the line indented two spaces, and the lines under
    it."""
    entries: list[tuple[str, list[str]]] = []
    for line in lines:
        indent = len(line) - len(line.lstrip())
        if indent == 2:
            entries.append((line.strip(), []))
        elif indent > 2 and entries:
            entries[-1][1].append(line.strip())
    return entries


def test_the_entry_reader_splits_a_finding_from_the_lines_under_it() -> None:
    lines = [
        "ENGINE   1 ok",
        "         (more)",
        "",
        "GROUP",
        "  the finding",
        "      ok  detail",
    ]
    assert _sample_entries(lines) == [("the finding", ["ok  detail"])]


def test_each_finding_of_the_sample_report_leads_with_its_text() -> None:
    entries = _sample_entries(_sample_report())
    assert len(entries) >= 10, (
        "the sample report shows too few findings to pin its shape"
    )
    for finding, under in entries:
        assert not _STATUS.match(finding), (
            f"the finding line leads with its status: {finding!r}"
        )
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
    """The quoted strings of `diagram` that span lines without being markdown
    strings."""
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
    diagram = (
        'flowchart TD\n  a["one\n      two"]\n  b["fits\\nhere"]\n  c["`md\n   '
        'string`"]\n'
    )
    assert _plain_labels_with_a_line_break(diagram) == ["one two"]


def _mermaid_blocks(name: str) -> list[str]:
    return re.findall(r"```mermaid\n(.*?)\n```", _read(name), re.DOTALL)


@pytest.mark.parametrize("name", [n for n in _tracked_markdown() if _mermaid_blocks(n)])
def test_no_mermaid_label_breaks_a_line_inside_a_plain_quoted_string(name: str) -> None:
    broken = [
        label
        for block in _mermaid_blocks(name)
        for label in _plain_labels_with_a_line_break(block)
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
        assert repeated not in entry, (
            f"the lint-md entry repeats the owner's fact: {repeated!r}"
        )


def test_the_owner_still_states_the_default_markdown_rules() -> None:
    text = collapse(_read("docs/devcontainer.md"))
    assert "a line is at most 80 columns" in text


def test_the_lint_section_names_the_one_rule_scoped_to_the_tests_tree() -> None:
    text = _read("docs/devcontainer.md")
    section = collapse(
        text[
            text.index("Every linter runs with its rules intact.") : text.index(
                "Installing is idempotent"
            )
        ]
    )
    assert "bandit" in section and "tests/" in section, (
        "the tests tree's scope is not named"
    )
    assert "assert_used" in section, (
        "the one rule scoped to the tests tree is not named"
    )
    assert "#66" in section, (
        "the rule scoped to the tests tree is not tied to its issue"
    )
    assert "skips `tests/`" not in section, (
        "the section still says bandit skips the tests"
    )
    assert "mypy runs over every tracked Python file" in section, (
        "the section does not say what mypy covers"
    )
    assert "`devcontainer_config` and `gd_kit` packages" not in section, (
        "the section still says mypy checks only two packages"
    )


def test_the_lint_section_lists_the_seeded_type_error_the_policy_test_pins() -> None:
    text = collapse(_read("docs/devcontainer.md"))
    start = text.index("`tests/test_lint_rules_intact.py` pins this")
    bullet = text[start : text.index("Installing is idempotent")]
    assert "type error" in bullet, (
        "the pinned seeds omit the type error in each kind of Python file"
    )
