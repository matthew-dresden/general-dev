"""Stand-in executables for the tests of how a program is started, and a record of what
the code under test looks up and starts.

`StandInTool` is a real executable on a `PATH` of the test's own: it appends the
arguments it was given to a log and answers from a table, so what runs is a program the
operating system started, not a function a test replaced. `only_on_path` and
`empty_path` give a test the `PATH` it asks about, and `carried_by_working_directory`
a stand-in that only a relative `PATH` entry would find.

`started_commands` wraps `subprocess.Popen`, which every start goes through, the run
that waits and the start that does not. It records each command and still starts it, so
a test can assert on the first word of the argument list: the absolute path of the
stand-in, with the rest handed to it. A stand-in script cannot report that word itself.
For a script that starts with a `#!` line the kernel replaces it with the path of the
script, so a call that named `git` and a call that named `/usr/bin/git` look the same
from inside.

`started_timeouts` wraps `subprocess.run` for the deadline each command was given, and
`started_process_ids` `Popen` for the id of each child, which a test reads without the
child having to write it down. `never_answering_tool` is the stand-in of a command that
outlives its deadline, `tool_that_fails_on` the stand-in of one whose single subcommand
fails, and `tool_printing_bytes` the stand-in of one that prints bytes as they are.
`tool_reporting_how_it_was_started` is the stand-in of a program a case asks what it was
handed: which streams, which session, which path it was started by. `recorded_lookups`
does the same for `shutil.which`, so a test can say that a tool was looked up once, or
not at all. `child_timeout_seconds` bounds a wait for a program a test started,
`ended_at_exit` ends a child a test started however the test ends, and
`standard_input_is_a_pipe` makes an inherited standard input something other than the
null device, so that a start given the null device can be told from one that is not.
`MISSING_TOOL_ERRORS` are the two errors a runner raises for a program that is not
there, and `MISSING_PROGRAMS` the programs that make the real launcher raise each.

Like `tests/gitfixtures.py`, this is a sibling module under `tests/` that pytest's
prepend import mode makes importable by name.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import stat
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.executables import ExecutableNotFoundError

# What a stand-in answers a call it has no entry for, so a test that asked for a mount
# or a path it did not plan for fails loudly and does not read a made-up answer.
UNPLANNED_EXIT_CODE = 97

# The variable that bounds a wait for a program a test started, and its default.
_CHILD_TIMEOUT_ENV_VAR = "EXECUTABLES_TEST_TIMEOUT_SECONDS"
_CHILD_TIMEOUT_DEFAULT_SECONDS = 60.0

# The directory a relative `PATH` entry names, and the three spellings of an entry that
# means a directory of the working directory: the empty entry, `.` and a name.
RELATIVE_DIRECTORY = "relative-bin"
RELATIVE_ENTRIES = {"empty": "", "dot": ".", "named": RELATIVE_DIRECTORY}

# What a runner raises, given the program it was asked to start, when that program is
# not there: the kit's error for a name that is on no absolute entry of `PATH`, and the
# operating system's for a path that is gone. A case about how a caller words a missing
# tool is parametrized over both: `MISSING_TOOL_ERRORS.values()`, with the keys as ids.
MISSING_TOOL_ERRORS: dict[str, Callable[[str], Exception]] = {
    "not-on-path": lambda tool: ExecutableNotFoundError(
        f"{tool} was not found on PATH"
    ),
    "file-not-found": FileNotFoundError,
}

_SOURCE = '''#!__INTERPRETER__
"""Stand-in for an executable: record the arguments, answer from a table."""

import json
import sys

LOG = __LOG__
ANSWERS = json.loads(__ANSWERS__)
KEYED = __KEYED__

arguments = sys.argv[1:]
with open(LOG, "a", encoding="utf-8") as log:
    log.write(json.dumps(arguments) + "\\n")
key = (arguments[-1] if arguments else "") if KEYED else ""
if key not in ANSWERS:
    sys.stderr.write("stand-in: no answer planned for " + repr(key) + "\\n")
    sys.exit(__UNPLANNED__)
answer = ANSWERS[key]
sys.stdout.write(answer["stdout"])
sys.stderr.write(answer["stderr"])
sys.exit(answer["exit_code"])
'''


@dataclass(frozen=True)
class Answer:
    """What a stand-in prints and the status it exits with."""

    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0


class StandInTool:
    """An executable `name` in a directory of its own, and the calls it has answered.

    With one `Answer` every call gets it. With a mapping, a call is answered by the
    entry for its last argument, which is how a `df` gives each mount point its own
    source. `directory_name` names the directory when a test needs the same name under
    two roots, as a relative `PATH` entry does.
    """

    def __init__(
        self,
        root: Path,
        name: str,
        answers: Answer | Mapping[str, Answer],
        *,
        directory_name: str | None = None,
    ) -> None:
        self.directory = root / (directory_name or f"{name}-bin-{uuid.uuid4().hex}")
        self.directory.mkdir()
        self.path = self.directory / name
        self._log = self.directory.with_name(f"{self.directory.name}.calls")
        keyed = not isinstance(answers, Answer)
        table = answers if not isinstance(answers, Answer) else {"": answers}
        encoded = json.dumps(
            {
                key: {
                    "stdout": answer.stdout,
                    "stderr": answer.stderr,
                    "exit_code": answer.exit_code,
                }
                for key, answer in table.items()
            }
        )
        self.path.write_text(
            _SOURCE.replace("__INTERPRETER__", sys.executable)
            .replace("__LOG__", repr(str(self._log)))
            .replace("__ANSWERS__", repr(encoded))
            .replace("__KEYED__", repr(keyed))
            .replace("__UNPLANNED__", str(UNPLANNED_EXIT_CODE)),
            encoding="utf-8",
        )
        self.path.chmod(0o755)

    @property
    def calls(self) -> list[list[str]]:
        """The arguments of every call, after the program name, in order."""
        if not self._log.exists():
            return []
        return [
            json.loads(line)
            for line in self._log.read_text(encoding="utf-8").splitlines()
        ]


def never_answering_tool(root: Path, name: str, lifetime_seconds: float) -> Path:
    """A directory that holds an executable `name` which waits `lifetime_seconds` and
    then ends, for a case about a command that gives no answer in time; the directory.

    The wait ends by itself, so a caller that gave the command no deadline gets its
    answer when the stand-in ends, and the case fails on its assertion in place of never
    ending. The directory is the one to put on `PATH`.
    """
    directory = root / f"{name}-bin-{uuid.uuid4().hex}"
    directory.mkdir()
    program = directory / name
    program.write_text(
        f"#!{sys.executable}\nimport time\ntime.sleep({lifetime_seconds!r})\n",
        encoding="utf-8",
    )
    program.chmod(0o755)
    return directory


def tool_that_fails_on(
    root: Path, name: str, real_tool: str, word: str, stderr: str, exit_code: int
) -> Path:
    """A directory that holds an executable `name` which runs `real_tool` for every
    call, except one with the argument `word`, which prints `stderr` and exits
    `exit_code`; the directory.

    It is the stand-in of a program that works until the one subcommand a case is about
    fails, as a `git` that confirms an object exists and then cannot show it. The
    directory is the one to put on `PATH`, and `real_tool` is the absolute path of the
    program that answers the other calls.
    """
    directory = root / f"{name}-bin-{uuid.uuid4().hex}"
    directory.mkdir()
    program = directory / name
    program.write_text(
        f"#!{sys.executable}\n"
        "import subprocess\nimport sys\n"
        f"if {word!r} in sys.argv[1:]:\n"
        f"    sys.stderr.write({stderr!r})\n"
        f"    sys.exit({exit_code!r})\n"
        f"command = [{real_tool!r}, *sys.argv[1:]]\n"
        "sys.exit(subprocess.run(command, check=False).returncode)\n",
        encoding="utf-8",
    )
    program.chmod(0o755)
    return directory


def tool_printing_bytes(root: Path, name: str, payload: bytes) -> Path:
    """A directory that holds an executable `name` which prints `payload`, byte for
    byte, on its standard output whatever it is asked; the directory.

    It is the stand-in of a program whose answer is not text, as a `git` that names a
    path with a byte no encoding maps. The directory is the one to put on `PATH`.
    """
    directory = root / f"{name}-bin-{uuid.uuid4().hex}"
    directory.mkdir()
    program = directory / name
    program.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdout.buffer.write({payload!r})\n",
        encoding="utf-8",
    )
    program.chmod(0o755)
    return directory


# A program that reports how it was started, as JSON in the file its first argument
# names: its arguments, its process, session and group ids, what each of its three
# standard streams is, and whether its standard input is the null device. Then it writes
# one line to its standard output and one to its standard error and ends. With
# `after-stdin` as its second argument it reads a line from its standard input first,
# so a case can say what the program wrote after the caller had let go of something.
REPORTS_HOW_IT_WAS_STARTED = """\
import json
import os
import stat
import sys


