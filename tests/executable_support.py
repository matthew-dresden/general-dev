"""Stand-in executables, and a record of the commands the code under test starts.

A test about how a program is started needs two things the suite did not have in one
place. The first is a real executable on a `PATH` of the test's own, so what runs is a
program the operating system started, not a function a test replaced. `StandInTool` is
that program: it appends the arguments it was given to a log and answers from a table.

The second is the argument list the caller handed over. A stand-in script cannot see it:
for a script that starts with a `#!` line the kernel replaces the first word with the
path of the script, so a call that named `git` and a call that named
`/usr/bin/git` look the same from inside. `started_commands` therefore wraps
`subprocess.run`, records each command and still runs it, so a test can assert that the
first word is the absolute path of the stand-in and that the stand-in ran with the rest.

`recorded_lookups` does the same for `shutil.which`, so a test can say that a tool was
looked up once, or not at all. `only_on_path` and `empty_path` give a test the `PATH` it
asks about.

Like `tests/gitfixtures.py`, this is a sibling module under `tests/` that pytest's
prepend import mode makes importable by name.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

# What a stand-in answers a call it has no entry for, so a test that asked for a mount
# or a path it did not plan for fails loudly and does not read a made-up answer.
UNPLANNED_EXIT_CODE = 97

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


def only_on_path(monkeypatch: pytest.MonkeyPatch, *directories: Path) -> None:
    """Make `directories` the whole of `PATH`, in order."""
    monkeypatch.setenv("PATH", ":".join(str(directory) for directory in directories))


def empty_path(monkeypatch: pytest.MonkeyPatch, root: Path) -> Path:
    """Make `PATH` one directory that holds nothing; the directory."""
    directory = root / f"empty-bin-{uuid.uuid4().hex}"
    directory.mkdir()
    only_on_path(monkeypatch, directory)
    return directory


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


def started_commands(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every command handed to `subprocess.run` from now on, first word included.

    The command still runs. The list is filled as the code under test calls, so a test
    reads it after the call, and a test that expects no process to start asserts it is
    empty.
    """
    started: list[list[str]] = []
    real_run = subprocess.run

    def recording_run(command: Sequence[str], *args: Any, **kwargs: Any) -> Any:
        started.append(list(command))
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording_run)
    return started
