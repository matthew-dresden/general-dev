"""The coverage data of a suite's slices: which files there must be, and the combine.

`gd_kit.coverage_shards` combines the data files the slices of a suite wrote and applies
the floor to the total, and it first requires that the data of every slice is there and
nothing else is. The cases here run `coverage run` for real over a scratch project,
once for each slice, so the files are what a slice writes, and then check what the
module does with them: it accepts exactly the files the count calls for, fails for each
way a set can be wrong and names the file, adds the slices up so that the total is the
total of the whole suite, and fails a total under the floor. A fake runner shows the
commands it starts, and the command line shows its exit statuses.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

import pytest
from coverage_shard_support import (
    COMPLETE_MODULE_SOURCE,
    COVERAGE_TIMEOUT_ENV_VAR,
    MODULE_SOURCE,
    hermetic_environment,
    write_slice_data,
)
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gd_kit import coverage_shards
from gd_kit.coverage_shards import CoverageShardError, UsageError
from gd_kit.runner import CommandError
from gd_kit.shards import COUNT_VARIABLE

_ROOT = find_root(Path(__file__).resolve().parent)

TEMPLATE = "shard-{index}-of-{count}"
_DIRECTORY_VARIABLE = "SLICE_DATA_DIRECTORY"

# The floor the cases use where the floor is not what they are about: below the total of
# a complete scratch project and above the total of one slice of it.
_FLOOR = 90


@pytest.fixture(autouse=True)
def _hermetic_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Run in a scratch folder, which holds no configuration of coverage's, with the
    coverage variables of the run around this test gone and the combined data going to
    the folder, so the combine and the report read and write nothing of this
    repository's."""
    for name in list(os.environ):
        if name.startswith(("COV_CORE_", "COVERAGE_")):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COVERAGE_FILE", str(tmp_path / "combined" / ".coverage"))


def _slices(
    tmp_path: Path, count: int = 2, *, source: str = COMPLETE_MODULE_SOURCE
) -> Path:
    """A folder with the data file of each of `count` slices, for a count of two or
    fewer: the second slice runs the second function."""
    data = tmp_path / "data"
    for index in range(1, count + 1):
        name = TEMPLATE.format(index=index, count=count)
        write_slice_data(tmp_path / "project", data / name, index, source=source)
    return data


# ---------------------------------------------------------------------------
# the names a set of slices must have
# ---------------------------------------------------------------------------


def test_each_slice_from_one_to_the_count_has_a_name_of_its_own() -> None:
    assert coverage_shards.expected_names(TEMPLATE, 3) == (
        "shard-1-of-3",
        "shard-2-of-3",
        "shard-3-of-3",
    )


@pytest.mark.parametrize(
    "template",
    ["shard-{index}", "shard-of-{count}", "shard"],
    ids=["no-count", "no-index", "neither"],
)
def test_a_template_that_would_give_two_slices_one_name_is_refused(
    template: str,
) -> None:
    with pytest.raises(UsageError, match="has no"):
        coverage_shards.expected_names(template, 2)


# ---------------------------------------------------------------------------
# the set of files
# ---------------------------------------------------------------------------


def test_a_directory_with_exactly_the_data_of_every_slice_is_accepted(
    tmp_path: Path,
) -> None:
    data = _slices(tmp_path)

    found = coverage_shards.check_data_files(data, TEMPLATE, 2)

    assert found == (data / "shard-1-of-2", data / "shard-2-of-2")


def test_the_files_are_found_at_any_depth_as_a_downloaded_artifact_holds_them(
    tmp_path: Path,
) -> None:
    flat = _slices(tmp_path)
    nested = tmp_path / "downloaded"
    for index, path in enumerate(sorted(flat.iterdir()), start=1):
        folder = nested / f"coverage-shard-{index}"
        folder.mkdir(parents=True)
        path.rename(folder / path.name)

    found = coverage_shards.check_data_files(nested, TEMPLATE, 2)

    assert [path.name for path in found] == ["shard-1-of-2", "shard-2-of-2"]


def test_a_missing_slice_is_named(tmp_path: Path) -> None:
    data = _slices(tmp_path)
    (data / "shard-2-of-2").rename(tmp_path / "moved-away")

    with pytest.raises(CoverageShardError, match="missing: shard-2-of-2"):
        coverage_shards.check_data_files(data, TEMPLATE, 2)


