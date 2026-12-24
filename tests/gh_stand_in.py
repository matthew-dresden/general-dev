"""A `gh` first on PATH that answers `gh api` reads from a table and records every call.

`make github-apply` runs `python3 -m gd_kit.github_settings apply`, which asks `gh api`
for the repository and its rulesets before it writes anything. A case that runs the real
make target wants no real `gh` and no network, so it puts this stand-in first on PATH:

- A read, `gh api <path>`, is answered with the text the case gave for that path.
- Anything else, a write included, is refused with a non-zero status and a message, so a
  case that expects no write sees one as a failed run and as a recorded call.
- Every call is recorded with its arguments, in order, so a case can say what was asked.

The stand-in is a Python script whose shebang is the interpreter that runs the tests and
whose state directory is written into it, so nothing depends on the environment a make
target hands down. Like `tests/python_stand_in.py`, it is a sibling module under
`tests/` that pytest's prepend import mode makes importable by name.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from pathlib import Path

from devcontainer_config.hostprobe import read_positive_seconds

_CALL_TIMEOUT_ENV_VAR = "GH_STAND_IN_TEST_TIMEOUT_SECONDS"
_CALL_TIMEOUT_DEFAULT_SECONDS = 30.0

_SOURCE = '''#!__INTERPRETER__
"""Stand-in for gh: answer the reads it was given a table for, refuse the rest."""

import json
import sys

STATE = __STATE__

argv = sys.argv[1:]
with open(STATE + "/calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps(argv) + "\\n")
with open(STATE + "/answers.json", encoding="utf-8") as handle:
    answers = json.load(handle)
if len(argv) == 2 and argv[0] == "api" and argv[1] in answers:
    sys.stdout.write(answers[argv[1]])
    sys.exit(0)
sys.stderr.write("stand-in gh: nothing answers " + " ".join(argv) + "\\n")
sys.exit(1)
'''


def call_timeout_seconds() -> float:
    """The deadline a case gives a call of the stand-in, read from the environment as
    every suite reads its own."""
    return read_positive_seconds(_CALL_TIMEOUT_ENV_VAR, _CALL_TIMEOUT_DEFAULT_SECONDS)


class StandInGh:
    """A directory holding a `gh` that answers `answers`: each read path to its text."""

    def __init__(self, root: Path, answers: Mapping[str, str]) -> None:
        self.directory = root / "gh-bin"
        self._state = root / "gh-state"
        self.directory.mkdir()
        self._state.mkdir()
        (self._state / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
        script = _SOURCE.replace("__INTERPRETER__", sys.executable).replace(
            "__STATE__", repr(str(self._state))
        )
        executable = self.directory / "gh"
        executable.write_text(script, encoding="utf-8")
        executable.chmod(0o755)

    def calls(self) -> list[list[str]]:
        """The arguments of every call made, in order."""
        path = self._state / "calls.jsonl"
        if not path.exists():
            return []
        lines = path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]
