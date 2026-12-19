"""No text says that a make target exits 1: make turns any failed recipe into exit 2.

`docs/gd-kit.md#commands` states the rule once: the module command behind a target has the exit
code, 0, 1 or 2, and the target tells success from failure only. So a help row, a comment above a
target or a documentation block that says a make target "exits 1" says what is not true. What may
say it is a statement about a module command, which names the module.

The scan reads three kinds of text and flags the same phrase in each:

- a `make help` row, which is always about a make target;
- a comment above a target in the Makefile, sentence by sentence, unless the sentence is about a
  module command;
- a block of documentation or a skill (a paragraph, a table row, or a list item with its
  sub-items) that names `make` and says "exit 1", unless it is about a module command.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_repo_tooling_targets import _root

_EXIT_ONE = re.compile(
    r"\bexits? (?:with )?(?:code |status )?1\b|\bexit (?:code |status )1\b", re.I
)
_MAKE = re.compile(r"\bmake\b")
_LIST_ITEM = re.compile(r"^(?:[-*+]|\d+\.)\s")
_MODULE = "module"


def _help_rows(makefile: str) -> Iterator[tuple[int, str]]:
    for number, line in enumerate(makefile.splitlines(), start=1):
        if line.lstrip().startswith('row "make '):
            yield number, line.strip()


def _comment_sentences(makefile: str) -> Iterator[tuple[int, str]]:
    block: list[tuple[int, str]] = []
    for number, line in enumerate([*makefile.splitlines(), ""], start=1):
        if line.startswith("#"):
            block.append((number, line.lstrip("#").strip()))
            continue
        if block:
            text = " ".join(part for _, part in block)
            for sentence in re.split(r"(?<=[.;])\s+", text):
                yield block[0][0], sentence
            block = []


def _markdown_blocks(text: str) -> Iterator[str]:
    """Paragraphs, table rows, and list items with their sub-items, outside code fences."""
    current: list[str] = []
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            if current:
                yield " ".join(current)
                current = []
            continue
        if fenced:
            continue
        if not line.strip() or line.startswith(("|", "#")):
            if current:
                yield " ".join(current)
                current = []
            if line.startswith("|"):
                yield line
            continue
        if _LIST_ITEM.match(line) and current:
            yield " ".join(current)
            current = []
        current.append(line.strip())
    if current:
        yield " ".join(current)


def _documents(root: Path) -> list[Path]:
    return [
        *sorted((root / "docs").rglob("*.md")),
        root / "README.md",
        *sorted((root / ".agents" / "skills").glob("*/SKILL.md")),
    ]


def _says_a_make_target_exits_one(block: str) -> bool:
    return bool(_EXIT_ONE.search(block) and _MAKE.search(block) and _MODULE not in block)


def test_no_help_row_says_a_make_target_exits_one() -> None:
    makefile = (_root() / "Makefile").read_text(encoding="utf-8")

    rows = [
        f"line {number}: {row[:100]}"
        for number, row in _help_rows(makefile)
        if _EXIT_ONE.search(row)
    ]

    assert rows == []


def test_no_comment_in_the_makefile_says_a_target_exits_one_unless_it_is_about_a_module() -> None:
    makefile = (_root() / "Makefile").read_text(encoding="utf-8")

    found = [
        f"comment at line {number}: {sentence[:100]}"
        for number, sentence in _comment_sentences(makefile)
        if _EXIT_ONE.search(sentence) and _MODULE not in sentence
    ]

    assert found == []


def test_no_document_or_skill_says_a_make_target_exits_one_unless_it_is_about_a_module() -> None:
    root = _root()

    found = [
        f"{path.relative_to(root)}: {block[:100]}"
        for path in _documents(root)
        for block in _markdown_blocks(path.read_text(encoding="utf-8"))
        if _says_a_make_target_exits_one(block)
    ]

    assert found == []


# The scan has to be able to find what it is for, so each of these is a statement it must flag.

_MAKE_TARGET_EXITS_ONE = [
    "- `make push-creds` resolves every entry and aborts with exit 1, naming the credential.",
    "- Ambiguity fails naming `make <target> INSTANCE=<name>`, with exit code 1, and no work.",
    '- **`make instance-destroy ALL=1` refuses.**\n  - Symptom: exit 1 with "confirm it".',
    "`make lint-secrets` exits 1 on any finding.",
]


@pytest.mark.parametrize("statement", _MAKE_TARGET_EXITS_ONE)
def test_the_scan_flags_a_statement_that_a_make_target_exits_one(statement: str) -> None:
    blocks = list(_markdown_blocks(statement))

    assert any(_says_a_make_target_exits_one(block) for block in blocks), blocks


_NOT_ABOUT_A_MAKE_TARGET = [
    "The module command, `python3 -m gd_kit.githooks check`, exits 1 when a hook drifted.",
    "`make` turns the failure of any recipe into its own exit status of 2.",
    "- `resolve-instance` prints nothing to stdout and exits 1 on any resolution failure.",
]


@pytest.mark.parametrize("statement", _NOT_ABOUT_A_MAKE_TARGET)
def test_the_scan_leaves_a_statement_about_a_module_or_about_make_itself(statement: str) -> None:
    assert not any(_says_a_make_target_exits_one(block) for block in _markdown_blocks(statement))