def test_an_empty_directory_misses_every_slice(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()

    with pytest.raises(CoverageShardError) as refused:
        coverage_shards.check_data_files(data, TEMPLATE, 3)

    for index in (1, 2, 3):
        assert f"missing: shard-{index}-of-3" in str(refused.value)


@pytest.mark.parametrize(
    "extra",
    ["shard-3-of-2", "shard-1-of-3", "notes.txt", "nested/shard-9-of-2"],
    ids=["index-past-the-count", "another-count", "unrelated-file", "nested"],
)
def test_a_file_the_count_does_not_call_for_is_named(
    tmp_path: Path, extra: str
) -> None:
    data = _slices(tmp_path)
    (data / extra).parent.mkdir(parents=True, exist_ok=True)
    (data / extra).write_bytes(b"not wanted")

    with pytest.raises(CoverageShardError) as refused:
        coverage_shards.check_data_files(data, TEMPLATE, 2)

    assert f"unexpected file: {extra}" in str(refused.value)


def test_one_name_found_in_two_places_is_a_duplicate_and_both_places_are_named(
    tmp_path: Path,
) -> None:
    data = _slices(tmp_path)
    (data / "again").mkdir()
    (data / "again" / "shard-1-of-2").write_bytes((data / "shard-1-of-2").read_bytes())

    with pytest.raises(CoverageShardError) as refused:
        coverage_shards.check_data_files(data, TEMPLATE, 2)

    message = str(refused.value)
    assert "duplicate: shard-1-of-2 is in again/shard-1-of-2, shard-1-of-2" in message


def test_a_file_that_is_not_a_database_is_unreadable_and_named(tmp_path: Path) -> None:
    data = _slices(tmp_path)
    (data / "shard-2-of-2").write_bytes(b"this is not a coverage data file\n")

    with pytest.raises(CoverageShardError) as refused:
        coverage_shards.check_data_files(data, TEMPLATE, 2)

    assert "unreadable: shard-2-of-2: file is not a database" in str(refused.value)


def test_a_database_that_is_not_coverage_data_is_unreadable(tmp_path: Path) -> None:
    data = _slices(tmp_path)
    (data / "shard-1-of-2").unlink()
    with closing(sqlite3.connect(data / "shard-1-of-2")) as connection:
        connection.execute("CREATE TABLE other (value TEXT)")
        connection.commit()

    with pytest.raises(
        CoverageShardError, match="unreadable: shard-1-of-2: no such table"
    ):
        coverage_shards.check_data_files(data, TEMPLATE, 2)


def test_a_data_file_cut_short_is_unreadable(tmp_path: Path) -> None:
    data = _slices(tmp_path)
    whole = (data / "shard-1-of-2").read_bytes()
    (data / "shard-1-of-2").write_bytes(whole[: len(whole) // 3])

    with pytest.raises(CoverageShardError, match="unreadable: shard-1-of-2"):
        coverage_shards.check_data_files(data, TEMPLATE, 2)


def test_every_problem_is_reported_at_once(tmp_path: Path) -> None:
    data = _slices(tmp_path, 2)
    (data / "shard-1-of-2").write_bytes(b"corrupt")
    (data / "shard-2-of-2").unlink()
    (data / "stray").write_bytes(b"stray")

    with pytest.raises(CoverageShardError) as refused:
        coverage_shards.check_data_files(data, TEMPLATE, 2)

    message = str(refused.value)
    assert "missing: shard-2-of-2" in message
    assert "unexpected file: stray" in message
    assert "unreadable: shard-1-of-2" in message


def test_a_directory_that_is_not_there_is_named(tmp_path: Path) -> None:
    with pytest.raises(CoverageShardError, match="is not a directory"):
        coverage_shards.check_data_files(tmp_path / "absent", TEMPLATE, 2)


# ---------------------------------------------------------------------------
# the combine
# ---------------------------------------------------------------------------


def test_the_total_is_that_of_the_slices_together_not_of_either_alone(
    tmp_path: Path,
) -> None:
    """Each slice runs one of the two functions, so each alone reaches 75 percent of the
    module and both together reach all of it: a floor of 100 passes only if the data of
    the two is added up."""
    data = _slices(tmp_path)

    report = coverage_shards.combine(data, TEMPLATE, 2, 100)

    assert "100%" in report


def test_the_files_of_the_slices_are_left_where_they_were(tmp_path: Path) -> None:
    data = _slices(tmp_path)
    before = sorted(path.name for path in data.iterdir())

    coverage_shards.combine(data, TEMPLATE, 2, _FLOOR)

    assert sorted(path.name for path in data.iterdir()) == before


def test_a_total_under_the_floor_fails_and_says_so(tmp_path: Path) -> None:
    data = _slices(tmp_path, source=MODULE_SOURCE)

    with pytest.raises(CoverageShardError) as refused:
        coverage_shards.combine(data, TEMPLATE, 2, _FLOOR)

    message = str(refused.value)
    assert f"less than fail-under={_FLOOR}" in message
    assert "coverage report exited 2" in message


def test_a_missing_slice_fails_the_combine_before_any_data_is_combined(
    tmp_path: Path,
) -> None:
    data = _slices(tmp_path)
    (data / "shard-2-of-2").rename(tmp_path / "moved-away")

    with pytest.raises(CoverageShardError, match="missing: shard-2-of-2"):
        coverage_shards.combine(data, TEMPLATE, 2, 0)

    assert not (tmp_path / "combined").exists(), "the data was combined anyway"


def test_a_corrupt_slice_fails_the_combine_where_coverage_itself_would_not(
    tmp_path: Path,
) -> None:
    data = _slices(tmp_path)
    (data / "shard-2-of-2").write_bytes(b"corrupt")

    with pytest.raises(CoverageShardError, match="unreadable: shard-2-of-2"):
        coverage_shards.combine(data, TEMPLATE, 2, 0)

    assert not (tmp_path / "combined").exists(), "the data was combined anyway"


@pytest.mark.parametrize("floor", [-1.0, 100.5])
def test_a_floor_that_is_not_a_percentage_is_refused(
    tmp_path: Path, floor: float
) -> None:
    with pytest.raises(UsageError, match="percentage"):
        coverage_shards.combine(tmp_path, TEMPLATE, 2, floor)


class _Runner:
    """A runner that records each command and answers the next status in its list."""

    def __init__(self, statuses: Sequence[int], output: str = "output\n") -> None:
        self.commands: list[list[str]] = []
        self._statuses = list(statuses)
        self._output = output

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        self.commands.append(list(argv))
        return subprocess.CompletedProcess(
            list(argv), self._statuses.pop(0), self._output, ""
        )


def test_the_combine_and_the_report_run_under_the_interpreter_of_this_module(
    tmp_path: Path,
) -> None:
    data = _slices(tmp_path)
    runner = _Runner([0, 0])

    coverage_shards.combine(data, TEMPLATE, 2, 90, runner=runner)

    assert runner.commands == [
        [
            sys.executable,
            "-m",
            "coverage",
            "combine",
            "--keep",
            str(data / "shard-1-of-2"),
            str(data / "shard-2-of-2"),
        ],
        [sys.executable, "-m", "coverage", "report", "--fail-under=90"],
    ]


def test_a_combine_that_fails_stops_before_the_report(tmp_path: Path) -> None:
    runner = _Runner([3])

    with pytest.raises(CoverageShardError, match="coverage combine exited 3"):
        coverage_shards.combine(_slices(tmp_path), TEMPLATE, 2, 90, runner=runner)

    assert len(runner.commands) == 1


def test_the_text_of_the_combine_and_the_report_is_returned(tmp_path: Path) -> None:
    report = coverage_shards.combine(
        _slices(tmp_path), TEMPLATE, 2, 90, runner=_Runner([0, 0], "line\n")
    )

    assert report == "line\nline\n"


def test_a_runner_that_cannot_start_coverage_is_reported_as_a_command_error(
    tmp_path: Path,
) -> None:
    def missing(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(argv[0])

    with pytest.raises(CommandError, match="is not installed"):
        coverage_shards.combine(_slices(tmp_path), TEMPLATE, 2, 90, runner=missing)


# ---------------------------------------------------------------------------
# the command
# ---------------------------------------------------------------------------


def _arguments(floor: str = str(_FLOOR)) -> list[str]:
    return [
        "combine",
        "--directory-env",
        _DIRECTORY_VARIABLE,
        "--file-template",
        TEMPLATE,
        "--fail-under",
        floor,
    ]


def _environment(data: Path, count: str = "2") -> dict[str, str]:
    return {_DIRECTORY_VARIABLE: str(data), COUNT_VARIABLE: count}


def test_the_command_exits_0_and_prints_the_report_when_every_slice_is_there(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _slices(tmp_path)

    status = coverage_shards.main(_arguments(), _environment(data))

    assert status == 0
    assert "100%" in capsys.readouterr().out


def test_the_command_exits_1_naming_the_problem_when_a_slice_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _slices(tmp_path)

    status = coverage_shards.main(_arguments(), _environment(data, count="3"))

    assert status == 1
    printed = capsys.readouterr().err
    assert printed.startswith("ERROR:")
    assert "missing: shard-3-of-3" in printed


def test_the_command_exits_1_for_a_total_under_the_floor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _slices(tmp_path, source=MODULE_SOURCE)

    status = coverage_shards.main(_arguments(), _environment(data))

    assert status == 1
    assert "fail-under" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("environment", "named"),
    [
        pytest.param({_DIRECTORY_VARIABLE: "x"}, COUNT_VARIABLE, id="count-unset"),
        pytest.param(
            {_DIRECTORY_VARIABLE: "x", COUNT_VARIABLE: "0"},
            COUNT_VARIABLE,
            id="count-zero",
        ),
        pytest.param({COUNT_VARIABLE: "2"}, _DIRECTORY_VARIABLE, id="directory-unset"),
        pytest.param(
            {_DIRECTORY_VARIABLE: "", COUNT_VARIABLE: "2"},
            _DIRECTORY_VARIABLE,
            id="directory-empty",
        ),
    ],
)
def test_the_command_exits_2_naming_a_variable_it_cannot_work_from(
    environment: dict[str, str], named: str, capsys: pytest.CaptureFixture[str]
) -> None:
    status = coverage_shards.main(_arguments(), environment)

    assert status == 2
    assert named in capsys.readouterr().err


def test_the_command_exits_2_for_a_template_that_names_no_slice_apart(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arguments = _arguments()
    arguments[arguments.index(TEMPLATE)] = "shard"

    status = coverage_shards.main(arguments, _environment(tmp_path))

    assert status == 2
    assert "has no" in capsys.readouterr().err


def test_the_command_refuses_a_call_without_its_arguments() -> None:
    with pytest.raises(SystemExit) as refused:
        coverage_shards.main(["combine"], {})

    assert refused.value.code == 2


def test_the_module_runs_as_a_command_of_its_own(tmp_path: Path) -> None:
    data = _slices(tmp_path)
    environment = hermetic_environment(
        {
            **_environment(data),
            "PYTHONPATH": str(_ROOT / "packages" / "gd-kit" / "src"),
            "COVERAGE_FILE": str(tmp_path / "combined" / ".coverage"),
        }
    )

    done = subprocess.run(
        [sys.executable, "-m", "gd_kit.coverage_shards", *_arguments("100")],
        cwd=tmp_path,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(COVERAGE_TIMEOUT_ENV_VAR, 120.0),
        check=False,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert "100%" in done.stdout


def test_a_damaged_database_is_reported_by_its_own_words(tmp_path: Path) -> None:
    """A shard file that is an SQLite database at all but is damaged inside is its
    own kind of unreadable, named the way the check names it."""
    from gd_kit.coverage_shards import _unreadable

    damaged = tmp_path / "damaged"
    with closing(sqlite3.connect(str(damaged))) as connection:
        connection.execute("PRAGMA page_size = 512")
        connection.execute("CREATE TABLE file (a)")
        connection.execute("INSERT INTO file VALUES (1)")
    with open(damaged, "r+b") as handle:
        handle.seek(512)
        handle.write(b"\x00" * 256)

    assert _unreadable(damaged) is not None, (
        "a damaged database is refused, whatever words sqlite answers with"
    )


def test_a_database_sqlite_answers_with_damage_is_named_its_own_way(
    tmp_path: Path,
) -> None:
    """A shard file sqlite opens but whose `quick_check` reports damage in
    rows instead of refusing is the branch between the two: the database is
    connected, the check answers, and the answer is not `ok`. The freelist
    headers name a page the file does not hold, which no read of the `file`
    table ever touches, so the words are exactly the check's own and the
    combine names the file unreadable by them.
    """
    import struct

    from gd_kit.coverage_shards import _unreadable

    answered = tmp_path / "answered"
    with closing(sqlite3.connect(str(answered))) as connection:
        connection.execute("CREATE TABLE file (a)")
        connection.execute("INSERT INTO file VALUES (1)")
    raw = bytearray(answered.read_bytes())
    raw[32:36] = struct.pack(">I", 99)
    raw[36:40] = struct.pack(">I", 1)
    answered.write_bytes(raw)

    assert _unreadable(answered) == "the database is damaged"

    data = tmp_path / "data"
    data.mkdir()
    (data / "shard-1-of-1").write_bytes(answered.read_bytes())
    with pytest.raises(
        CoverageShardError,
        match="unreadable: shard-1-of-1: the database is damaged",
    ):
        coverage_shards.check_data_files(data, "shard-{index}-of-{count}", 1)


def test_a_command_failure_is_printed_and_exits_two(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The combine's runner failing (the coverage binary it starts, say) is the
    runner's own message on stderr and exit 2, never a traceback."""
    from gd_kit.coverage_shards import main

    data = _slices(tmp_path)
    # The combine's last step starts : with the
    # interpreter pointed at a file that is not there, that start is refused,
    # which is the command failure this handler exists for.
    monkeypatch.setattr(sys, "executable", str(tmp_path / "no-python"))

    exit_code = main(
        [
            "combine",
            "--directory-env",
            "COVERAGE_DATA_DIR",
            "--file-template",
            TEMPLATE,
            "--fail-under",
            "100",
        ],
        environ={"TEST_SHARD_COUNT": "2", "COVERAGE_DATA_DIR": str(data)},
    )

    assert exit_code == 2
    assert "not installed or not on PATH" in capsys.readouterr().err