def identity(descriptor):
    status = os.fstat(descriptor)
    return {
        "device": status.st_dev,
        "inode": status.st_ino,
        "mode": stat.S_IFMT(status.st_mode),
    }


null = os.stat(os.devnull)
standard_input = os.fstat(0)
report = {
    "arguments": sys.argv[1:],
    "pid": os.getpid(),
    "session": os.getsid(0),
    "group": os.getpgid(0),
    "streams": [identity(0), identity(1), identity(2)],
    "stdin_is_the_null_device": stat.S_ISCHR(standard_input.st_mode)
    and standard_input.st_rdev == null.st_rdev,
}
with open(sys.argv[1], "w", encoding="utf-8") as handle:
    json.dump(report, handle)
if sys.argv[2:3] == ["after-stdin"]:
    sys.stdin.readline()
sys.stdout.write("to-stdout\\n")
sys.stdout.flush()
sys.stderr.write("to-stderr\\n")
sys.stderr.flush()
"""

# What the program above writes to its standard output and its standard error.
REPORTED_STDOUT = "to-stdout\n"
REPORTED_STDERR = "to-stderr\n"


def tool_reporting_how_it_was_started(root: Path, name: str) -> Path:
    """A directory that holds an executable `name` which runs
    `REPORTS_HOW_IT_WAS_STARTED`; the directory.

    It is the stand-in of a program a module starts by a bare name, for a case about
    what the child was handed: the streams, the session, the path it was started by. The
    directory is the one to put on `PATH`.
    """
    directory = root / f"{name}-bin-{uuid.uuid4().hex}"
    directory.mkdir()
    program = directory / name
    program.write_text(
        f"#!{sys.executable}\n{REPORTS_HOW_IT_WAS_STARTED}", encoding="utf-8"
    )
    program.chmod(0o755)
    return directory


def stream_identity(descriptor: int) -> dict[str, int]:
    """What this process's `descriptor` is, in the form the reporting program writes:
    the device and inode it names and the kind of file it is."""
    status = os.fstat(descriptor)
    return {
        "device": status.st_dev,
        "inode": status.st_ino,
        "mode": stat.S_IFMT(status.st_mode),
    }


def read_report(path: Path) -> dict[str, Any]:
    """The report a reporting program wrote to `path`."""
    report: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return report


@contextlib.contextmanager
def standard_input_is_a_pipe() -> Iterator[None]:
    """Make the standard input of this process a pipe for the length of the block.

    Under pytest's default capture the standard input is the null device, so a start
    that is asked for the null device and one that leaves the stream to be inherited
    hand the child the same thing. Inside the block an inherited stream is a pipe, so
    a child that is reported to have the null device was given it. The descriptor is
    put back, and the pipe closed, however the block ends.
    """
    saved = os.dup(0)
    read_end, write_end = os.pipe()
    try:
        os.dup2(read_end, 0)
        yield
    finally:
        os.dup2(saved, 0)
        for descriptor in (saved, read_end, write_end):
            os.close(descriptor)


@contextlib.contextmanager
def ended_at_exit(process: subprocess.Popen[Any]) -> Iterator[subprocess.Popen[Any]]:
    """Hold a child a test started for the length of the block and end it however the
    block ends.

    A child that is still running at the end is killed, then waited for, and every pipe
    the test did not read to the end is closed, so a case that fails on an assertion or
    a timeout leaves nothing running and nothing open.
    """
    try:
        yield process
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=child_timeout_seconds())
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                stream.close()


# How a program is missing, for each error a runner raises: a bare name that no entry of
# `PATH` holds, and an absolute path that is gone. Each takes the directory to work in
# and the test's `monkeypatch`, leaves `PATH` as the case needs it, and returns the
# program, so that a case that starts the real launcher with it meets the error of that
# key of `MISSING_TOOL_ERRORS`.
def _missing_by_name(root: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    empty_path(monkeypatch, root)
    return f"missing-{uuid.uuid4().hex}"


def _missing_by_path(root: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    return str(root / f"gone-{uuid.uuid4().hex}")


MISSING_PROGRAMS: dict[str, Callable[[Path, pytest.MonkeyPatch], str]] = {
    "not-on-path": _missing_by_name,
    "file-not-found": _missing_by_path,
}


def only_on_path(monkeypatch: pytest.MonkeyPatch, *directories: Path) -> None:
    """Make `directories` the whole of `PATH`, in order."""
    monkeypatch.setenv("PATH", ":".join(str(directory) for directory in directories))


def empty_path(monkeypatch: pytest.MonkeyPatch, root: Path) -> Path:
    """Make `PATH` one directory that holds nothing; the directory."""
    directory = root / f"empty-bin-{uuid.uuid4().hex}"
    directory.mkdir()
    only_on_path(monkeypatch, directory)
    return directory


def carried_by_working_directory(
    root: Path, name: str, answers: Answer | Mapping[str, Answer], entry: str
) -> tuple[StandInTool, Path]:
    """A stand-in `name` that the relative `PATH` entry `entry` finds, and the working
    directory it finds it from.

    The entry is one of `RELATIVE_ENTRIES`. The empty entry and `.` find the stand-in
    from its own directory, and the named entry from the directory above it, the way a
    checkout that carries a program of its own would be found by a process working in
    it.
    """
    carried = StandInTool(root, name, answers, directory_name=RELATIVE_DIRECTORY)
    return carried, (root if entry == RELATIVE_DIRECTORY else carried.directory)


def child_timeout_seconds() -> float:
    """How long a test waits for a program it started, from the environment."""
    return read_positive_seconds(_CHILD_TIMEOUT_ENV_VAR, _CHILD_TIMEOUT_DEFAULT_SECONDS)


def recorded_lookups(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The name of every tool looked up with `shutil.which` from now on.

    The look-up still happens. A test reads the list to say how many look-ups a piece of
    code made, and when: none at import, none for a command that starts nothing.
    """
    names: list[str] = []
    real_which = shutil.which

    def recording_which(cmd: str, *args: Any, **kwargs: Any) -> str | None:
        names.append(cmd)
        return real_which(cmd, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", recording_which)
    return names


def _recording_run(
    monkeypatch: pytest.MonkeyPatch,
    record: Callable[[Sequence[str], Mapping[str, Any]], None],
) -> None:
    """Hand every call of `subprocess.run` from now on to `record`, then run it."""
    real_run = subprocess.run

    def recording_run(command: Sequence[str], *args: Any, **kwargs: Any) -> Any:
        record(command, kwargs)
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording_run)


