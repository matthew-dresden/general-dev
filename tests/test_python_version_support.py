"""The scan for an interpreter named outside `.python-version` finds what it should and
no more, and the readers of an interpreter line and of a floor take what they should.

`tests/python_version_support.py` holds the scan. The workflow files and the Makefile
are held to it in `tests/test_ci_workflow.py` and `tests/test_project_config.py`; here
it is run on text made for the case, so that each way to name an interpreter is seen to
be found and each line that only looks like one is seen to be left alone. The line of
the image is read from the `version` of the Python feature, and a floor from
`requires-python`, and each is shown here to be taken as written and to refuse what is
not.
"""

from __future__ import annotations

import pytest
from python_version_support import (
    FIRST_LINE_THE_FEATURE_CANNOT_VERIFY,
    floor_of,
    interpreter_line,
    interpreter_selections,
    requires_python_floor,
)


@pytest.mark.parametrize(
    ("script", "found"),
    [
        ("export UV_PYTHON=3.12", ["export UV_PYTHON=3.12"]),
        ("\t@uv run --python 3.13 pytest", ["@uv run --python 3.13 pytest"]),
        ("uv venv -p 3.12", ["uv venv -p 3.12"]),
        ("uvx --python=3.12 ruff", ["uvx --python=3.12 ruff"]),
        ("uv run \\\n  --python 3.12 pytest", ["uv run    --python 3.12 pytest"]),
        ("uv run --group dev pytest", []),
        ("mkdir -p build", []),
        ("# UV_PYTHON=3.12 is a developer's own setting", []),
    ],
    ids=[
        "env",
        "run-flag",
        "short-flag",
        "uvx-flag",
        "continued-line",
        "group",
        "mkdir",
        "comment",
    ],
)
def test_the_scan_for_interpreter_selections_reads_uv_commands_and_nothing_else(
    script: str, found: list[str]
) -> None:
    assert interpreter_selections(script) == found


@pytest.mark.parametrize(
    ("text", "numbers"),
    [("3.14", (3, 14)), ("3.9", (3, 9)), ("10.17", (10, 17)), ("3.0", (3, 0))],
)
def test_a_major_and_a_minor_number_are_an_interpreter_line(
    text: str, numbers: tuple[int, int]
) -> None:
    assert interpreter_line(text, "the case") == numbers


@pytest.mark.parametrize(
    "text",
    [
        "3.14.2",
        "3.14t",
        "latest",
        "",
        "\n",
        "cpython-3.14",
        "3",
        ">=3.14",
        "3.14\n3.13",
        "3.14 # the line",
        "\u0663.\u0661\u0664",
        "3.1\u0664",
        "3\u0663.14",
        "3.014",
        "03.14",
        "3.14\n",
        " 3.14",
        "3.14 ",
    ],
    ids=[
        "a patch release",
        "a free-threaded build",
        "latest",
        "an empty text",
        "a blank line",
        "an implementation prefix",
        "a major number only",
        "a range",
        "two lines",
        "a comment",
        "digits that are not ASCII",
        "a minor number that ends in a digit that is not ASCII",
        "a major number that ends in a digit that is not ASCII",
        "a minor number with a leading zero",
        "a major number with a leading zero",
        "a newline after the line",
        "a blank before the line",
        "a blank after the line",
    ],
)
def test_anything_but_a_major_and_a_minor_number_is_refused_naming_the_text_and_where(
    text: str,
) -> None:
    with pytest.raises(ValueError) as refused:
        interpreter_line(text, "the case")

    message = str(refused.value)
    assert "major.minor" in message, "the message says what a line is"
    assert repr(text) in message, "and what the text holds"
    assert message.startswith("the case holds"), "and where it was read"


@pytest.mark.parametrize(
    ("requires_python", "numbers"),
    [(">=3.11", (3, 11)), (">= 3.9", (3, 9)), (">=3.0", (3, 0))],
)
def test_a_floor_of_requires_python_is_read_as_its_major_and_minor_number(
    requires_python: str, numbers: tuple[int, int]
) -> None:
    assert floor_of(requires_python) == numbers


@pytest.mark.parametrize(
    "requires_python",
    [
        ">3.11",
        "~=3.11",
        ">=3",
        ">=3.11,<4",
        "3.11",
        "",
        ">=3.011",
        ">=\u0663.11",
        ">=3.1\u0661",
        ">=3\u0663.11",
    ],
)
def test_anything_but_a_floor_of_two_numbers_is_refused_naming_it(
    requires_python: str,
) -> None:
    with pytest.raises(AssertionError) as refused:
        floor_of(requires_python)

    assert repr(requires_python) in str(refused.value)


def test_the_floor_of_the_project_is_below_the_first_unverifiable_line() -> None:
    """A floor at or above the first line the feature cannot verify would leave the
    image no line to install."""
    assert requires_python_floor() < FIRST_LINE_THE_FEATURE_CANNOT_VERIFY
