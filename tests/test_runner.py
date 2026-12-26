"""`gd_kit.runner`: the runner every release and settings function takes.

`subprocess_runner` is the production one, over the launcher: it starts the program it
found on `PATH` by the absolute path, feeds `stdin` as UTF-8 text and returns a non-zero
exit instead of raising it. `run` words a program that is not there as `CommandError`,
whichever of the two errors a runner raises for it. Each case starts a real program, a
stand-in executable on a `PATH` of the test's own, and `started_commands` records what
was handed to `subprocess.run` so a case can say the first word was an absolute path.
"""

from __future__ import annotations

import subprocess
import sys
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from executable_support import (
    MISSING_TOOL_ERRORS,
    Answer,
    StandInTool,
    empty_path,
    only_on_path,
    started_commands,
)
from gd_kit.executables import ExecutableNotFoundError
from gd_kit.runner import CommandError, run, run_checked, subprocess_runner

# A program that answers with what it read on its stdin.
_ECHOES_STDIN = "import sys\nsys.stdout.write(sys.stdin.read())\n"


def _tool_name() -> str:
    """A name no real program has, so a look-up cannot find one by luck."""
    return f"tool-{uuid.uuid4().hex}"


def test_subprocess_runner_starts_the_tool_found_on_path_by_its_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    stand_in = StandInTool(tmp_path, name, Answer(stdout="out\n", stderr="err\n"))
    only_on_path(monkeypatch, stand_in.directory)
    started = started_commands(monkeypatch)

    done = subprocess_runner([name, "one", "two"])

    assert started == [[str(stand_in.path), "one", "two"]]
    assert stand_in.calls == [["one", "two"]]
    assert (done.returncode, done.stdout, done.stderr) == (0, "out\n", "err\n")


def test_subprocess_runner_feeds_stdin_and_reads_the_answer_as_utf8(
    tmp_path: Path,
) -> None:
    script = tmp_path / "echoes_stdin.py"
    script.write_text(_ECHOES_STDIN, encoding="utf-8")
    payload = f"first line\nvalue {uuid.uuid4().hex} \u00e9\n"

    done = subprocess_runner([sys.executable, str(script)], payload)

    assert done.stdout == payload


def test_subprocess_runner_returns_a_non_zero_exit_and_does_not_raise_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    stand_in = StandInTool(tmp_path, name, Answer(stderr="refused\n", exit_code=4))
    only_on_path(monkeypatch, stand_in.directory)

    done = subprocess_runner([name])

    assert (done.returncode, done.stderr) == (4, "refused\n")


def test_subprocess_runner_with_a_tool_that_is_not_on_path_names_it_and_starts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    empty_path(monkeypatch, tmp_path)
    started = started_commands(monkeypatch)

    with pytest.raises(ExecutableNotFoundError, match=name):
        subprocess_runner([name])

    assert started == []


@pytest.mark.parametrize(
    "missing", MISSING_TOOL_ERRORS.values(), ids=list(MISSING_TOOL_ERRORS)
)
def test_run_words_a_program_that_is_not_there_as_the_command_error(
    missing: Callable[[str], Exception],
) -> None:
    raised = missing("gh")

    def gone(
        argv: Sequence[str], stdin: str | None
    ) -> subprocess.CompletedProcess[str]:
        raise raised

    with pytest.raises(CommandError) as excinfo:
        run(gone, ["gh", "release", "view"])

    assert str(excinfo.value) == "ERROR: gh is not installed or not on PATH"
    assert excinfo.value.__cause__ is raised


def test_run_with_the_production_runner_words_a_tool_that_is_not_on_path_the_same_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    empty_path(monkeypatch, tmp_path)

    with pytest.raises(CommandError) as excinfo:
        run(subprocess_runner, [name, "one"])

    assert str(excinfo.value) == f"ERROR: {name} is not installed or not on PATH"


def test_run_checked_returns_the_stdout_of_the_stand_in_that_exited_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    stand_in = StandInTool(tmp_path, name, Answer(stdout="the answer\n"))
    only_on_path(monkeypatch, stand_in.directory)

    assert run_checked(subprocess_runner, [name]) == "the answer\n"


def test_run_checked_names_the_command_its_status_and_its_stderr_when_it_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    stand_in = StandInTool(tmp_path, name, Answer(stderr=" no luck \n", exit_code=2))
    only_on_path(monkeypatch, stand_in.directory)

    with pytest.raises(CommandError) as excinfo:
        run_checked(subprocess_runner, [name, "now"])

    assert str(excinfo.value) == f"ERROR: {name} now exited 2: no luck"
