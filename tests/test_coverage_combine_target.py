"""`make coverage-combine` joins the coverage data the slices of `make coverage` wrote.

The target runs `gd_kit.coverage_shards` with the floor, the data folder and the file
template the Makefile declares once each. These cases read the Makefile for that, run
the real recipe over data files `coverage run` wrote, and check that the name a slice
writes is the name the combine expects of it. What the module does with the files is in
`tests/test_coverage_shards.py`.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from conftest import _makefile_text
from coverage_shard_support import (
    COMPLETE_MODULE_SOURCE,
    MODULE_SOURCE,
    hermetic_environment,
    write_slice_data,
)
from gd_kit import coverage_shards
from gd_kit.shards import COUNT_VARIABLE, INDEX_VARIABLE
from test_makefile_contract import (
    _help_recipe_body,
    _phony_targets,
    _run_make,
    _target_recipe_body,
    _validate_prerequisites,
)
from test_shard_make import (
    DIRECTORY_VARIABLE,
    DROPPED,
    MAKE_TIMEOUT_ENV_VAR,
    makefile_value,
    stand_in_run,
)

# ---------------------------------------------------------------------------
# what the Makefile declares
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("index", "count"), [(1, 1), (1, 4), (4, 4), (7, 12)])
def test_the_file_a_slice_writes_is_the_file_the_combine_expects_of_it(
    tmp_path: Path, index: int, count: int
) -> None:
    seen = stand_in_run(
        tmp_path,
        "coverage",
        environment={INDEX_VARIABLE: str(index), COUNT_VARIABLE: str(count)},
    )

    expected = coverage_shards.expected_names(
        makefile_value("COVERAGE_SHARD_FILE"), count
    )[index - 1]
    assert Path(seen["data"]).name == expected


def test_the_combine_uses_the_floor_the_makefile_declares_once() -> None:
    recipe = _target_recipe_body(_makefile_text(), "coverage-combine")

    assert "$(COVERAGE_FAIL_UNDER)" in recipe


def test_the_combine_target_is_phony_and_validate_does_not_run_it() -> None:
    makefile = _makefile_text()

    assert "coverage-combine" in _phony_targets(makefile)
    assert "coverage-combine" not in _validate_prerequisites(makefile)


def test_the_combine_recipe_hands_the_module_what_the_makefile_declares() -> None:
    recipe = _target_recipe_body(_makefile_text(), "coverage-combine")

    assert "-m gd_kit.coverage_shards combine" in recipe
    assert "--file-template '$(COVERAGE_SHARD_FILE)'" in recipe
    assert "--fail-under $(COVERAGE_FAIL_UNDER)" in recipe
    assert f"--directory-env {DIRECTORY_VARIABLE}" in recipe


def test_make_help_advertises_the_combine_once_with_the_count_it_reads() -> None:
    rows = [
        line
        for line in _help_recipe_body(_makefile_text()).splitlines()
        if '"make coverage-combine"' in line
    ]

    assert len(rows) == 1
    assert '"host"' in rows[0]
    assert COUNT_VARIABLE in rows[0]


# ---------------------------------------------------------------------------
# the combine, through make, over real data
# ---------------------------------------------------------------------------


def _combine_environment(data: Path, tmp_path: Path) -> dict[str, str]:
    """The environment of a `make coverage-combine` over `data`, which holds the data of
    two slices: no variable of the run around the case, the interpreter of this suite
    standing in for `uv run`, and the combined data written to the scratch folder."""
    environment = {
        name: value
        for name, value in hermetic_environment().items()
        if name not in DROPPED
    }
    environment.update(
        {
            "DEV_PYTHON": sys.executable,
            COUNT_VARIABLE: "2",
            DIRECTORY_VARIABLE: str(data),
            "COVERAGE_FILE": str(tmp_path / "combined" / ".coverage"),
        }
    )
    return environment


def _slice_data(tmp_path: Path, source: str) -> Path:
    data = tmp_path / "data"
    template = makefile_value("COVERAGE_SHARD_FILE")
    for index in (1, 2):
        name = template.replace("{index}", str(index)).replace("{count}", "2")
        write_slice_data(tmp_path / "project", data / name, index, source=source)
    return data


def test_make_coverage_combine_passes_when_the_slices_together_reach_the_floor(
    tmp_path: Path,
) -> None:
    data = _slice_data(tmp_path, COMPLETE_MODULE_SOURCE)

    done = _run_make(
        "coverage-combine",
        env=_combine_environment(data, tmp_path),
        timeout_env_var=MAKE_TIMEOUT_ENV_VAR,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert "100%" in done.stdout


def test_make_coverage_combine_fails_under_the_floor_and_prints_the_status(
    tmp_path: Path,
) -> None:
    data = _slice_data(tmp_path, MODULE_SOURCE)

    done = _run_make(
        "coverage-combine",
        env=_combine_environment(data, tmp_path),
        timeout_env_var=MAKE_TIMEOUT_ENV_VAR,
    )

    floor = makefile_value("COVERAGE_FAIL_UNDER")
    assert f"less than fail-under={floor}" in done.stdout + done.stderr
    assert "[coverage-combine] Error 1" in done.stderr


def test_make_coverage_combine_fails_for_a_missing_slice_and_names_it(
    tmp_path: Path,
) -> None:
    data = _slice_data(tmp_path, COMPLETE_MODULE_SOURCE)
    (data / "shard-2-of-2").rename(tmp_path / "moved-away")

    done = _run_make(
        "coverage-combine",
        env=_combine_environment(data, tmp_path),
        timeout_env_var=MAKE_TIMEOUT_ENV_VAR,
    )

    assert "missing: shard-2-of-2" in done.stderr
    assert "[coverage-combine] Error 1" in done.stderr


def test_make_coverage_combine_without_a_count_fails_naming_the_variable(
    tmp_path: Path,
) -> None:
    data = _slice_data(tmp_path, COMPLETE_MODULE_SOURCE)
    environment = _combine_environment(data, tmp_path)
    del environment[COUNT_VARIABLE]

    done = _run_make(
        "coverage-combine", env=environment, timeout_env_var=MAKE_TIMEOUT_ENV_VAR
    )

    assert COUNT_VARIABLE in done.stderr
    assert "[coverage-combine] Error 2" in done.stderr
