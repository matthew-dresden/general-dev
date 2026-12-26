"""`make test` and `make coverage` run one slice of the suite when the shard variables
are set.

The same targets a person runs on the whole suite run one slice of it on a runner when
`TEST_SHARD_INDEX` and `TEST_SHARD_COUNT` are set, on the command line or in the
environment. These cases run the real recipes with a stand-in `uv` that records what
pytest would have been started with, and read the Makefile for what is declared once: no
number of slices, and the coverage floor in one place. What `make coverage-combine` does
with the data a slice writes is in `tests/test_coverage_combine_target.py`.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from conftest import _make_default, _make_variable, _makefile_text
from coverage_shard_support import hermetic_environment
from devcontainer_config.repo import find_root
from gd_kit.shards import COUNT_VARIABLE, INDEX_VARIABLE
from test_makefile_contract import _help_recipe_body, _run_make, _target_recipe_body
from workflow_steps import write_stub

_ROOT = find_root(Path(__file__).resolve().parent)

MAKE_TIMEOUT_ENV_VAR = "SHARD_MAKE_TEST_TIMEOUT_SECONDS"
DIRECTORY_VARIABLE = "COVERAGE_DATA_DIR"

# The variables of the run around a case that would change what make or pytest does.
DROPPED = (
    "MAKEFLAGS",
    "MFLAGS",
    "MAKELEVEL",
    "PYTEST_WORKERS",
    INDEX_VARIABLE,
    COUNT_VARIABLE,
    DIRECTORY_VARIABLE,
)

# What the stand-in `uv` appends to the file named by STUB_LOG each time it is started:
# its arguments and the variables a slice is told by.
_UV_STUB = """\
{
  printf 'argv=%s\\n' "$*"
  printf 'index=%s\\n' "${TEST_SHARD_INDEX-unset}"
  printf 'count=%s\\n' "${TEST_SHARD_COUNT-unset}"
  printf 'data=%s\\n' "${COVERAGE_FILE-unset}"
} >> "$STUB_LOG"
"""

_SLICE = {INDEX_VARIABLE: "2", COUNT_VARIABLE: "4"}

# What the `make coverage` of a slice leaves in the environment of the pytest process,
# and so of every test in it: the two shard variables (until the suite's conftest takes
# them out), the folder of the data the Makefile exports, and the data file of the
# slice. A test that starts make runs inside this when CI runs the suite as slices.
_AROUND_A_SLICE = {
    INDEX_VARIABLE: "3",
    COUNT_VARIABLE: "4",
    DIRECTORY_VARIABLE: "coverage-shards",
    "COVERAGE_FILE": "coverage-shards/shard-3-of-4",
}

# The two ways a caller gives the variables: as arguments of make, and in the
# environment make is started in.
_AS_ARGUMENTS = [f"{name}={value}" for name, value in _SLICE.items()]
_HOW_GIVEN = pytest.mark.parametrize(
    ("environment", "arguments"),
    [
        pytest.param({}, _AS_ARGUMENTS, id="argument"),
        pytest.param(dict(_SLICE), [], id="environment"),
    ],
)


def makefile_value(name: str) -> str:
    return _make_variable(_makefile_text(), name)


def default_directory() -> str:
    return _make_default(_makefile_text(), DIRECTORY_VARIABLE)


def stand_in_run(
    tmp_path: Path,
    target: str,
    *,
    environment: Mapping[str, str] | None = None,
    arguments: Sequence[str] = (),
) -> dict[str, str]:
    """Run `make <target>` with a stand-in `uv` first on `PATH` and return what the
    stand-in saw: `argv`, `index`, `count` and `data`."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    log = tmp_path / "uv.log"
    log.write_text("", encoding="utf-8")
    stub = write_stub(tmp_path / "stubs", "uv", _UV_STUB)
    env = {name: value for name, value in os.environ.items() if name not in DROPPED}
    env["PATH"] = f"{stub.parent}{os.pathsep}{env['PATH']}"
    env["STUB_LOG"] = str(log)
    env.update(environment or {})

    done = _run_make(
        target, env=env, timeout_env_var=MAKE_TIMEOUT_ENV_VAR, arguments=arguments
    )

    assert done.returncode == 0, done.stdout + done.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    seen = dict(line.split("=", 1) for line in lines)
    assert set(seen) == {"argv", "index", "count", "data"}, seen
    seen["output"] = done.stdout
    return seen


