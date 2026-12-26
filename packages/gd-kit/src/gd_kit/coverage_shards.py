"""The coverage data of a suite's slices, and the combine that applies the floor."""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from gd_kit.runner import Runner, subprocess_runner

INDEX_PLACEHOLDER = "{index}"
COUNT_PLACEHOLDER = "{count}"


class CoverageShardError(RuntimeError):
    """The data of the slices is not complete or not readable, or the total is under the
    floor."""


class UsageError(ValueError):
    """A template, a floor or a variable the command cannot work from."""


def expected_names(template: str, count: int) -> tuple[str, ...]:
    return ("",) * count


def check_data_files(directory: Path, template: str, count: int) -> tuple[Path, ...]:
    return ()


def combine(
    directory: Path,
    template: str,
    count: int,
    fail_under: float,
    *,
    runner: Runner = subprocess_runner,
) -> str:
    return ""


def main(argv: Sequence[str], environ: Mapping[str, str] | None = None) -> int:
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
