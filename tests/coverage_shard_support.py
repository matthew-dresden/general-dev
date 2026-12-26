"""Real coverage data for the tests of the combine, produced by `coverage run`.

A sibling module of `tests/`, imported by name like `tests/gitfixtures.py`. A project
of two tiny modules is written in a scratch folder and run under coverage once for each
slice, each slice calling a different function, so the data files are what a slice of
a real suite writes (an SQLite database that `coverage combine` reads) and the combine
has something to add up: the data of either slice alone covers part of the module, and
the data of both together covers all of it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from devcontainer_config.hostprobe import read_positive_seconds

# How long `coverage run` gets, read from the environment as every timeout of this
# suite.
COVERAGE_TIMEOUT_ENV_VAR = "COVERAGE_SHARD_TEST_TIMEOUT_SECONDS"
_DEFAULT_COVERAGE_TIMEOUT_SECONDS = 120.0

# The variables of a pytest or coverage run around the test that would make a child
# measure itself into that run's data, or read that run's configuration.
_DROPPED_PREFIXES = ("PYTEST_", "COV_CORE_", "COVERAGE_")

# The one module the slices measure: `used` runs in the first slice, `also_used` in the
# second, and `unused` in neither.
MODULE_SOURCE = """\
def used():
    return 1


def also_used():
    return 2


def unused():
    return 3
"""

# The module with no function left out: both of its functions are run by one slice each.
COMPLETE_MODULE_SOURCE = """\
def used():
    return 1


def also_used():
    return 2
"""

_CALLERS = {1: "used", 2: "also_used"}


def hermetic_environment(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """This process's environment without the variables of a pytest or coverage run
    around it, plus `extra`."""
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(_DROPPED_PREFIXES)
    }
    environment.update(extra or {})
    return environment


def write_slice_data(
    project: Path, destination: Path, index: int, *, source: str = MODULE_SOURCE
) -> Path:
    """The data file of slice `index` of a project, written to `destination`.

    The slices of one project share its folder, so the data files name the same file
    and a combine adds them up. The project is `unit.py`, which holds `source` and is
    the one file measured, and the caller of each slice, which runs one function of it
    under `coverage run`.
    """
    project.mkdir(parents=True, exist_ok=True)
    (project / "unit.py").write_text(source, encoding="utf-8")
    caller = project / f"slice_{index}.py"
    caller.write_text(f"import unit\n\nunit.{_CALLERS[index]}()\n", encoding="utf-8")
    rcfile = project / "coveragerc"
    rcfile.write_text("[run]\nbranch = true\n", encoding="utf-8")
    destination.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "coverage",
            "run",
            f"--rcfile={rcfile}",
            f"--data-file={destination}",
            f"--include={project / 'unit.py'}",
            str(caller),
        ],
        cwd=project,
        env=hermetic_environment({"PYTHONPATH": str(project)}),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(
            COVERAGE_TIMEOUT_ENV_VAR, _DEFAULT_COVERAGE_TIMEOUT_SECONDS
        ),
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert destination.is_file(), f"coverage run wrote no data file to {destination}"
    return destination
