"""Recording stand-ins for the commands a container target runs, shared by the suites that run them.

`container.sh` reaches three commands that talk to an engine or to VS Code: `docker`, `devcontainer`
and `code`. A suite that runs a make target or `container.sh` puts a stand-in for each first on
PATH, so no run can reach a real engine, and the stand-in does three things for the case:

- It records every call as one argv, in order, so a case asserts what was asked and in what order.
- It answers from rules the case wrote. A rule names tokens that must appear in the argv in that
  order, and says what to print and which status to exit with. The rule written last that matches
  wins, so a case overrides what the kit already answers. A call no rule matches exits 0 and prints
  nothing.
- It captures what a call that reads its standard input (`exec -i`, `run -i`) was given, one capture
  per call, so a case asserts that a payload travelled on stdin and not in argv.

The stand-ins are Python scripts whose shebang is the interpreter that runs the tests, with the
state directory written into the script, so nothing depends on the environment a make target hands
down to the script that finally calls them.

`run` is the one way these suites start a process: standard input closed, so a prompt can never
wait on the terminal, and a timeout read from the environment through `read_positive_seconds`, as
the rest of the harness does.

A case builds one `StubKit` under `tmp_path`, answers what it needs, runs, and reads the calls:

    kit = StubKit(tmp_path)
    kit.docker.answer("ps", "-aq", stdout="abc123\\n")
    done = run(["make", "stop", "PROFILE=demo"], kit.environment(), cwd=root)
    assert kit.docker.lines() == [...]
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from devcontainer_config.hostprobe import read_positive_seconds

_TIMEOUT_ENV_VAR = "DOCKER_STUB_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

# The commands `container.sh` reaches.
STUBBED_COMMANDS = ("docker", "devcontainer", "code")

# What `docker context show` prints in a kit: a context no configuration names, so a run that
# classifies its engine by the active context classifies it as local.
STUB_CONTEXT = "stub-context"

# The two placeholders in the stand-in's source, replaced when a stand-in is written.
_INTERPRETER_MARKER = "__INTERPRETER__"
_STATE_MARKER = "__STATE_DIRECTORY__"

_STUB_SOURCE = '''#!__INTERPRETER__
"""Stand-in: records the call and answers from the rules the test wrote."""

import json
import sys
from pathlib import Path

STATE = Path(__STATE_DIRECTORY__)
argv = sys.argv[1:]
calls = STATE / "calls.jsonl"
number = len(calls.read_text(encoding="utf-8").splitlines()) + 1 if calls.exists() else 1
capture = None
if "-i" in argv or "--interactive" in argv:
    capture = f"stdin-{number}"
    (STATE / capture).write_bytes(sys.stdin.buffer.read())
with calls.open("a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv, "stdin": capture}) + "\\n")
for rule in reversed(json.loads((STATE / "answers.json").read_text(encoding="utf-8"))):
    position = 0
    for token in rule["tokens"]:
        if token not in argv[position:]:
            break
        position = argv.index(token, position) + 1
    else:
        sys.stdout.write(rule["stdout"])
        sys.stderr.write(rule["stderr"])
        sys.exit(rule["returncode"])
sys.exit(0)
'''


@dataclass(frozen=True)
class Call:
    """One call the stand-in recorded: its argv, and what it read from standard input if it did."""

    argv: tuple[str, ...]
    stdin: str | None

    @property
    def line(self) -> str:
        """The argv joined by spaces, for a case that asserts on a fragment of it."""
        return " ".join(self.argv)


class CommandStub:
    """The stand-in for one command: its rules, and what it recorded."""

    def __init__(self, state: Path, name: str, executable: Path) -> None:
        self.name = name
        self.executable = executable
        self._state = state
        state.mkdir(parents=True)
        (state / "answers.json").write_text("[]", encoding="utf-8")
        script = _STUB_SOURCE.replace(_INTERPRETER_MARKER, sys.executable).replace(
            _STATE_MARKER, repr(str(state))
        )
        executable.write_text(script, encoding="utf-8")
        executable.chmod(0o755)

    def answer(self, *tokens: str, stdout: str = "", stderr: str = "", returncode: int = 0) -> None:
        """Answer every later call whose argv holds `tokens` in this order, ahead of older rules."""
        path = self._state / "answers.json"
        rules: list[object] = json.loads(path.read_text(encoding="utf-8"))
        rules.append(
            {"tokens": list(tokens), "stdout": stdout, "stderr": stderr, "returncode": returncode}
        )
        path.write_text(json.dumps(rules), encoding="utf-8")

    def calls(self) -> list[Call]:
        """Every recorded call, in order."""
        path = self._state / "calls.jsonl"
        if not path.exists():
            return []
        recorded: list[Call] = []
        for entry in path.read_text(encoding="utf-8").splitlines():
            document = json.loads(entry)
            capture = document["stdin"]
            stdin = None if capture is None else (self._state / capture).read_text(encoding="utf-8")
            recorded.append(Call(argv=tuple(document["argv"]), stdin=stdin))
        return recorded

    def lines(self) -> list[str]:
        """Every recorded call as one line, in order."""
        return [call.line for call in self.calls()]


class StubKit:
    """The stand-ins for `docker`, `devcontainer` and `code`, in one directory under `root`."""

    def __init__(self, root: Path) -> None:
        self.bin_dir = root / "stub-bin"
        self.bin_dir.mkdir()
        state = root / "stub-state"
        self._stubs = {
            name: CommandStub(state / name, name, self.bin_dir / name) for name in STUBBED_COMMANDS
        }
        self.docker.answer("context", "show", stdout=f"{STUB_CONTEXT}\n")

    @property
    def docker(self) -> CommandStub:
        return self._stubs["docker"]

    @property
    def devcontainer(self) -> CommandStub:
        return self._stubs["devcontainer"]

    @property
    def code(self) -> CommandStub:
        return self._stubs["code"]

    def environment(self, **extra: str) -> dict[str, str]:
        """A process environment with the stand-ins first on PATH, and `extra` set.

        It holds PATH and HOME and nothing else of the session's, so a variable the session
        exports, `PROFILE` or `GD_PROFILES_DIR` among them, cannot decide what a case sees.
        """
        path = os.pathsep.join([str(self.bin_dir), os.environ["PATH"]])
        return {"PATH": path, "HOME": os.environ.get("HOME", ""), **extra}


def run(
    argv: Sequence[str], env: Mapping[str, str], *, cwd: Path, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    """`argv` in `cwd` with exactly `env`, within the configured timeout.

    Standard input is closed unless the case gives `stdin`, which the process reads in full.
    """
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        input=stdin,
        stdin=subprocess.DEVNULL if stdin is None else None,
        env=dict(env),
        cwd=cwd,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
