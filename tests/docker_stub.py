"""Recording stand-ins for the commands a container target runs, shared by the suites
that run them.

`container.sh` reaches three commands that talk to an engine or to VS Code: `docker`,
`devcontainer` and `code`. A suite that runs a make target or `container.sh` puts a
stand-in for each first on PATH, so no run can reach a real engine, and the stand-in
does these things for the case:

- It records every call as one argv, in order, so a case asserts what was asked and in
  what order.
- It answers from rules the case wrote. A rule names tokens that must appear in the argv
  in that order, and says what to print and which status to exit with. The rule written
  last that matches wins, so a case overrides what the kit already answers. A call no
  rule matches exits 0 and prints nothing. A rule may also name `until` tokens: it stops
  applying once an earlier call of the same command held them, which is how a case says
  that a container exists until it is removed. It may name `after` as well: it applies
  only once an earlier call of a command that exited 0 held the tokens, which is how a
  case says that a container exists once `devcontainer up` has succeeded.
- It captures what a call that reads its standard input (`exec -i`, `run -i`) was given,
  one capture per call, so a case asserts that a payload travelled on stdin and not in
  argv.
- It keeps a copy of a file a call names, for a flag the case registered with
  `keep_file_after` (`--override-config`, which a build deletes when it ends), at the
  moment of the call.
- It adds each call to one timeline shared by the three commands, so a case asserts that
  a `docker` call came before a `devcontainer` one.

The stand-ins are Python scripts whose shebang is the interpreter that runs the tests,
with the state directory written into the script, so nothing depends on the environment
a make target hands down to the script that finally calls them.

`run` is the one way these suites start a process: standard input closed, so a prompt
can never wait on the terminal, and a timeout read from the environment through
`read_positive_seconds`, as the rest of the harness does.

A case builds one `StubKit` under `tmp_path`, answers what it needs, runs, and reads the
calls:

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

# What `docker context show` prints in a kit: a context no configuration names, so a run
# that classifies its engine by the active context classifies it as local.
STUB_CONTEXT = "stub-context"

# The placeholders in the stand-in's source, replaced when a stand-in is written.
_INTERPRETER_MARKER = "__INTERPRETER__"
_STATE_MARKER = "__STATE_DIRECTORY__"
_TIMELINE_MARKER = "__TIMELINE_FILE__"
_NAME_MARKER = "__COMMAND_NAME__"

# Python removes a trailing backslash and its newline inside this string, so the script
# text has no line break where a line below ends in a backslash.
_STUB_SOURCE = '''#!__INTERPRETER__
"""Stand-in: records the call and answers from the rules the test wrote."""

import json
import sys
from pathlib import Path

STATE = Path(__STATE_DIRECTORY__)
TIMELINE = Path(__TIMELINE_FILE__)


def holds(tokens, argv):
    position = 0
    for token in tokens:
        if token not in argv[position:]:
            return False
        position = argv.index(token, position) + 1
    return True


argv = sys.argv[1:]
calls = STATE / "calls.jsonl"
lines = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
earlier = [json.loads(line)["argv"] for line in lines]
number = len(earlier) + 1
capture = None
if "-i" in argv or "--interactive" in argv:
    capture = f"stdin-{number}"
    (STATE / capture).write_bytes(sys.stdin.buffer.read())
kept = {}
for flag in json.loads((STATE / "keep.json").read_text(encoding="utf-8")):
    if flag in argv[:-1] and Path(argv[argv.index(flag) + 1]).is_file():
        name = f"file-{number}-{len(kept)}"
        (STATE / name).write_bytes(Path(argv[argv.index(flag) + 1]).read_bytes())
        kept[flag] = name


def succeeded(command, tokens):
    path = STATE.parent / command / "calls.jsonl"
    if not path.exists():
        return False
    for line in path.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        if entry["returncode"] == 0 and holds(tokens, entry["argv"]):
            return True
    return False


answer = {"stdout": "", "stderr": "", "returncode": 0}
for rule in reversed(json.loads((STATE / "answers.json").read_text(encoding="utf-8"))):
    if not holds(rule["tokens"], argv):
        continue
    if rule["until"] and any(holds(rule["until"], past) for past in earlier):
        continue
    if rule["after"] and not succeeded(rule["after"][0], rule["after"][1:]):
        continue
    answer = rule
    break
with calls.open("a", encoding="utf-8") as log:
    entry = {"argv": argv, "stdin": capture, "files": kept, "returncode": \
answer["returncode"]}
    log.write(json.dumps(entry) + "\\n")
with TIMELINE.open("a", encoding="utf-8") as log:
    log.write(json.dumps({"command": __COMMAND_NAME__, "number": number}) + "\\n")
sys.stdout.write(answer["stdout"])
sys.stderr.write(answer["stderr"])
sys.exit(answer["returncode"])
'''


@dataclass(frozen=True)
class Call:
    """One call the stand-in recorded.

    `stdin` is what it read from standard input if it did, and `files` holds, by flag,
    the content of each file the call named after a flag registered with
    `keep_file_after`.
    """

    argv: tuple[str, ...]
    stdin: str | None
    files: Mapping[str, str]

    @property
    def line(self) -> str:
        """The argv joined by spaces, for a case that asserts on a fragment of it."""
        return " ".join(self.argv)


class CommandStub:
    """The stand-in for one command: its rules, and what it recorded."""

    def __init__(
        self, state: Path, name: str, executable: Path, timeline: Path
    ) -> None:
        self.name = name
        self.executable = executable
        self._state = state
        state.mkdir(parents=True)
        (state / "answers.json").write_text("[]", encoding="utf-8")
        (state / "keep.json").write_text("[]", encoding="utf-8")
        script = (
            _STUB_SOURCE.replace(_INTERPRETER_MARKER, sys.executable)
            .replace(_STATE_MARKER, repr(str(state)))
            .replace(_TIMELINE_MARKER, repr(str(timeline)))
            .replace(_NAME_MARKER, repr(name))
        )
        executable.write_text(script, encoding="utf-8")
        executable.chmod(0o755)

    @property
    def log(self) -> Path:
        """The file the stand-in appends one JSON line to for each call it records."""
        return self._state / "calls.jsonl"

    def keep_file_after(self, flag: str) -> None:
        """Keep a copy of the file named after `flag`, as it is when each later call is
        made.

        A build deletes the configuration it hands `devcontainer up` when it ends, so a
        case that reads it afterward asks the stand-in to have kept it.
        """
        path = self._state / "keep.json"
        flags: list[str] = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps([*flags, flag]), encoding="utf-8")

    def answer(
        self,
        *tokens: str,
        stdout: str = "",
        stderr: str = "",
        returncode: int = 0,
        until: Sequence[str] = (),
        after: Sequence[str] = (),
    ) -> None:
        """Answer every later call whose argv holds `tokens` in this order, ahead of
        older rules.

        With `until`, the rule stops applying once an earlier call of this command held
        those tokens in this order, and the older rules answer from then on. A case that
        says "the container is there until `rm -f`" writes the rule with `until=("rm",
        "-f")`.

        With `after`, whose first word names a command of the kit and whose other words
        are tokens, the rule applies only once an earlier call of that command exited 0
        holding those tokens in this order. A case that says "the container is there
        once `devcontainer up` has succeeded" writes the rule with
        `after=("devcontainer", "up")`: an `up` that failed made none, and the older
        rules answer.
        """
        if after and after[0] not in STUBBED_COMMANDS:
            raise ValueError(
                f"after names {after[0]!r}, which is not one of {STUBBED_COMMANDS}"
            )
        path = self._state / "answers.json"
        rules: list[object] = json.loads(path.read_text(encoding="utf-8"))
        rules.append(
            {
                "tokens": list(tokens),
                "until": list(until),
                "after": list(after),
                "stdout": stdout,
                "stderr": stderr,
                "returncode": returncode,
            }
        )
        path.write_text(json.dumps(rules), encoding="utf-8")

    def calls(self) -> list[Call]:
        """Every recorded call, in order."""
        if not self.log.exists():
            return []
        recorded: list[Call] = []
        for entry in self.log.read_text(encoding="utf-8").splitlines():
            document = json.loads(entry)
            capture = document["stdin"]
            stdin = (
                None
                if capture is None
                else (self._state / capture).read_text(encoding="utf-8")
            )
            files = {
                flag: (self._state / name).read_text(encoding="utf-8")
                for flag, name in document["files"].items()
            }
            recorded.append(
                Call(argv=tuple(document["argv"]), stdin=stdin, files=files)
            )
        return recorded

    def lines(self) -> list[str]:
        """Every recorded call as one line, in order."""
        return [call.line for call in self.calls()]


class StubKit:
    """The stand-ins for `docker`, `devcontainer` and `code`, in one directory under
    `root`."""

    def __init__(self, root: Path) -> None:
        self.bin_dir = root / "stub-bin"
        self.bin_dir.mkdir()
        state = root / "stub-state"
        state.mkdir()
        self._timeline = state / "timeline.jsonl"
        self._stubs = {
            name: CommandStub(state / name, name, self.bin_dir / name, self._timeline)
            for name in STUBBED_COMMANDS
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

    @property
    def timeline_file(self) -> Path:
        """The file the three stand-ins each add a line to, so another stand-in can say
        how many calls had been made when it was called."""
        return self._timeline

    def timeline(self) -> list[tuple[str, Call]]:
        """Every call of the three commands in the order they were made, with the
        command's name."""
        if not self._timeline.exists():
            return []
        done: list[tuple[str, Call]] = []
        for entry in self._timeline.read_text(encoding="utf-8").splitlines():
            document = json.loads(entry)
            command: str = document["command"]
            done.append((command, self._stubs[command].calls()[document["number"] - 1]))
        return done

    def environment(self, **extra: str) -> dict[str, str]:
        """A process environment with the stand-ins first on PATH, and `extra` set.

        It holds PATH and HOME and nothing else of the session's, so a variable the
        session exports, `PROFILE` or `GD_PROFILES_DIR` among them, cannot decide what a
        case sees.
        """
        path = os.pathsep.join([str(self.bin_dir), os.environ["PATH"]])
        return {"PATH": path, "HOME": os.environ.get("HOME", ""), **extra}


def command_timeout() -> float:
    """The seconds a test waits for a process it starts, read from the environment.

    The one place the shell and Makefile suites take a timeout from, so that no case
    holds a number of its own and none starts a process that can wait for ever.
    """
    return read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)


def run(
    argv: Sequence[str], env: Mapping[str, str], *, cwd: Path, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    """`argv` in `cwd` with exactly `env`, within the configured timeout.

    Standard input is closed unless the case gives `stdin`, which the process reads in
    full.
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
        timeout=command_timeout(),
    )
