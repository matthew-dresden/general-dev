"""The coverage data of the slices of a suite, and the combine that enforces the floor.

Every slice of a suite (`gd_kit.shards`) runs under coverage and writes one data file,
named by a template with the slice's index and the number of slices in it, such as
`shard-2-of-4`. The coverage of the whole suite is the combine of those files, and it
means something only when every slice is in it: a slice that is missing lowers the total
or, with a floor low enough, hides that the slice never ran. So `combine` first requires
that a directory, searched at every depth because a downloaded artifact sits in a folder
of its own, holds exactly one file for each index from 1 to the count and nothing else.
Each problem is named:

- `missing`: a file the count calls for is not there;
- `unexpected file`: a file the count does not call for is there, such as the data of a
  run with another count;
- `duplicate`: one file name is found in more than one place;
- `unreadable`: a file is there and is not a readable coverage data file.

The last check is this module's own because `coverage combine` skips a data file it
cannot read with a warning and exits 0, so a corrupt slice would pass as a smaller
suite. A coverage data file is an SQLite database, which the standard library reads, so
this module reads each file with it and imports nothing else.

The combine and the report are run by `python -m coverage`, started with the interpreter
that runs this module, so the module must run where coverage is installed (`make
coverage-combine` runs it under the locked dev group). The floor is given by the caller,
who declares it once for the whole-suite run and for this one.

    python3 -m gd_kit.coverage_shards combine --directory-env COVERAGE_DATA_DIR \\
        --file-template 'shard-{index}-of-{count}' --fail-under 100

The count of slices is read from `TEST_SHARD_COUNT`, the variable that names it for the
slices themselves. The exit status is 0 when the data is complete and the total reaches
the floor, 1 when the data is not complete or the total is under the floor, and 2 when
the command could not run, with `ERROR:` on standard error.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from contextlib import closing
from pathlib import Path

from gd_kit.runner import CommandError, Runner, run, subprocess_runner
from gd_kit.shards import ShardError, read_count

INDEX_PLACEHOLDER = "{index}"
COUNT_PLACEHOLDER = "{count}"

_MAX_PERCENT = 100


class CoverageShardError(RuntimeError):
    """The data of the slices is not complete or not readable, or the total is under the
    floor; the message names each problem."""


class UsageError(ValueError):
    """A template, a floor or a variable the command cannot work from."""


def expected_names(template: str, count: int) -> tuple[str, ...]:
    """The file name of each slice from 1 to `count`; the template holds both
    placeholders, so no two slices share a name."""
    for placeholder in (INDEX_PLACEHOLDER, COUNT_PLACEHOLDER):
        if placeholder not in template:
            raise UsageError(
                f"the file template {template!r} has no {placeholder}, so the slices "
                "would not have names of their own"
            )
    return tuple(
        template.replace(INDEX_PLACEHOLDER, str(index)).replace(
            COUNT_PLACEHOLDER, str(count)
        )
        for index in range(1, count + 1)
    )


def _unreadable(path: Path) -> str | None:
    """Why `path` is not a readable coverage data file, or None when it is one.

    A coverage data file is an SQLite database with a `file` table, which every data
    file has and no other database is likely to.
    """
    try:
        with closing(
            sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        ) as connection:
            if connection.execute("PRAGMA quick_check").fetchone() != ("ok",):
                return "the database is damaged"
            connection.execute("SELECT count(*) FROM file").fetchone()
    except sqlite3.DatabaseError as error:
        return str(error)
    return None


def check_data_files(directory: Path, template: str, count: int) -> tuple[Path, ...]:
    """The data file of each slice from 1 to `count`, in order, when `directory` holds
    exactly those and each is readable; otherwise an error that names every problem."""
    names = expected_names(template, count)
    if not directory.is_dir():
        raise CoverageShardError(f"{directory} is not a directory")
    found: dict[str, list[Path]] = {}
    for path in sorted(directory.rglob("*")):
        if path.is_file():
            found.setdefault(path.name, []).append(path)
    problems = [f"missing: {name}" for name in names if name not in found]
    for name, paths in found.items():
        places = ", ".join(str(path.relative_to(directory)) for path in paths)
        if name not in names:
            problems.append(f"unexpected file: {places}")
        elif len(paths) > 1:
            problems.append(f"duplicate: {name} is in {places}")
    for name in names:
        if len(found.get(name, [])) == 1:
            path = found[name][0]
            reason = _unreadable(path)
            if reason is not None:
                problems.append(f"unreadable: {path.relative_to(directory)}: {reason}")
    if problems:
        raise CoverageShardError(
            f"the coverage data in {directory} is not that of {count} slices:\n  "
            + "\n  ".join(problems)
        )
    return tuple(found[name][0] for name in names)


def _coverage(runner: Runner, *arguments: str) -> tuple[int, str]:
    """`python -m coverage <arguments>`: its exit status and everything it printed."""
    done = run(runner, [sys.executable, "-m", "coverage", *arguments])
    return done.returncode, done.stdout + done.stderr


def combine(
    directory: Path,
    template: str,
    count: int,
    fail_under: float,
    *,
    runner: Runner = subprocess_runner,
) -> str:
    """Combine the data of the `count` slices in `directory` and report the total of the
    suite against `fail_under`; the text of both, when the total reaches it."""
    if not 0 <= fail_under <= _MAX_PERCENT:
        raise UsageError(
            f"the floor must be a percentage from 0 to {_MAX_PERCENT}, "
            f"got {fail_under:g}"
        )
    files = check_data_files(directory, template, count)
    status, combined = _coverage(runner, "combine", "--keep", *map(str, files))
    if status != 0:
        raise CoverageShardError(f"coverage combine exited {status}:\n{combined}")
    status, report = _coverage(runner, "report", f"--fail-under={fail_under:g}")
    if status != 0:
        raise CoverageShardError(
            f"{combined}{report}\ncoverage report exited {status}: the total is under "
            f"the floor of {fail_under:g} or the report could not be made"
        )
    return f"{combined}{report}"


def _directory_from(environ: Mapping[str, str], variable: str) -> Path:
    value = environ.get(variable, "")
    if value == "":
        raise UsageError(f"{variable} is not set; give the directory of the data files")
    return Path(value)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m gd_kit.coverage_shards",
        description="Check, combine and gate the coverage data of a suite's slices.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    combining = commands.add_parser(
        "combine", help="check the data of every slice, combine it and apply the floor"
    )
    combining.add_argument(
        "--directory-env",
        required=True,
        metavar="VARIABLE",
        help="the environment variable that holds the directory of the data files",
    )
    combining.add_argument(
        "--file-template",
        required=True,
        help=(
            f"the file name of a slice, with {INDEX_PLACEHOLDER} and "
            f"{COUNT_PLACEHOLDER} in it"
        ),
    )
    combining.add_argument(
        "--fail-under",
        required=True,
        type=float,
        help="the total, in percent, the combined coverage must reach",
    )
    return parser


def main(argv: Sequence[str], environ: Mapping[str, str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    environment = os.environ if environ is None else environ
    try:
        count = read_count(environment)
        directory = _directory_from(environment, arguments.directory_env)
        print(
            combine(directory, arguments.file_template, count, arguments.fail_under),
            end="",
        )
    except CoverageShardError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except (ShardError, UsageError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    except CommandError as error:
        # The runner's own message already starts with `ERROR:`.
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
