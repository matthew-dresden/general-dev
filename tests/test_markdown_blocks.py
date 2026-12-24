"""`markdown_blocks`: reading wrapped Markdown by block and by list-form table row.

Each case builds the Markdown it reads, so a change to the reader fails here and
not in the document tests that depend on it.
"""

from __future__ import annotations

import re
import textwrap
from pathlib import Path

import pytest
from markdown_blocks import Record, blocks, collapse, records, strip_code


def _md(text: str) -> str:
    return textwrap.dedent(text).strip("\n") + "\n"


def test_collapse_turns_every_whitespace_run_into_one_space() -> None:
    assert collapse("  one\n   two\t\tthree \n") == "one two three"


def test_a_wrapped_paragraph_is_one_block() -> None:
    text = _md(
        """
        First line of a paragraph that
        wraps onto a second line.

        Next paragraph.
        """
    )

    assert blocks(text) == [
        "First line of a paragraph that wraps onto a second line.",
        "Next paragraph.",
    ]


def test_a_list_item_with_nested_items_is_one_block() -> None:
    text = _md(
        """
        - `make github-verify` reports drift and
          exits non-zero.
          - nested detail
        - second item
        """
    )

    assert blocks(text) == [
        "- `make github-verify` reports drift and exits non-zero. - nested detail",
        "- second item",
    ]


def test_a_heading_and_a_table_row_each_open_a_block() -> None:
    text = _md(
        """
        ## Section
        intro text
        | a | b |
        | c | d |
        """
    )

    assert blocks(text) == ["## Section", "intro text", "| a | b |", "| c | d |"]


def test_numbered_items_open_blocks() -> None:
    text = _md(
        """
        1. one
           continued
        2. two
        """
    )

    assert blocks(text) == ["1. one continued", "2. two"]


def test_each_line_of_a_fenced_block_is_its_own_block() -> None:
    text = _md(
        """
        Before.

        ```sh
        make one   # first
        make two
        ```

        After.
        """
    )

    assert blocks(text) == ["Before.", "make one # first", "make two", "After."]


def test_a_blank_line_inside_a_fence_is_not_a_block() -> None:
    text = "```text\nalpha\n\nbeta\n```\n"

    assert blocks(text) == ["alpha", "beta"]


# The two ways a whitespace collapse gets written out again: a `re.sub` of the runs and
# a join of a split.
_COLLAPSE_SPELLINGS = re.compile(
    r"""re\.sub\(r"\\s\+", " "|["'] ["']\.join\(.*\.split\(\)"""
)


def test_the_whitespace_collapse_is_defined_once() -> None:
    """`collapse` is the one definition; no other test module re-implements it.

    It is written two ways, a `re.sub` of the whitespace runs and a join of a split, and
    each way is a copy of it.
    """
    definers = sorted(
        path.name
        for path in Path(__file__).resolve().parent.glob("*.py")
        if _COLLAPSE_SPELLINGS.search(path.read_text(encoding="utf-8"))
    )
    assert definers == ["markdown_blocks.py"]


def test_the_collapse_check_sees_both_spellings() -> None:
    sub = "re.sub(" + 'r"' + "\\" + 's+", " ", text)'
    join = '" "' + ".join(text" + ".split())"
    assert _COLLAPSE_SPELLINGS.search(sub) is not None
    assert _COLLAPSE_SPELLINGS.search(join) is not None
    assert _COLLAPSE_SPELLINGS.search("collapse(text)") is None


def test_a_two_column_row_splits_at_its_first_colon() -> None:
    text = "- `backend`: Not asked. Always `local`.\n- `host`: Which: host?\n"

    assert records(text) == [
        Record("`backend`", "Not asked. Always `local`.", {}),
        Record("`host`", "Which: host?", {}),
    ]


def test_a_colon_inside_a_code_span_does_not_split_the_first_cell() -> None:
    text = "- `a: b` plain: the second cell\n"

    assert records(text) == [Record("`a: b` plain", "the second cell", {})]


def test_a_row_with_no_colon_is_all_first_cell() -> None:
    assert records("- just a name\n") == [Record("just a name", "", {})]


def test_a_wider_row_carries_its_nested_cells_by_header() -> None:
    text = _md(
        """
        - `create_network`
          - Type: `bool`
          - Required: optional
          - Effect: Whether the submodule creates the network
            and the subnet.
        - `location`
          - Type: `string`
          - Required: always required
          - Effect: The region.
        """
    )

    assert records(text) == [
        Record(
            "`create_network`",
            "",
            {
                "Type": "`bool`",
                "Required": "optional",
                "Effect": "Whether the submodule creates the network and the subnet.",
            },
        ),
        Record(
            "`location`",
            "",
            {
                "Type": "`string`",
                "Required": "always required",
                "Effect": "The region.",
            },
        ),
    ]


def test_a_blank_line_between_nested_cells_keeps_them_in_the_row() -> None:
    text = "- `x`\n  - A: one\n\n  - B: two\n- `y`\n  - A: three\n"

    assert records(text) == [
        Record("`x`", "", {"A": "one", "B": "two"}),
        Record("`y`", "", {"A": "three"}),
    ]


def test_records_at_an_indent_read_a_list_inside_a_list_item() -> None:
    text = _md(
        """
        1. **Step.** Intro.

           - apt proxy config: `HTTP_PROXY` set
           - `~/.vscode-server` handed over: the `mounts` volume, required
        """
    )

    assert records(text, indent=3) == [
        Record("apt proxy config", "`HTTP_PROXY` set", {}),
        Record("`~/.vscode-server` handed over", "the `mounts` volume, required", {}),
    ]


def test_a_paragraph_between_lists_ends_the_first_list() -> None:
    text = "- a: 1\n\nplain paragraph\n\n- b: 2\n"

    assert records(text) == [Record("a", "1", {}), Record("b", "2", {})]


def test_text_with_no_list_has_no_records() -> None:
    assert records("just prose\n") == []


@pytest.mark.parametrize(
    ("cell", "expected"),
    [("`name`", "name"), ("  `name`  ", "name"), ("plain", "plain")],
)
def test_strip_code_removes_the_backticks_around_a_name(
    cell: str, expected: str
) -> None:
    assert strip_code(cell) == expected