def banner_of(seen: Mapping[str, str]) -> str:
    """The text of the `[TEST]` line a recipe printed, without its colour codes."""
    opening = "\x1b[0;36m[TEST]\x1b[0m "
    banners = [
        line.removeprefix(opening)
        for line in seen["output"].splitlines()
        if line.startswith(opening)
    ]
    assert len(banners) == 1, f"expected one [TEST] line, found {banners}"
    return banners[0]


# ---------------------------------------------------------------------------
# no variable runs everything
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target", ["test", "coverage"])
def test_a_run_with_no_shard_variable_gives_pytest_no_slice(
    tmp_path: Path, target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the case runs inside a slice, whose own run sets the variables the
    nested make must not inherit."""
    for name, value in _AROUND_A_SLICE.items():
        monkeypatch.setenv(name, value)

    seen = stand_in_run(tmp_path, target)

    assert seen["index"] in ("", "unset")
    assert seen["count"] in ("", "unset")
    assert seen["data"] == "unset"


def test_the_environment_of_a_child_holds_none_of_what_a_slice_run_leaves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    around = {
        **_AROUND_A_SLICE,
        "MAKEFLAGS": "-j4",
        "MFLAGS": "-j4",
        "MAKELEVEL": "1",
        "PYTEST_WORKERS": "4",
        "PYTEST_ADDOPTS": "-x",
        "COV_CORE_SOURCE": "gd_kit",
    }
    for name, value in around.items():
        monkeypatch.setenv(name, value)

    environment = hermetic_environment()

    assert sorted(set(around) & set(environment)) == []
    assert "PATH" in environment, "the child lost the variables that are not the run's"


def test_a_whole_suite_coverage_run_enforces_the_floor_and_reports(
    tmp_path: Path,
) -> None:
    seen = stand_in_run(tmp_path, "coverage")

    arguments = seen["argv"].split()
    assert f"--cov-fail-under={makefile_value('COVERAGE_FAIL_UNDER')}" in arguments
    assert "--cov-report=" not in arguments


# ---------------------------------------------------------------------------
# the variables, on the command line and in the environment
# ---------------------------------------------------------------------------


@_HOW_GIVEN
@pytest.mark.parametrize("target", ["test", "coverage"])
def test_both_targets_hand_pytest_the_slice_the_variables_name(
    tmp_path: Path,
    target: str,
    environment: dict[str, str],
    arguments: list[str],
) -> None:
    seen = stand_in_run(tmp_path, target, environment=environment, arguments=arguments)

    assert (seen["index"], seen["count"]) == ("2", "4")


@_HOW_GIVEN
def test_a_slice_of_the_coverage_run_writes_its_own_data_and_applies_no_floor(
    tmp_path: Path, environment: dict[str, str], arguments: list[str]
) -> None:
    seen = stand_in_run(
        tmp_path, "coverage", environment=environment, arguments=arguments
    )

    given = seen["argv"].split()
    assert "--cov-fail-under=0" in given
    assert "--cov-report=" in given
    floors = [word for word in given if word.startswith("--cov-fail-under=")]
    assert floors == ["--cov-fail-under=0"]
    assert seen["data"] == f"{default_directory()}/shard-2-of-4"


def test_a_whole_suite_coverage_run_announces_its_gate(tmp_path: Path) -> None:
    seen = stand_in_run(tmp_path, "coverage")

    assert banner_of(seen) == "coverage gate over devcontainer_config and gd_kit"


@_HOW_GIVEN
def test_a_slice_of_the_coverage_run_announces_a_slice_and_no_gate(
    tmp_path: Path, environment: dict[str, str], arguments: list[str]
) -> None:
    seen = stand_in_run(
        tmp_path, "coverage", environment=environment, arguments=arguments
    )

    banner = banner_of(seen)
    assert "gate" not in banner, (
        f"a slice applies no gate, but its banner says {banner!r}"
    )
    assert "slice" in banner
    assert "no floor" in banner


def test_a_slice_of_the_plain_test_run_runs_the_command_of_the_whole_suite(
    tmp_path: Path,
) -> None:
    whole = stand_in_run(tmp_path / "whole", "test")
    sliced = stand_in_run(tmp_path / "sliced", "test", environment=_SLICE)

    assert sliced["argv"] == whole["argv"]


def test_the_directory_of_the_data_is_the_variable_the_combine_reads(
    tmp_path: Path,
) -> None:
    seen = stand_in_run(
        tmp_path,
        "coverage",
        environment={**_SLICE, DIRECTORY_VARIABLE: "elsewhere/data"},
    )

    assert seen["data"] == "elsewhere/data/shard-2-of-4"


# ---------------------------------------------------------------------------
# what the Makefile declares, and once
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", [INDEX_VARIABLE, COUNT_VARIABLE])
def test_each_shard_variable_has_an_empty_default_and_is_exported(name: str) -> None:
    assert re.search(rf"^export {name} \?=\s*$", _makefile_text(), re.MULTILINE), (
        f"the Makefile has no `export {name} ?=` with an empty default"
    )


def test_the_makefile_names_no_number_of_slices() -> None:
    makefile = _makefile_text()

    assert not re.search(rf"{COUNT_VARIABLE}\s*[?:]?=\s*\d", makefile)


def test_the_floor_is_declared_once_and_is_the_one_pyproject_holds() -> None:
    makefile = _makefile_text()
    pyproject = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    declared = re.findall(r"^COVERAGE_FAIL_UNDER :?= (\S+)\s*$", makefile, re.MULTILINE)
    assert len(declared) == 1, "the Makefile must declare the floor exactly once"
    assert float(declared[0]) == pyproject["tool"]["coverage"]["report"]["fail_under"]
    assert not re.search(r"fail-under[= ]+[1-9]", makefile), (
        "a recipe spells a floor of its own instead of using COVERAGE_FAIL_UNDER"
    )


def test_the_whole_suite_run_uses_the_declared_floor() -> None:
    makefile = _makefile_text()

    gate = re.search(r"^COVERAGE_GATE =.*$", makefile, re.MULTILINE)
    assert gate is not None, "the Makefile has no COVERAGE_GATE variable"
    assert "$(COVERAGE_FAIL_UNDER)" in gate.group(0)
    assert "$(COVERAGE_GATE)" in _target_recipe_body(makefile, "coverage")


# ---------------------------------------------------------------------------
# make help
# ---------------------------------------------------------------------------


def options_row(name: str) -> str:
    match = re.search(
        rf'row "{re.escape(name)}=<[a-z]+>"\s+""\s+"([^"]*)"',
        _help_recipe_body(_makefile_text()),
    )
    assert match is not None, f"make help has no OPTIONS row for {name}"
    return match.group(1)


@pytest.mark.parametrize("name", [INDEX_VARIABLE, COUNT_VARIABLE])
def test_make_help_says_with_each_shard_variable_that_no_variable_runs_every_test(
    name: str,
) -> None:
    row = options_row(name)

    assert "every test" in row
    assert INDEX_VARIABLE in row and COUNT_VARIABLE in row


def test_make_help_says_where_the_data_goes_and_its_default() -> None:
    assert f"Default {default_directory()}" in options_row(DIRECTORY_VARIABLE)
