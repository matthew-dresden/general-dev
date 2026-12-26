"""The slices a suite is cut into, and what each runner of a slice runs.

`gd_kit.shards` decides which slice a test belongs to from its node id alone. The cases
pin what a runner and a person rely on: the same id is in the same slice in every
process whatever its hash seed, the slices are disjoint and together hold every test
this repository collects, a test added somewhere moves no other test, and a bad value
of either variable is refused with its name. The last group runs real `pytest` children
with this suite's conftest over a scratch test file, to show that a session keeps
exactly the tests of one slice, in one process and with workers, and that a bad value
stops the session before it runs a test.
"""

from __future__ import annotations

import math
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gd_kit import shards
from gd_kit.shards import COUNT_VARIABLE, INDEX_VARIABLE, Shard, ShardError, slice_of
from test_per_test_timeout import _import_path

_ROOT = find_root(Path(__file__).resolve().parent)

# The counts the slices are checked at: one slice is the whole suite, and the others are
# the sizes a workflow is likely to use.
_COUNTS = (1, 2, 3, 4, 6, 8)

# How long a child pytest gets, read from the environment as every timeout of this
# suite.
_CHILD_TIMEOUT_ENV_VAR = "SHARD_TEST_TIMEOUT_SECONDS"
_DEFAULT_CHILD_TIMEOUT_SECONDS = 300.0

# The variables of a pytest or coverage run around this one, which would change what a
# child does.
_CHILD_DROPPED_PREFIXES = ("PYTEST_", "COV_CORE_", "COVERAGE_")


def _child_environment(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """This process's environment without the shard variables and the variables of a
    pytest or coverage run around it, plus `extra`."""
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(_CHILD_DROPPED_PREFIXES)
        and name not in (INDEX_VARIABLE, COUNT_VARIABLE)
    }
    environment.update(extra or {})
    return environment


def _child_timeout() -> float:
    return read_positive_seconds(_CHILD_TIMEOUT_ENV_VAR, _DEFAULT_CHILD_TIMEOUT_SECONDS)