def _recording_popen(
    monkeypatch: pytest.MonkeyPatch,
    *,
    before: Callable[[Sequence[str], Mapping[str, Any]], None] | None = None,
    after: Callable[[subprocess.Popen[Any]], None] | None = None,
) -> None:
    """Hand every child `subprocess.Popen` starts from now on to the recorders.

    `before` sees the command and the keywords as the child is about to start, so a
    start that fails is recorded too. `after` sees the child that started. Every start
    goes through `Popen`, those of `subprocess.run` as well as those that do not wait.
    """

    class RecordingPopen(subprocess.Popen[Any]):
        def __init__(self, command: Any, *args: Any, **kwargs: Any) -> None:
            if before is not None:
                before(command, kwargs)
            super().__init__(command, *args, **kwargs)
            if after is not None:
                after(self)

    monkeypatch.setattr(subprocess, "Popen", RecordingPopen)


def started_commands(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every command handed to `subprocess.Popen` from now on, first word included.

    A call of `subprocess.run` and a start that does not wait both go through `Popen`.
    The command still starts. The list is filled as the code under test calls, so a
    test reads it after the call, and a test that expects no process to start asserts
    it is empty.
    """
    started: list[list[str]] = []
    _recording_popen(
        monkeypatch, before=lambda command, options: started.append(list(command))
    )
    return started


def started_timeouts(monkeypatch: pytest.MonkeyPatch) -> list[float | None]:
    """The `timeout` of every command handed to `subprocess.run` from now on.

    `None` is a command given no deadline. The command still runs, so a test reads what
    deadline the code under test gave a real program.
    """
    timeouts: list[float | None] = []
    _recording_run(
        monkeypatch, lambda command, options: timeouts.append(options.get("timeout"))
    )
    return timeouts


def started_process_ids(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The id of every child `subprocess.Popen` starts from now on, in order.

    The id is read as the child starts, before it has run a line, so it exists however
    slow the machine is and whatever the child does. A test that must say a child is
    gone after a timeout reads it here and does not wait for the child to write it down.
    """
    ids: list[int] = []
    _recording_popen(monkeypatch, after=lambda child: ids.append(child.pid))
    return ids
