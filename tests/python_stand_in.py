"""A `python3` first on PATH that answers the profile commands and runs everything else for real.

`container.sh` and the Makefile reach `python3 -m devcontainer_config.cli` for several things: they
resolve the instance and the profile, generate the override configuration, and push, verify and
diff a profile. A suite about the wiring of the last three does not want the command itself, which
needs a Mac with a keychain and a container with files, so it puts this stand-in first on PATH:

- A call of one of the named subcommands is recorded, answers what the case said (status, stdout
  and stderr) and does nothing else. The record holds the subcommand and its arguments, and the
  first word of every call the `devcontainer` stand-in had recorded by then, so a case can say that
  a push came after `devcontainer up`.
- Every other call is run by the next `python3` on PATH after this one, with the arguments and the
  standard input it was given, so the rest of a run is the real run, and a stand-in resolver that
  sits behind this one still answers what it answers.

The stand-in is a Python script whose shebang is the interpreter that runs the tests and whose
state directory is written into it, so nothing depends on the environment a make target hands down.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

# The module the stand-in recognizes a call by, as every script in this repository starts it.
CLI_MODULE = "devcontainer_config.cli"

# What a run answers for a subcommand a case did not give an answer for.
_SILENT = {"returncode": 0, "stdout": "", "stderr": ""}

_SOURCE = '''#!__INTERPRETER__
"""Stand-in for python3: answer the named subcommands, run everything else for real."""

import json
import os
import sys

STATE = __STATE__
WATCHED = __WATCHED__
SUBCOMMANDS = __SUBCOMMANDS__

argv = sys.argv[1:]
if argv[:2] == ["-m", "__MODULE__"] and argv[2:3] and argv[2] in SUBCOMMANDS:
    seen = []
    if WATCHED and os.path.exists(WATCHED):
        with open(WATCHED, encoding="utf-8") as handle:
            seen = [json.loads(line)["argv"][0] for line in handle.read().splitlines()]
    with open(os.path.join(STATE, "calls.jsonl"), "a", encoding="utf-8") as log:
        log.write(
            json.dumps(
                {"argv": argv[2:], "seen": seen, "context": os.environ.get("DOCKER_CONTEXT")}
            )
            + "\\n"
        )
    with open(os.path.join(STATE, "answers.json"), encoding="utf-8") as handle:
        answers = json.load(handle)
    answer = answers.get(argv[2], __SILENT__)
    sys.stdout.write(answer["stdout"])
    sys.stderr.write(answer["stderr"])
    sys.exit(answer["returncode"])
own = os.path.dirname(os.path.abspath(__file__))
for directory in os.environ.get("PATH", "").split(os.pathsep):
    candidate = os.path.join(directory, "python3")
    if (
        os.path.isfile(candidate)
        and os.access(candidate, os.X_OK)
        and os.path.dirname(os.path.abspath(candidate)) != own
    ):
        os.execv(candidate, [candidate, *argv])
sys.exit("stand-in python3: there is no other python3 on PATH to run this call")
'''


@dataclass(frozen=True)
class StandInCall:
    """One call the stand-in answered: the subcommand and its arguments, and what came before.

    `seen` is the first word of each call the watched stand-in (`devcontainer`) had recorded when
    this one was made, in order. `context` is the `DOCKER_CONTEXT` the call ran under, which is
    what aims a `docker` it starts at the engine of an `ENGINE`, or None when none was exported.
    """

    argv: tuple[str, ...]
    seen: tuple[str, ...]
    context: str | None

    @property
    def subcommand(self) -> str:
        return self.argv[0]

    @property
    def line(self) -> str:
        return " ".join(self.argv)

    def value_of(self, flag: str) -> str:
        """The argument that follows `flag`, which the call must hold exactly once."""
        positions = [at for at, word in enumerate(self.argv) if word == flag]
        assert len(positions) == 1, f"{flag} is not given exactly once: {self.line}"
        return self.argv[positions[0] + 1]


class StandInPython:
    """A directory with a `python3` in it, for the subcommands it was told to answer."""

    def __init__(
        self, root: Path, subcommands: Sequence[str], *, watching: Path | None = None
    ) -> None:
        self.directory = root / "python-bin"
        self._state = root / "python-state"
        self.directory.mkdir()
        self._state.mkdir()
        (self._state / "answers.json").write_text("{}", encoding="utf-8")
        script = (
            _SOURCE.replace("__INTERPRETER__", sys.executable)
            .replace("__STATE__", repr(str(self._state)))
            .replace("__WATCHED__", repr(None if watching is None else str(watching)))
            .replace("__SUBCOMMANDS__", repr(list(subcommands)))
            .replace("__MODULE__", CLI_MODULE)
            .replace("__SILENT__", repr(_SILENT))
        )
        executable = self.directory / "python3"
        executable.write_text(script, encoding="utf-8")
        executable.chmod(0o755)

    def answer(
        self, subcommand: str, *, returncode: int = 0, stdout: str = "", stderr: str = ""
    ) -> None:
        """Answer every later call of `subcommand` with this status, stdout and stderr."""
        path = self._state / "answers.json"
        answers: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
        answers[subcommand] = {"returncode": returncode, "stdout": stdout, "stderr": stderr}
        path.write_text(json.dumps(answers), encoding="utf-8")

    def calls(self, subcommand: str | None = None) -> list[StandInCall]:
        """Every recorded call, or those of `subcommand`, in order."""
        path = self._state / "calls.jsonl"
        if not path.exists():
            return []
        recorded = [
            StandInCall(tuple(entry["argv"]), tuple(entry["seen"]), entry["context"])
            for entry in map(json.loads, path.read_text(encoding="utf-8").splitlines())
        ]
        return [call for call in recorded if subcommand in (None, call.subcommand)]
