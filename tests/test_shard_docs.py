"""The documents say how the suite is cut into slices, and why the check named `test`
joins them.

The setup guide holds the variables, their default, the two make targets and what a
slice that selects no test does; the gd-kit page holds the one explanation of the
check the ruleset requires, since it is the page that lists the required checks. The
cases read the documents for the names the code declares and for the two facts a
reader of the workflow needs: that GitHub counts a required check that was skipped as
passed, which is why the job named `test` runs whatever the slices ended as, and that
a slice that did not succeed still fails it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from devcontainer_config.repo import find_root
from gd_kit.shards import COUNT_VARIABLE, INDEX_VARIABLE
from markdown_blocks import collapse

_ROOT = find_root(Path(__file__).resolve().parent)


def _document(name: str) -> str:
    return collapse((_ROOT / "docs" / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "name",
    [
        INDEX_VARIABLE,
        COUNT_VARIABLE,
        "COVERAGE_DATA_DIR",
        "make coverage-combine",
        "coverage-shards",
    ],
)
def test_the_setup_guide_names_what_a_slice_is_told_by_and_where_its_data_goes(
    name: str,
) -> None:
    assert name in _document("environment-setup.md")


def test_the_setup_guide_says_a_run_with_no_variable_runs_every_test() -> None:
    guide = _document("environment-setup.md")

    assert "run every test unless" in guide
    assert "There is no default count" in guide


@pytest.mark.parametrize(
    "fact",
    [
        "A slice that selects no test ends with pytest exit status 5",
        "`no tests ran`",
        "Without pytest-xdist workers the summary line shows how many tests the slice "
        "deselected",
        "with workers it does not",
        "`<n> workers [<m> items]`",
    ],
)
def test_the_setup_guide_says_an_empty_slice_fails_and_where_a_slice_size_shows(
    fact: str,
) -> None:
    assert fact in _document("environment-setup.md")


@pytest.mark.parametrize(
    "fact",
    [
        "counts a required check that was skipped as passed",
        "`if: always()`",
        "`shard <n>`",
        "`make coverage-combine`",
    ],
)
def test_the_kit_page_says_why_the_check_named_test_runs_whatever_the_slices_ended_as(
    fact: str,
) -> None:
    assert fact in _document("gd-kit.md")


def test_the_kit_page_says_a_job_a_required_job_needs_need_not_be_required() -> None:
    page = _document("gd-kit.md")

    assert "neither a required check nor needed" in page


def test_the_pre_push_bullet_says_whole_suite_here_and_slices_in_ci() -> None:
    document = _document("devcontainer.md")
    start = document.index("**pre-push** execs")
    bullet = document[start : document.index("- Git hands the hook", start)]

    assert "over the whole suite" in bullet
    assert "CI runs the suite as slices of `make coverage`" in bullet
