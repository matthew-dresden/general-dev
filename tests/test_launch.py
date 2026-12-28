"""`gd_kit.launch`: the one place a process is started.

Every case starts a real program: a stand-in executable on a `PATH` of the test's own,
or the interpreter running the suite, which a small script turns into a program that
reports what it was started with. `started_commands` records what is handed to
`subprocess.Popen`, which every start goes through, and still starts it, so a case can
say that the first word of a command was an absolute path, and that a refused command
started nothing.

`launch` and `launch_bytes` wait for the child. `launch_background` does not, and
returns it running. What a command has to satisfy to be started at all is the same for
the three, so those cases run for all of them, the third through `_start_and_wait`,
which waits for the child the case started.
"""

from __future__ import annotations

import contextlib
import importlib.util
import inspect
import json
import os
import signal
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from command_wait_support import deadline_seconds, stand_in_lifetime_seconds
from executable_support import (
    MISSING_PROGRAMS,
    MISSING_TOOL_ERRORS,
    RELATIVE_ENTRIES,
    REPORTED_STDERR,
    REPORTED_STDOUT,
    REPORTS_HOW_IT_WAS_STARTED,
    Answer,
    StandInTool,
    carried_by_working_directory,
    child_timeout_seconds,
    empty_path,
    ended_at_exit,
    never_answering_tool,
    only_on_path,
    read_report,
    recorded_lookups,
    standard_input_is_a_pipe,
    started_commands,
    started_process_ids,
    started_timeouts,
    stream_identity,
)
from gd_kit import launch as launch_module
from gd_kit.executables import ExecutableNotFoundError
from gd_kit.launch import (
    DEVNULL,
    PIPE,
    PROGRAM_NOT_FOUND,
    STDOUT,
    CompletedProcess,
    LaunchError,
    Popen,
    TimeoutExpired,
    launch,
    launch_background,
    launch_bytes,
)


def _start_and_wait(
    argv: Any, *, timeout: float | None = None
) -> CompletedProcess[Any]:
    """`launch_background` for a case written for the starts that wait: start the child
    with both output pipes, wait for it and return what it printed, as bytes."""
    process = launch_background(argv, stdout=PIPE, stderr=PIPE)
    stdout, stderr = process.communicate(timeout=timeout)
    return CompletedProcess(argv, process.returncode, stdout, stderr)


_LAUNCHERS: dict[str, Callable[..., Any]] = {
    "launch": launch,
    "launch_bytes": launch_bytes,
}

# The three starts, for what a command has to satisfy before anything starts and how a
# program is found. The third is the start that does not wait, seen through the wait.
_STARTERS: dict[str, Callable[..., Any]] = {
    **_LAUNCHERS,
    "launch_background": _start_and_wait,
}

# A program that reports where it runs and what it was given, as JSON on its stdout.
_REPORTS_ITS_SURROUNDINGS = (
    "import json\nimport os\nimport sys\n"
    "json.dump({'cwd': os.getcwd(), 'seen': os.environ.get(sys.argv[1]),\n"
    "           'parent': os.environ.get(sys.argv[2])}, sys.stdout)\n"
)

# A program that answers with what it read on its stdin, byte for byte.
_ECHOES_STDIN = "import sys\nsys.stdout.buffer.write(sys.stdin.buffer.read())\n"

# A program that prints bytes which are not UTF-8 text on the stream its first argument
# names.
_PRINTS_BYTES_THAT_ARE_NOT_TEXT = (
    "import sys\n"
    "getattr(sys, sys.argv[1]).buffer.write(b'\\xff\\xfe')\n"
    "getattr(sys, sys.argv[1]).flush()\n"
)

# A program that waits as long as its first argument says.
_WAITS = "import sys\nimport time\ntime.sleep(float(sys.argv[1]))\n"

# A program that forks a grandchild, which holds the pipes the program was started with
# and waits as long as the second argument says, records the grandchild's process id in
# the file its first argument names, then waits as long itself.
_STARTS_A_GRANDCHILD_THEN_WAITS = (
    "import os\nimport sys\nimport time\nfrom pathlib import Path\n"
    "lifetime = float(sys.argv[2])\n"
    "grandchild = os.fork()\n"
    "if grandchild == 0:\n"
    "    time.sleep(lifetime)\n"
    "    os._exit(0)\n"
    "Path(sys.argv[1]).write_text(str(grandchild))\n"
    "time.sleep(lifetime)\n"
)


