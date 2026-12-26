"""The scan for an interpreter named outside `.python-version` finds what it should and
no more.

`tests/python_version_support.py` holds the scan. The workflow files and the Makefile
are held to it in `tests/test_ci_workflow.py` and `tests/test_project_config.py`; here
it is run on text made for the case, so that each way to name an interpreter is seen to
be found and each line that only looks like one is seen to be left alone.
"""

from __future__ import annotations

import pytest
from python_version_support import interpreter_line, interpreter_selections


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


@pytest.mark.parametrize("text", ["3.14\n", "3.14", "  3.9 \n", "10.17\n", "3.0\n"])
def test_a_major_and_a_minor_number_are_an_interpreter_line(text: str) -> None:
    assert interpreter_line(text) == text.strip()


@pytest.mark.parametrize(
    "text",
    [
        "3.14.2\n",
        "3.14t\n",
        "latest\n",
        "",
        "\n",
        "cpython-3.14\n",
        "3\n",
        ">=3.14\n",
        "3.14\n3.13\n",
        "3.14 # the line\n",
        "\u0663.\u0661\u0664\n",
        "3.014\n",
        "03.14\n",
    ],
    ids=[
        "a patch release",
        "a free-threaded build",
        "latest",
        "an empty file",
        "a blank line",
        "an implementation prefix",
        "a major number only",
        "a range",
        "two lines",
        "a comment",
        "digits that are not ASCII",
        "a minor number with a leading zero",
        "a major number with a leading zero",
    ],
)
def test_anything_but_a_major_and_a_minor_number_is_refused_naming_the_text(
    text: str,
) -> None:
    with pytest.raises(ValueError) as refused:
        interpreter_line(text)

    message = str(refused.value)
    assert "major.minor" in message, "the message says what a line is"
    assert repr(text.strip()) in message, "and what the file holds"
