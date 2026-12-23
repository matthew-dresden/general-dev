"""The scan for an interpreter named outside `.python-version` finds what it should and no more.

`tests/python_version_support.py` holds the scan. The workflow files and the Makefile are held to
it in `tests/test_ci_workflow.py` and `tests/test_project_config.py`; here it is run on text made
for the case, so that each way to name an interpreter is seen to be found and each line that only
looks like one is seen to be left alone.
"""

from __future__ import annotations

import pytest
from python_version_support import interpreter_selections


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