def _tool_name() -> str:
    """A name no real program has, so a look-up cannot find one by luck."""
    return f"tool-{uuid.uuid4().hex}"


def _program(root: Path, source: str) -> list[str]:
    """The interpreter running the suite and a script of `source`, as the start of a
    command."""
    script = root / f"program-{uuid.uuid4().hex}.py"
    script.write_text(source, encoding="utf-8")
    return [sys.executable, str(script)]


def _is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _end_the_grandchild(pid_file: Path) -> None:
    """End the process whose id is in `pid_file`, if its parent got as far as recording
    one, so that a test never leaves it running."""
    if not pid_file.exists():
        return
    recorded = pid_file.read_text(encoding="utf-8").strip()
    if recorded:
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(recorded), signal.SIGKILL)


def _run(starter: Callable[..., Any], argv: list[str]) -> Any:
    """`argv` through `starter`, with the deadline of a test's child."""
    return starter(argv, timeout=child_timeout_seconds())


def _in_the_form_of(starter: Callable[..., Any], text: str) -> str | bytes:
    """`text` as `starter` returns it: text for `launch`, bytes for `launch_bytes`."""
    return text if starter is launch else text.encode("utf-8")


# ---------------------------------------------------------------------------
# What is refused before anything starts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("starter", _STARTERS.values(), ids=list(_STARTERS))
@pytest.mark.parametrize(
    ("position", "word"),
    [
        pytest.param(0, 7, id="program-an-int"),
        pytest.param(1, 3.5, id="argument-a-float"),
        pytest.param(2, None, id="last-argument-none"),
        pytest.param(1, b"bytes", id="argument-bytes"),
        pytest.param(1, Path("a-path"), id="argument-a-path"),
    ],
)
def test_a_word_that_is_not_a_str_is_refused_naming_its_position_and_nothing_starts(
    starter: Callable[..., Any],
    position: int,
    word: object,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = _tool_name()
    stand_in = StandInTool(tmp_path, name, Answer())
    only_on_path(monkeypatch, stand_in.directory)
    started = started_commands(monkeypatch)
    argv: list[Any] = [name, "one", "two"]
    argv[position] = word

    with pytest.raises(LaunchError) as raised:
        starter(argv)

    message = str(raised.value)
    assert f"argv[{position}]" in message
    assert type(word).__name__ in message
    assert started == []
    assert stand_in.calls == []


@pytest.mark.parametrize("starter", _STARTERS.values(), ids=list(_STARTERS))
@pytest.mark.parametrize(
    "argv",
    [
        pytest.param([], id="no-words"),
        pytest.param([""], id="empty-program"),
        pytest.param("git", id="one-str-instead-of-a-list"),
    ],
)
def test_a_command_that_names_no_program_is_refused_and_nothing_starts(
    starter: Callable[..., Any], argv: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = started_commands(monkeypatch)

    with pytest.raises(LaunchError, match="argv"):
        starter(argv)

    assert started == []


@pytest.mark.parametrize("starter", _STARTERS.values(), ids=list(_STARTERS))
@pytest.mark.parametrize(
    ("program", "from_subdirectory"),
    [
        pytest.param("bin/tool", False, id="down-a-directory"),
        pytest.param("./tool", True, id="dot-slash"),
        pytest.param("../bin/tool", True, id="up-and-down"),
    ],
)
def test_a_relative_path_with_a_separator_is_refused_even_when_a_program_is_there(
    starter: Callable[..., Any],
    program: str,
    from_subdirectory: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    carried = StandInTool(tmp_path, "tool", Answer(), directory_name="bin")
    monkeypatch.chdir(carried.directory if from_subdirectory else tmp_path)
    started = started_commands(monkeypatch)

    with pytest.raises(LaunchError) as raised:
        starter([program, "one"])

    assert program in str(raised.value)
    assert "relative" in str(raised.value)
    assert started == []
    assert carried.calls == []


# ---------------------------------------------------------------------------
# How the program is found
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("starter", _STARTERS.values(), ids=list(_STARTERS))
def test_a_bare_name_is_looked_up_once_and_started_by_the_absolute_path_found(
    starter: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    stand_in = StandInTool(tmp_path, name, Answer())
    only_on_path(monkeypatch, stand_in.directory)
    lookups = recorded_lookups(monkeypatch)
    started = started_commands(monkeypatch)

    _run(starter, [name, "--flag", "value"])

    assert started == [[str(stand_in.path), "--flag", "value"]]
    assert lookups == [name]
    assert stand_in.calls == [["--flag", "value"]]


@pytest.mark.parametrize("starter", _STARTERS.values(), ids=list(_STARTERS))
def test_an_absolute_path_is_used_as_given_and_looked_up_nowhere(
    starter: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stand_in = StandInTool(tmp_path, _tool_name(), Answer())
    empty_path(monkeypatch, tmp_path)
    lookups = recorded_lookups(monkeypatch)
    started = started_commands(monkeypatch)

    done = _run(starter, [str(stand_in.path), "one"])

    assert done.returncode == 0
    assert started == [[str(stand_in.path), "one"]]
    assert lookups == []
    assert stand_in.calls == [["one"]]


@pytest.mark.parametrize("starter", _STARTERS.values(), ids=list(_STARTERS))
@pytest.mark.parametrize("kind", MISSING_PROGRAMS)
def test_a_missing_program_raises_the_error_of_its_kind_which_program_not_found_names(
    starter: Callable[..., Any],
    kind: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A name on no entry of `PATH` is `ExecutableNotFoundError`, and an absolute path
    that is gone is the operating system's `FileNotFoundError`: the two errors a caller
    that words a missing program catches, `PROGRAM_NOT_FOUND`."""
    program = MISSING_PROGRAMS[kind](tmp_path, monkeypatch)

    with pytest.raises(PROGRAM_NOT_FOUND) as raised:
        starter([program])

    assert isinstance(raised.value, type(MISSING_TOOL_ERRORS[kind](program)))


@pytest.mark.parametrize("starter", _STARTERS.values(), ids=list(_STARTERS))
def test_a_tool_that_is_not_on_path_raises_the_error_that_names_it_and_starts_nothing(
    starter: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    empty_path(monkeypatch, tmp_path)
    started = started_commands(monkeypatch)

    with pytest.raises(ExecutableNotFoundError) as raised:
        starter([name, "one"])

    assert name in str(raised.value)
    assert started == []


@pytest.mark.parametrize("starter", _STARTERS.values(), ids=list(_STARTERS))
@pytest.mark.parametrize("entry", RELATIVE_ENTRIES.values(), ids=list(RELATIVE_ENTRIES))
def test_a_relative_entry_of_path_is_not_searched(
    starter: Callable[..., Any],
    entry: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = _tool_name()
    carried, working = carried_by_working_directory(tmp_path, name, Answer(), entry)
    monkeypatch.chdir(working)
    monkeypatch.setenv("PATH", f"{entry}:{entry}")
    started = started_commands(monkeypatch)

    with pytest.raises(ExecutableNotFoundError, match=name):
        starter([name])

    assert carried.calls == []
    assert started == []


def test_path_is_read_at_every_call_and_nothing_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    folder = empty_path(monkeypatch, tmp_path)
    with pytest.raises(ExecutableNotFoundError, match=name):
        launch([name], timeout=child_timeout_seconds())

    installed = StandInTool(tmp_path, name, Answer(stdout="first\n"))
    only_on_path(monkeypatch, installed.directory)
    assert _run(launch, [name]).stdout == "first\n"

    elsewhere = StandInTool(tmp_path, name, Answer(stdout="second\n"))
    only_on_path(monkeypatch, elsewhere.directory, folder)
    assert _run(launch, [name]).stdout == "second\n"
    assert installed.calls == [[]]
    assert elsewhere.calls == [[]]


def test_importing_the_launcher_looks_nothing_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups = recorded_lookups(monkeypatch)
    spec = importlib.util.spec_from_file_location(
        "launch_imported_again", inspect.getfile(launch_module)
    )
    assert spec is not None and spec.loader is not None

    spec.loader.exec_module(importlib.util.module_from_spec(spec))

    assert lookups == []


# ---------------------------------------------------------------------------
# What reaches the child, and what comes back
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
def test_the_working_directory_and_the_environment_reach_the_child(
    starter: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    seen, parent = f"SEEN_{uuid.uuid4().hex}", f"PARENT_{uuid.uuid4().hex}"
    monkeypatch.setenv(parent, "from the parent")
    program = _program(tmp_path, _REPORTS_ITS_SURROUNDINGS)

    done = starter(
        [*program, seen, parent],
        cwd=work,
        env={"PATH": os.environ["PATH"], seen: "given"},
        timeout=child_timeout_seconds(),
    )

    reported = json.loads(done.stdout)
    assert Path(reported["cwd"]).resolve() == work.resolve()
    assert reported["seen"] == "given"
    assert reported["parent"] is None, "env is the whole environment of the child"


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
def test_a_child_with_no_environment_given_inherits_this_one(
    starter: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = f"SEEN_{uuid.uuid4().hex}"
    monkeypatch.setenv(seen, "inherited")
    program = _program(tmp_path, _REPORTS_ITS_SURROUNDINGS)

    done = _run(starter, [*program, seen, seen])

    assert json.loads(done.stdout)["seen"] == "inherited"
    assert Path(json.loads(done.stdout)["cwd"]).resolve() == Path.cwd().resolve()


def test_a_start_that_does_not_wait_hands_the_child_the_environment_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`launch_background` takes `env` as `launch` does: the whole environment of the
    child, with a bare name looked up on this process's `PATH` whatever `env`
    holds."""
    seen, parent = f"SEEN_{uuid.uuid4().hex}", f"PARENT_{uuid.uuid4().hex}"
    monkeypatch.setenv(parent, "from the parent")
    program = _program(tmp_path, _REPORTS_ITS_SURROUNDINGS)

    with ended_at_exit(
        launch_background(
            [*program, seen, parent],
            env={"PATH": os.environ["PATH"], seen: "given"},
            stdout=PIPE,
            stderr=PIPE,
        )
    ) as child:
        stdout, _ = child.communicate(timeout=child_timeout_seconds())

    reported = json.loads(stdout.decode("utf-8"))
    assert reported["seen"] == "given"
    assert reported["parent"] is None, "env is the whole environment of the child"


def test_input_is_the_text_on_the_childs_stdin(tmp_path: Path) -> None:
    program = _program(tmp_path, _ECHOES_STDIN)
    payload = f"line one\nvalue {uuid.uuid4().hex} \u00e9\n"

    done = launch(program, input=payload, timeout=child_timeout_seconds())

    assert done.stdout == payload


def test_launch_bytes_feeds_bytes_to_the_child_and_returns_its_output_as_bytes(
    tmp_path: Path,
) -> None:
    program = _program(tmp_path, _ECHOES_STDIN)
    payload = b"\x00\xff" + uuid.uuid4().bytes

    done = launch_bytes(program, input=payload, timeout=child_timeout_seconds())

    assert done.stdout == payload
    assert done.stderr == b""


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
def test_a_timeout_ends_the_child_and_is_the_timeout_of_the_standard_library(
    starter: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = _program(tmp_path, _WAITS)
    argv = [*program, str(stand_in_lifetime_seconds())]
    children = started_process_ids(monkeypatch)
    began = time.monotonic()

    with pytest.raises(TimeoutExpired) as raised:
        starter(argv, timeout=deadline_seconds())

    elapsed = time.monotonic() - began
    assert raised.value.timeout == deadline_seconds()
    assert elapsed < stand_in_lifetime_seconds()
    assert len(children) == 1, "one child started"
    assert not _is_alive(children[0]), "and the timeout ended it"


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
def test_a_timeout_returns_at_the_deadline_though_a_grandchild_holds_the_pipes(
    starter: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A grandchild that inherited the pipes keeps them open after its parent is ended.
    A call that read the pipes to their end would wait for it, as long as it lives. The
    call returns at its deadline instead, well before the grandchild ends: before the
    midpoint between the deadline and the grandchild's lifetime, both from the test
    settings. The grandchild is ended by the test, by the id its parent recorded."""
    pid_file = tmp_path / "grandchild"
    program = _program(tmp_path, _STARTS_A_GRANDCHILD_THEN_WAITS)
    deadline, lifetime = deadline_seconds(), stand_in_lifetime_seconds()
    argv = [program[0], "-S", *program[1:], str(pid_file), str(lifetime)]
    children = started_process_ids(monkeypatch)
    began = time.monotonic()

    try:
        with pytest.raises(TimeoutExpired):
            starter(argv, timeout=deadline)
        elapsed = time.monotonic() - began

        assert pid_file.exists(), (
            "the child was ended before it started its grandchild: give it longer "
            "with COMMAND_WAIT_TEST_DEADLINE_SECONDS"
        )
        assert elapsed < deadline + (lifetime - deadline) / 2, (
            "the call waited for the grandchild instead of returning at the deadline"
        )
        assert len(children) == 1, "one child started"
        assert not _is_alive(children[0]), "and the timeout ended it"
    finally:
        _end_the_grandchild(pid_file)


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
def test_a_command_given_no_timeout_is_given_no_deadline_of_its_own(
    starter: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The launcher adds no deadline of its own, so a caller that wants none gets the
    wait of the child. What `subprocess.run` is handed is what is read, so a default
    anywhere between the call and `subprocess.run` shows."""
    name = _tool_name()
    stand_in = StandInTool(tmp_path, name, Answer())
    only_on_path(monkeypatch, stand_in.directory)
    timeouts = started_timeouts(monkeypatch)

    done = starter([name])

    assert done.returncode == 0
    assert timeouts == [None]


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
def test_a_timeout_a_caller_gives_is_handed_on_unchanged(
    starter: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    stand_in = StandInTool(tmp_path, name, Answer())
    only_on_path(monkeypatch, stand_in.directory)
    timeouts = started_timeouts(monkeypatch)
    given = child_timeout_seconds()

    starter([name], timeout=given)

    assert timeouts == [given]


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_output_that_is_not_utf8_text_is_an_error_and_not_replaced(
    stream: str, tmp_path: Path
) -> None:
    program = _program(tmp_path, _PRINTS_BYTES_THAT_ARE_NOT_TEXT)

    with pytest.raises(UnicodeDecodeError):
        launch([*program, stream], timeout=child_timeout_seconds())


def test_launch_bytes_returns_output_that_is_not_text_as_it_is(tmp_path: Path) -> None:
    program = _program(tmp_path, _PRINTS_BYTES_THAT_ARE_NOT_TEXT)

    done = launch_bytes([*program, "stdout"], timeout=child_timeout_seconds())

    assert done.stdout == b"\xff\xfe"


@pytest.mark.parametrize("starter", _STARTERS.values(), ids=list(_STARTERS))
def test_a_non_zero_exit_is_returned_with_both_streams_and_not_raised(
    starter: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    stand_in = StandInTool(
        tmp_path, name, Answer(stdout="out\n", stderr="err\n", exit_code=3)
    )
    only_on_path(monkeypatch, stand_in.directory)

    done = _run(starter, [name])

    assert done.returncode == 3
    assert done.stdout == _in_the_form_of(starter, "out\n")
    assert done.stderr == _in_the_form_of(starter, "err\n")


# ---------------------------------------------------------------------------
# No shell
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "starter", [launch, launch_bytes, launch_background], ids=lambda f: f.__name__
)
def test_the_launcher_takes_no_shell_option(starter: Callable[..., Any]) -> None:
    assert "shell" not in inspect.signature(starter).parameters


@pytest.mark.parametrize("starter", _STARTERS.values(), ids=list(_STARTERS))
def test_shell_syntax_in_an_argument_reaches_the_program_as_plain_text(
    starter: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    stand_in = StandInTool(tmp_path, name, Answer())
    only_on_path(monkeypatch, stand_in.directory)
    marker = tmp_path / "marker"
    argument = f"one; touch {marker} && $(touch {marker}) | `touch {marker}`"

    _run(starter, [name, argument])

    assert stand_in.calls == [[argument]]
    assert not marker.exists()


# ---------------------------------------------------------------------------
# The start that does not wait
# ---------------------------------------------------------------------------


def _reporting_command(root: Path, *after: str) -> tuple[list[str], Path]:
    """The command of a program that reports how it was started, and the file it writes
    the report to; `after` is what follows the file in its arguments."""
    report = root / f"report-{uuid.uuid4().hex}.json"
    return [*_program(root, REPORTS_HOW_IT_WAS_STARTED), str(report), *after], report


def test_the_start_that_does_not_wait_takes_the_env_streams_and_session_only() -> None:
    parameters = inspect.signature(launch_background).parameters

    assert list(parameters) == [
        "argv",
        "env",
        "stdin",
        "stdout",
        "stderr",
        "start_new_session",
    ]
    assert all(
        parameter.kind is inspect.Parameter.KEYWORD_ONLY
        for name, parameter in parameters.items()
        if name != "argv"
    )


def test_the_launcher_hands_on_the_popen_type_and_the_three_pipe_constants() -> None:
    assert launch_module.Popen is subprocess.Popen
    assert (PIPE, DEVNULL, STDOUT) == (
        subprocess.PIPE,
        subprocess.DEVNULL,
        subprocess.STDOUT,
    )


def test_the_start_that_does_not_wait_returns_the_child_running_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _tool_name()
    lifetime = stand_in_lifetime_seconds()
    only_on_path(monkeypatch, never_answering_tool(tmp_path, name, lifetime))
    began = time.monotonic()

    process = launch_background([name])

    with ended_at_exit(process):
        elapsed = time.monotonic() - began
        assert isinstance(process, Popen)
        assert process.poll() is None, "the child is still running as the call returns"
        assert elapsed < lifetime
    assert process.poll() is not None


def test_a_pipe_for_each_output_and_the_null_device_for_input_reach_the_child(
    tmp_path: Path,
) -> None:
    command, report_file = _reporting_command(tmp_path)

    with standard_input_is_a_pipe():
        process = launch_background(command, stdin=DEVNULL, stdout=PIPE, stderr=PIPE)
    with ended_at_exit(process):
        stdout, stderr = process.communicate(timeout=child_timeout_seconds())

    report = read_report(report_file)
    assert process.returncode == 0
    assert (stdout, stderr) == (REPORTED_STDOUT.encode(), REPORTED_STDERR.encode())
    assert report["stdin_is_the_null_device"]
    assert report["streams"][1]["mode"] == stat.S_IFIFO
    assert report["streams"][2]["mode"] == stat.S_IFIFO


def test_stderr_sent_to_stdout_arrives_on_the_stdout_pipe_in_the_order_written(
    tmp_path: Path,
) -> None:
    command, _ = _reporting_command(tmp_path)

    process = launch_background(command, stdout=PIPE, stderr=STDOUT)
    with ended_at_exit(process):
        stdout, stderr = process.communicate(timeout=child_timeout_seconds())

    assert stdout == (REPORTED_STDOUT + REPORTED_STDERR).encode()
    assert stderr is None


def test_a_file_the_caller_closes_after_the_start_is_still_the_childs_output(
    tmp_path: Path,
) -> None:
    """The child writes only after the caller has let go of its own handle, so what is
    in the file was written through the child's copy of the descriptor."""
    command, report_file = _reporting_command(tmp_path, "after-stdin")
    log = tmp_path / "log"

    with log.open("ab") as handle:
        process = launch_background(command, stdin=PIPE, stdout=handle, stderr=STDOUT)
    with ended_at_exit(process):
        assert process.stdin is not None, "the caller holds a pipe to the child's input"
        process.communicate(input=b"go\n", timeout=child_timeout_seconds())

    report = read_report(report_file)
    assert process.returncode == 0
    assert report["streams"][0]["mode"] == stat.S_IFIFO
    assert log.read_bytes() == (REPORTED_STDOUT + REPORTED_STDERR).encode()
    assert report["streams"][1]["inode"] == log.stat().st_ino
    assert report["streams"][2]["inode"] == log.stat().st_ino


def test_a_stream_given_nothing_is_the_one_this_process_has(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    command, report_file = _reporting_command(tmp_path)

    with standard_input_is_a_pipe():
        inherited = [stream_identity(descriptor) for descriptor in (0, 1, 2)]
        process = launch_background(command)
    with ended_at_exit(process):
        process.wait(timeout=child_timeout_seconds())

    report = read_report(report_file)
    captured = capfd.readouterr()
    assert process.returncode == 0
    assert inherited[0]["mode"] == stat.S_IFIFO
    assert report["streams"] == inherited
    assert REPORTED_STDOUT in captured.out
    assert REPORTED_STDERR in captured.err


def test_start_new_session_gives_the_child_a_session_of_its_own(tmp_path: Path) -> None:
    command, report_file = _reporting_command(tmp_path)

    process = launch_background(
        command, stdout=DEVNULL, stderr=DEVNULL, start_new_session=True
    )
    with ended_at_exit(process):
        process.wait(timeout=child_timeout_seconds())

    report = read_report(report_file)
    assert report["session"] == report["pid"] == process.pid
    assert report["group"] == process.pid
    assert report["session"] != os.getsid(0)


def test_without_start_new_session_the_child_stays_in_the_session_of_this_process(
    tmp_path: Path,
) -> None:
    command, report_file = _reporting_command(tmp_path)

    process = launch_background(command, stdout=DEVNULL, stderr=DEVNULL)
    with ended_at_exit(process):
        process.wait(timeout=child_timeout_seconds())

    report = read_report(report_file)
    assert report["session"] == os.getsid(0)
    assert report["session"] != report["pid"]
