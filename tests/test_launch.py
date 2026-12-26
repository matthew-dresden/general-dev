"""`gd_kit.launch`: the one place a process is started.

Every case starts a real program: a stand-in executable on a `PATH` of the test's own,
or the interpreter running the suite, which a small script turns into a program that
reports what it was started with. `started_commands` records what is handed to
`subprocess.run` and still runs it, so a case can say that the first word of a command
was an absolute path, and that a refused command started nothing.
"""

from __future__ import annotations

import contextlib
import importlib.util
import inspect
import json
import os
import signal
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from command_wait_support import deadline_seconds, stand_in_lifetime_seconds
from executable_support import (
    RELATIVE_ENTRIES,
    Answer,
    StandInTool,
    carried_by_working_directory,
    child_timeout_seconds,
    empty_path,
    only_on_path,
    recorded_lookups,
    started_commands,
    started_process_ids,
    started_timeouts,
)
from gd_kit import launch as launch_module
from gd_kit.executables import ExecutableNotFoundError
from gd_kit.launch import (
    LaunchError,
    TimeoutExpired,
    launch,
    launch_bytes,
)

_LAUNCHERS: dict[str, Callable[..., Any]] = {
    "launch": launch,
    "launch_bytes": launch_bytes,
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


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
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


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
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


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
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


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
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


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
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


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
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


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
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
        launch([name])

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

    done = launch_bytes(program, input=payload)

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

    done = launch_bytes([*program, "stdout"])

    assert done.stdout == b"\xff\xfe"


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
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


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
def test_the_launcher_takes_no_shell_option(starter: Callable[..., Any]) -> None:
    assert "shell" not in inspect.signature(starter).parameters


@pytest.mark.parametrize("starter", _LAUNCHERS.values(), ids=list(_LAUNCHERS))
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
