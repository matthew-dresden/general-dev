"""Read wrapped Markdown the way a reader does: by block and by list record.

Every Markdown file in this repository is wrapped at 80 columns, because
`markdownlint`'s `MD013` runs at its default and nothing disables it. A fact
that sat on one long line is therefore spread over several, and a table whose
rows would not fit is written as a list. A test that pins what a document says
reads it through this module rather than line by line:

- `blocks` is the text with each paragraph, heading, list item (its nested
  items included) and fenced-code line collapsed to one string, so "the line
  that says X" is "the block that says X".
- `records` reads the list form of a table. A two-column row is the item
  `- first: second`; a row with three or more columns is the item `- first`
  followed by one nested item `- Header: cell` per remaining column. The
  `Record` of either form carries the first cell, the second cell (two-column
  form) and the nested cells by header (wider form).

Nothing here guesses: a line that does not belong to the structure a caller
asked for is left out, and a caller that needs at least one record asserts so.
"""

from __future__ import annotations

import re
from typing import NamedTuple

_LIST_MARKER = "- "
_FENCE = "```"
_NESTED_MARKER = "  - "


class Record(NamedTuple):
    """One table row in list form.

    `first` is the first cell (backticks kept, so a name reads as written);
    `second` is the text after the first `: ` of a two-column row, empty for the
    wider form; `fields` maps each nested `Header: cell` item of the wider form
    to its collapsed cell.
    """

    first: str
    second: str
    fields: dict[str, str]


def collapse(text: str) -> str:
    """`text` with every run of whitespace, line breaks included, as one space."""
    return re.sub(r"\s+", " ", text).strip()


def blocks(text: str) -> list[str]:
    """Each paragraph, heading, list item or fenced-code line of `text` as one string.

    A block opens at a blank-line boundary, at a list item or quote that starts in
    column 0, and at a table row, and a heading is a block of its own; lines indented under an
    item, and the lines of a wrapped paragraph, join the block they continue.
    A fenced code block contributes one block per line, unchanged apart from
    the whitespace collapse, because a code line never wraps into the next.
    """
    result: list[str] = []
    current: list[str] = []
    in_fence = False

    def close() -> None:
        if current:
            result.append(collapse(" ".join(current)))
            current.clear()

    for line in text.splitlines():
        if line.lstrip().startswith(_FENCE):
            close()
            in_fence = not in_fence
            continue
        if in_fence:
            if line.strip():
                result.append(collapse(line))
            continue
        if not line.strip():
            close()
            continue
        if line.startswith("#"):
            close()
            result.append(collapse(line))
            continue
        opens_block = line[0] in ">|" or line.startswith((_LIST_MARKER, "* ", "+ "))
        if opens_block or re.match(r"\d+\. ", line):
            close()
        current.append(line)
    close()
    return result


def _split_first_cell(text: str) -> tuple[str, str]:
    """`(first, second)` split at the first `: ` that is outside a code span.

    A text with no such separator is all `first`.
    """
    in_code = False
    for index, character in enumerate(text):
        if character == "`":
            in_code = not in_code
        elif character == ":" and not in_code and text[index + 1 : index + 2] in (" ", ""):
            return text[:index].strip(), text[index + 1 :].strip()
    return text.strip(), ""


def _items(text: str, indent: int) -> list[list[str]]:
    """The list items whose marker sits at `indent` spaces, as lines relative to `indent`.

    Lines under an item (indented further than its marker, or blank between two
    such lines) belong to it, so nested items and wrapped continuation lines
    come back with the item; a fenced block inside an item does too.
    """
    marker = " " * indent + _LIST_MARKER
    deeper = " " * (indent + 1)
    found: list[list[str]] = []
    current: list[str] | None = None
    pending_blank = 0
    for line in text.splitlines():
        if line.startswith(marker):
            current = [line[indent:]]
            found.append(current)
            pending_blank = 0
        elif current is not None and line.startswith(deeper):
            current.extend([""] * pending_blank)
            pending_blank = 0
            current.append(line[indent:])
        elif current is not None and not line.strip():
            pending_blank += 1
        else:
            current = None
            pending_blank = 0
    return found


def items(text: str, indent: int = 0) -> list[str]:
    """Every list item of `text` at `indent` spaces, nested items included, each collapsed.

    The item text starts after its `- ` marker.
    """
    return [collapse(" ".join(lines)).removeprefix("-").strip() for lines in _items(text, indent)]


def records(text: str, indent: int = 0) -> list[Record]:
    """The table rows of `text`'s list-form tables whose items sit at `indent` spaces.

    Every list item at that indent is a candidate row: `- first: second` becomes
    `Record(first, second, {})`, and `- first` followed by nested
    `- Header: cell` items becomes `Record(first, "", {Header: cell, ...})`.
    A list that is prose rather than a table still parses (its items split at
    their first `: `), so a caller scopes `text` to the section it means.
    """
    rows: list[Record] = []
    for lines in _items(text, indent):
        head = lines[0][len(_LIST_MARKER) :]
        nested: list[list[str]] = []
        continuation: list[str] = []
        for line in lines[1:]:
            if line.startswith(_NESTED_MARKER):
                nested.append([line[len(_NESTED_MARKER) :]])
            elif nested:
                nested[-1].append(line)
            else:
                continuation.append(line)
        if nested:
            first = collapse(" ".join([head, *continuation]))
            fields: dict[str, str] = {}
            for cell_lines in nested:
                header, cell = _split_first_cell(collapse(" ".join(cell_lines)))
                fields[header] = cell
            rows.append(Record(first, "", fields))
        else:
            first, second = _split_first_cell(collapse(" ".join([head, *continuation])))
            rows.append(Record(first, second, {}))
    return rows


def strip_code(cell: str) -> str:
    """`cell` without the backticks around it, as a variable or input name reads."""
    return cell.strip().strip("`")
