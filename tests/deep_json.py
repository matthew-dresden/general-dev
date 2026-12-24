"""JSON text nested to a chosen depth, and the check a reader of it is held to.

The text is built by repeating a string and never by encoding a nested object, so a
document a million levels deep costs no recursion to make, and exists on an interpreter
whose parser cannot read it.
"""

from __future__ import annotations

from collections.abc import Callable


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


def says_nested_too_deeply(message: str) -> None:
    """`message` is one line that says the document is nested too deeply and shows no
    part of it."""
    lines = message.splitlines()
    assert len(lines) == 1, lines
    assert "nested too deeply" in lines[0], lines[0]
    assert not any(character in lines[0] for character in "[]{}"), lines[0]
