"""JSON text nested to a chosen depth, and the check a reader of it is held to.

The text is built by repeating a string and never by encoding a nested object, so a
document a million levels deep costs no recursion to make, and exists on an interpreter
whose parser cannot read it.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import TypeVar

import pytest
from gd_kit.nesting import MAX_NESTING_DEPTH, TOO_DEEP

_Result = TypeVar("_Result")

SHAPES = ("lists", "objects")

# Where a reader of a file is held to the limit: one level past it, past what the
# interpreter's own recursion reaches, a hundred thousand levels, which `json.loads` on
# CPython 3.14 still reads and earlier versions give up on, and a million, which it
# gives up on whichever version it is.
READER_DEPTHS = {
    "one level past the limit": MAX_NESTING_DEPTH + 1,
    "past the recursion limit": sys.getrecursionlimit() * 2,
    "a hundred thousand levels": 100_000,
    "a million levels": 1_000_000,
}


# Runs a case once for every `shape` and `depth` of a document a reader must refuse.
over_deep_documents = pytest.mark.parametrize(
    ("shape", "depth"),
    [(shape, depth) for shape in SHAPES for depth in READER_DEPTHS.values()],
    ids=[f"{shape}, {name}" for shape in SHAPES for name in READER_DEPTHS],
)


def deep_text(shape: str, levels: int, leaf: str = "null") -> str:
    """The JSON text of a document that nests exactly `levels` levels of `shape`, with
    `leaf` as the one value at the bottom.

    `leaf` is JSON text, so a test that wants to know whether the content of a document
    reached a message puts a marker there.
    """
    if shape == "lists":
        return "[" * levels + leaf + "]" * levels
    if shape == "objects":
        return '{"a": ' * levels + leaf + "}" * levels
    raise ValueError(f"no shape of nesting is called {shape!r}")


def refusal(call: Callable[[], object], expected: type[Exception]) -> str:
    """The message of the `expected` error `call` raises; any other outcome fails the
    case.

    A `RecursionError` is the failure these cases look for, so it is caught here and
    named in an assertion, and does not end the case as an error of its own.
    """
    try:
        call()
    except expected as error:
        return str(error)
    except Exception as other:
        # `from None`: the traceback of a `RecursionError` is a thousand frames, and
        # printing it in the report of every case that raises one is what would make
        # the files that use this slow.
        raise AssertionError(
            f"expected {expected.__name__}, got {type(other).__name__}"
        ) from None
    raise AssertionError(f"expected {expected.__name__}, and the call returned")


def result_of(call: Callable[[], _Result]) -> _Result:
    """What `call` returns; an error it raises, which for these cases is a
    `RecursionError` that escaped, fails the case in an assertion."""
    try:
        return call()
    except Exception as error:
        raise AssertionError(f"the call raised {type(error).__name__}") from None


def says_nested_too_deeply(message: str) -> None:
    """`message` is one line that says the document is nested too deeply and shows no
    part of it."""
    lines = message.splitlines()
    assert len(lines) == 1, lines
    assert "nested too deeply" in lines[0], lines[0]
    assert not any(character in lines[0] for character in "[]{}"), lines[0]


def names_the_file_and_nothing_in_it(message: str, source: object, marker: str) -> None:
    """`message` says once that the document is nested too deeply, names `source`, and
    holds none of what the document held, which is `marker`.

    A reader may put a remedy before or after the sentence, so this does not ask for one
    line, as `says_nested_too_deeply` does.
    """
    assert message.count(TOO_DEEP) == 1, message
    assert str(source) in message, message
    assert marker not in message, "the message repeats what the document held"