@cache
def _collected_node_ids() -> tuple[str, ...]:
    """The node id of every test of this repository, as `pytest --collect-only` lists
    them in a child that runs no test and holds no slice."""
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            "tests",
        ],
        cwd=_ROOT,
        env=_child_environment(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_child_timeout(),
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    ids = tuple(line for line in done.stdout.splitlines() if "::" in line)
    assert ids, f"collecting the suite listed no test:\n{done.stdout}"
    assert len(set(ids)) == len(ids), "two collected tests share a node id"
    return ids


# ---------------------------------------------------------------------------
# which slice a test is in
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("count", _COUNTS)
def test_every_slice_from_one_to_the_count_holds_a_collected_test(count: int) -> None:
    slices = {slice_of(node_id, count) for node_id in _collected_node_ids()}

    assert slices == set(range(1, count + 1))


@pytest.mark.parametrize("count", _COUNTS)
def test_the_slices_are_disjoint_and_hold_every_collected_test_together(
    count: int,
) -> None:
    ids = _collected_node_ids()
    held = [
        [node_id for node_id in ids if Shard(index, count).holds(node_id)]
        for index in range(1, count + 1)
    ]

    assert sum(len(one) for one in held) == len(ids), "a test is in two slices"
    assert sorted(node_id for one in held for node_id in one) == sorted(ids), (
        "a test is in no slice"
    )


@pytest.mark.parametrize("count", _COUNTS)
def test_the_slices_of_the_collected_tests_are_about_the_same_size(count: int) -> None:
    ids = _collected_node_ids()
    expected = len(ids) / count
    # Five standard deviations of the number of ids that land in a slice when each lands
    # in it with probability 1 / count: an even hash stays inside it, and a hash that
    # favors a slice does not.
    allowed = 5 * math.sqrt(len(ids) * (1 / count) * (1 - 1 / count))

    sizes = [
        sum(1 for node_id in ids if slice_of(node_id, count) == index)
        for index in range(1, count + 1)
    ]

    assert all(abs(size - expected) <= allowed for size in sizes), (sizes, expected)


_SLICE_PROGRAM = (
    "import sys\n"
    "from gd_kit.shards import slice_of\n"
    "count = int(sys.argv[1])\n"
    "print(' '.join(str(slice_of(node_id, count)) for node_id in sys.argv[2:]))\n"
)


@pytest.mark.parametrize("seed", ["0", "1", "424242"])
def test_the_slice_of_a_test_does_not_depend_on_the_hash_seed_of_the_process(
    seed: str,
) -> None:
    ids = _collected_node_ids()
    sample = ids[:: max(1, len(ids) // 300)]
    count = 7
    source = os.pathsep.join(
        filter(
            None,
            [
                str(_ROOT / "packages" / "gd-kit" / "src"),
                os.environ.get("PYTHONPATH"),
            ],
        )
    )

    done = subprocess.run(
        [sys.executable, "-c", _SLICE_PROGRAM, str(count), *sample],
        env=_child_environment({"PYTHONHASHSEED": seed, "PYTHONPATH": source}),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_child_timeout(),
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == [str(slice_of(node_id, count)) for node_id in sample]


# ---------------------------------------------------------------------------
# the two variables
# ---------------------------------------------------------------------------


def test_neither_variable_set_means_every_test() -> None:
    assert shards.read_shard({}) is None


@pytest.mark.parametrize(
    "environ",
    [
        pytest.param({INDEX_VARIABLE: "", COUNT_VARIABLE: ""}, id="both-empty"),
        pytest.param({INDEX_VARIABLE: ""}, id="index-empty"),
        pytest.param({COUNT_VARIABLE: ""}, id="count-empty"),
    ],
)
def test_empty_variables_are_the_same_as_unset_ones(environ: dict[str, str]) -> None:
    assert shards.read_shard(environ) is None


@pytest.mark.parametrize(
    ("index", "count"), [("1", "1"), ("1", "4"), ("4", "4"), ("3", "10")]
)
def test_the_two_variables_name_one_slice(index: str, count: str) -> None:
    shard = shards.read_shard({INDEX_VARIABLE: index, COUNT_VARIABLE: count})

    assert shard == Shard(int(index), int(count))


_FROM_ONE_TO_FOUR = {COUNT_VARIABLE: "4"}


def _with_index(value: str) -> dict[str, str]:
    return {INDEX_VARIABLE: value, **_FROM_ONE_TO_FOUR}


def _with_count(value: str) -> dict[str, str]:
    return {INDEX_VARIABLE: "1", COUNT_VARIABLE: value}


@pytest.mark.parametrize(
    ("environ", "named"),
    [
        pytest.param({COUNT_VARIABLE: "4"}, INDEX_VARIABLE, id="count-only"),
        pytest.param({INDEX_VARIABLE: "2"}, COUNT_VARIABLE, id="index-only"),
        pytest.param(
            {INDEX_VARIABLE: "2", COUNT_VARIABLE: ""}, COUNT_VARIABLE, id="count-empty"
        ),
        pytest.param(
            {INDEX_VARIABLE: "", COUNT_VARIABLE: "4"}, INDEX_VARIABLE, id="index-empty"
        ),
        pytest.param(_with_index("0"), INDEX_VARIABLE, id="index-zero"),
        pytest.param(_with_index("5"), INDEX_VARIABLE, id="index-over-the-count"),
        pytest.param(_with_index("-1"), INDEX_VARIABLE, id="index-negative"),
        pytest.param(_with_index("two"), INDEX_VARIABLE, id="index-a-word"),
        pytest.param(_with_index("1.5"), INDEX_VARIABLE, id="index-fractional"),
        pytest.param(_with_index(" 2"), INDEX_VARIABLE, id="index-with-a-space"),
        pytest.param(_with_index("02"), INDEX_VARIABLE, id="index-leading-zero"),
        pytest.param(_with_index("+2"), INDEX_VARIABLE, id="index-with-a-sign"),
        pytest.param(_with_index("\u0662"), INDEX_VARIABLE, id="index-other-digits"),
        pytest.param(_with_count("0"), COUNT_VARIABLE, id="count-zero"),
        pytest.param(_with_count("-3"), COUNT_VARIABLE, id="count-negative"),
        pytest.param(_with_count("many"), COUNT_VARIABLE, id="count-a-word"),
        pytest.param(_with_count("2.0"), COUNT_VARIABLE, id="count-fractional"),
        pytest.param(_with_count("1_0"), COUNT_VARIABLE, id="count-with-a-separator"),
    ],
)
def test_a_bad_combination_is_refused_and_the_message_names_the_variable(
    environ: dict[str, str], named: str
) -> None:
    with pytest.raises(ShardError) as refused:
        shards.read_shard(environ)

    assert named in str(refused.value)


def test_the_count_alone_is_read_for_a_caller_that_has_no_index() -> None:
    assert shards.read_count({COUNT_VARIABLE: "6"}) == 6


@pytest.mark.parametrize(
    "environ", [{}, {COUNT_VARIABLE: ""}, {COUNT_VARIABLE: "0"}, {COUNT_VARIABLE: "x"}]
)
def test_the_count_alone_is_refused_when_it_is_unset_or_bad(
    environ: dict[str, str],
) -> None:
    with pytest.raises(ShardError, match=COUNT_VARIABLE):
        shards.read_count(environ)


def test_a_slice_of_no_slices_is_refused() -> None:
    with pytest.raises(ShardError, match=COUNT_VARIABLE):
        slice_of("tests/test_x.py::test_y", 0)


# ---------------------------------------------------------------------------
# a real session keeps one slice
# ---------------------------------------------------------------------------

_SCRATCH_FILE = "test_scratch.py"
_SCRATCH_CASES = 26

# The suite's own conftest, which a child loads as a plugin of this name: the scratch
# folder has none, and this one is what reads the two variables.
_SUITE_CONFTEST = "conftest"

_PASSED = re.compile(r"^PASSED (\S+)$", re.MULTILINE)


def _scratch_source(cases: Sequence[int]) -> str:
    return (
        "import pytest\n\n\n"
        f'@pytest.mark.parametrize("case", {list(cases)!r})\n'
        "def test_case(case):\n"
        "    assert isinstance(case, int)\n"
    )


def _session(
    scratch: Path,
    variables: Mapping[str, str],
    *,
    cases: Sequence[int] = tuple(range(_SCRATCH_CASES)),
    arguments: Sequence[str] = (),
    source: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """A real `pytest` child over scratch tests, with this suite's conftest and this
    repository's configuration, and `variables` set. It lists every test that passed.
    The tests are `source` when it is given, and a parametrized case per number of
    `cases` when not."""
    (scratch / _SCRATCH_FILE).write_text(
        _scratch_source(cases) if source is None else source, encoding="utf-8"
    )
    environment = _child_environment(variables)
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, [_import_path(), environment.get("PYTHONPATH")])
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            _SUITE_CONFTEST,
            "-p",
            "no:cacheprovider",
            "-c",
            str(_ROOT / "pyproject.toml"),
            f"--rootdir={scratch}",
            "-q",
            "-rA",
            *arguments,
            str(scratch / _SCRATCH_FILE),
        ],
        cwd=scratch,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_child_timeout(),
        check=False,
    )


def _passed(done: subprocess.CompletedProcess[str]) -> list[str]:
    assert done.returncode == 0, done.stdout + done.stderr
    return _PASSED.findall(done.stdout)


def _slices_of_a_session(
    tmp_path: Path,
    count: int,
    *,
    cases: Sequence[int] = tuple(range(_SCRATCH_CASES)),
    arguments: Sequence[str] = (),
) -> list[list[str]]:
    held: list[list[str]] = []
    for index in range(1, count + 1):
        scratch = tmp_path / f"slice-{index}"
        scratch.mkdir()
        variables = {INDEX_VARIABLE: str(index), COUNT_VARIABLE: str(count)}
        held.append(
            _passed(_session(scratch, variables, cases=cases, arguments=arguments))
        )
    return held


@pytest.fixture(scope="module")
def _every_scratch_test(tmp_path_factory: pytest.TempPathFactory) -> list[str]:
    everything = _passed(_session(tmp_path_factory.mktemp("whole"), {}))
    assert len(everything) == _SCRATCH_CASES
    return everything


@pytest.mark.parametrize(
    ("count", "arguments"),
    [
        pytest.param(2, [], id="two-serial"),
        pytest.param(3, [], id="three-serial"),
        pytest.param(5, [], id="five-serial"),
        pytest.param(3, ["-n", "2"], id="three-with-workers"),
    ],
)
def test_the_slices_of_a_session_are_disjoint_and_together_every_test(
    tmp_path: Path,
    _every_scratch_test: list[str],
    count: int,
    arguments: list[str],
) -> None:
    held = _slices_of_a_session(tmp_path, count, arguments=arguments)

    assert all(held), "a slice ran no test"
    assert sum(len(one) for one in held) == len(_every_scratch_test)
    assert sorted(node_id for one in held for node_id in one) == sorted(
        _every_scratch_test
    )


def test_a_session_keeps_the_tests_the_slice_function_puts_in_its_slice(
    tmp_path: Path, _every_scratch_test: list[str]
) -> None:
    count = 3

    held = _slices_of_a_session(tmp_path, count)

    for index, one in enumerate(held, start=1):
        assert sorted(one) == sorted(
            node_id
            for node_id in _every_scratch_test
            if slice_of(node_id, count) == index
        )


def test_a_test_added_in_front_of_the_others_moves_none_of_them(
    tmp_path: Path, _every_scratch_test: list[str]
) -> None:
    """The new case comes first in the file, so every other test's position moves by
    one, and a slice chosen by position would move them all."""
    count = 3
    (tmp_path / "before").mkdir()
    (tmp_path / "after").mkdir()

    before = _slices_of_a_session(tmp_path / "before", count)
    after = _slices_of_a_session(
        tmp_path / "after", count, cases=[-1, *range(_SCRATCH_CASES)]
    )

    for held_before, held_after in zip(before, after, strict=True):
        assert set(held_before) <= set(held_after)


def test_the_tests_a_slice_leaves_out_are_reported_as_deselected(
    tmp_path: Path, _every_scratch_test: list[str]
) -> None:
    done = _session(tmp_path, {INDEX_VARIABLE: "1", COUNT_VARIABLE: "3"})

    kept = _passed(done)
    assert f"{len(_every_scratch_test) - len(kept)} deselected" in done.stdout


_ENVIRONMENT_PROBE = (
    "import os\n\n\n"
    "def test_the_session_of_a_slice_hides_the_slice_from_its_tests():\n"
    f"    assert not {{{INDEX_VARIABLE!r}, {COUNT_VARIABLE!r}}} & set(os.environ)\n"
)


@pytest.mark.parametrize("arguments", [[], ["-n", "2"]], ids=["serial", "workers"])
def test_a_test_of_a_slice_does_not_see_the_variables_a_session_it_starts_would_read(
    tmp_path: Path, arguments: list[str]
) -> None:
    """A test that starts a pytest session of its own would otherwise run a slice of
    that session too."""
    done = _session(
        tmp_path,
        {INDEX_VARIABLE: "1", COUNT_VARIABLE: "1"},
        arguments=arguments,
        source=_ENVIRONMENT_PROBE,
    )

    assert len(_passed(done)) == 1


@pytest.mark.parametrize(
    ("variables", "named"),
    [
        pytest.param({COUNT_VARIABLE: "4"}, INDEX_VARIABLE, id="count-only"),
        pytest.param({INDEX_VARIABLE: "2"}, COUNT_VARIABLE, id="index-only"),
        pytest.param(_with_index("0"), INDEX_VARIABLE, id="index-zero"),
        pytest.param(_with_index("5"), INDEX_VARIABLE, id="index-over-the-count"),
        pytest.param(_with_count("x"), COUNT_VARIABLE, id="count-a-word"),
    ],
)
def test_a_session_with_a_bad_variable_stops_before_it_runs_a_test(
    tmp_path: Path, variables: dict[str, str], named: str
) -> None:
    done = _session(tmp_path, variables)

    assert done.returncode == pytest.ExitCode.USAGE_ERROR, done.stdout + done.stderr
    assert named in done.stderr
    assert not _PASSED.findall(done.stdout), "a bad variable still ran tests"
