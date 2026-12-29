"""Stand-ins for the four commands a readiness check asks of this machine.

`profile-validate` asks this machine whether what a profile names is there: the keychain
for each secret, the git credential helper and `gh` for each account, and `aws` for the
exported session. A suite that runs the real make target puts a stand-in for each
command first on PATH, so no run can reach the real keychain, the real credential
helper, a real `gh` sign-in or a real AWS session, and the stand-in does these things
for the case:

- It answers from what the case said is present, and fails as the real command does for
  anything else: `security` exits 44, `gh` exits 1, `aws` exits 255 and
  `git credential fill` exits 128.
- It prints a value on standard output for everything it answers, the secret itself on
  every command and not only where the real one would, so a case that asserts the value
  reached no output is a case about what the code prints, and never about what the
  command happened to leave out.
- It answers the two ways a case can ask of a keychain that the real one has: an item
  whose access prompt nobody answers, which never answers until the stand-in ends
  itself (`keychain_never_answers`, bounded by `command_wait_support`), and an item
  whose password is bytes that are not UTF-8 (`keychain_answers_with`).
- It records every call, the argv and the standard input, so a case asserts where a
  value may appear and that no command line carries one.
- `git` is a wrapper: a `credential fill` is answered here and every other `git` command
  is run by the next `git` on PATH, because the profile selection runs real git over a
  real repository.

The stand-ins are Python scripts whose shebang is the interpreter that runs the tests
and whose state directory is written into them, so nothing depends on the environment a
make target hands down to the process that finally calls them.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest
from command_wait_support import (
    COMMAND_TIMEOUT_VARIABLE,
    stand_in_lifetime_seconds,
)
from profile_push_support import sentinel

# The commands readiness asks of this machine.
STUBBED_COMMANDS = ("security", "git", "gh", "aws")

# Two bytes that are not UTF-8, which no text is made of: what a case has `security`
# print as a password to be read as text.
NOT_UTF8 = bytes([0xFF, 0xFE])

# What each stand-in exits with for a thing it was not told is present.
SECURITY_MISSING = 44
# What `security` exits with when it ends itself after nobody answered its prompt.
SECURITY_UNANSWERED = 70
GH_MISSING = 1
AWS_MISSING = 255
GIT_MISSING = 128

_INTERPRETER_MARKER = "__INTERPRETER__"
_STATE_MARKER = "__STATE_DIRECTORY__"
_NAME_MARKER = "__COMMAND_NAME__"

# Python removes a trailing backslash and its newline inside this string, so the script
# text has no line break where a line below ends in a backslash.
_SOURCE = '''#!__INTERPRETER__
"""Stand-in: records the call and answers from what the case said is present."""

import json
import os
import sys
import threading
from pathlib import Path

STATE = Path(__STATE_DIRECTORY__)
COMMAND = __COMMAND_NAME__
argv = sys.argv[1:]
present = json.loads((STATE / "present.json").read_text(encoding="utf-8"))


def option(name):
    return argv[argv.index(name) + 1] if name in argv else None


def record(stdin):
    with (STATE / "calls.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps({"command": COMMAND, "argv": argv, \
"stdin": stdin}) + "\\n")


def fail(code, message):
    sys.stderr.write(message + "\\n")
    sys.exit(code)


if COMMAND == "git":
    if argv[:2] != ["credential", "fill"]:
        own = os.path.dirname(os.path.abspath(__file__))
        for directory in os.environ.get("PATH", "").split(os.pathsep):
            candidate = os.path.join(directory, "git")
            if (
                os.path.isfile(candidate)
                and os.access(candidate, os.X_OK)
                and os.path.dirname(os.path.abspath(candidate)) != own
            ):
                os.execv(candidate, [candidate, *argv])
        sys.exit("stand-in git: there is no other git on PATH to run this call")
    request = sys.stdin.read()
    record(request)
    fields = dict(line.split("=", 1) for line in request.splitlines() if "=" in line)
    username = fields.get("username", "")
    if username not in present["git"]:
        fail(__GIT_MISSING__, \
"fatal: could not read Password: terminal prompts disabled")
    sys.stdout.write(
        f"protocol=https\\nhost={fields.get('host', '')}\\nusername={username}\\n"
        f"password={present['git'][username]}\\n"
    )
    sys.exit(0)

record(None)
if COMMAND == "security":
    service = option("-s")
    account = option("-a")
    for item in present["security"]:
        if item["service"] == service and \
(account is None or item["account"] == account):
            if "lifetime" in item:
                threading.Event().wait(item["lifetime"])
                fail(__SECURITY_UNANSWERED__, \
"security: nobody answered the access prompt")
            if "raw_hex" in item:
                sys.stdout.buffer.write(bytes.fromhex(item["raw_hex"]) + b"\\n")
                sys.exit(0)
            sys.stdout.write(item["value"] + "\\n")
            sys.exit(0)
    fail(__SECURITY_MISSING__, "security: the specified item could not be found")
if COMMAND == "gh":
    username = option("--user")
    if username in present["gh"]:
        sys.stdout.write(present["gh"][username] + "\\n")
        sys.exit(0)
    fail(__GH_MISSING__, "no oauth token found")
if COMMAND == "aws":
    profile = option("--profile")
    if profile in present["aws"]:
        sys.stdout.write(present["aws"][profile] + "\\n")
        sys.exit(0)
    fail(__AWS_MISSING__, "the SSO session has expired or is not valid")
sys.exit("stand-in: no answer for " + COMMAND)
'''


# What the fixture profile declares, which a readiness check asks this machine for: two
# keychain secrets (one with the default service and no account, one with both labels),
# two GitHub accounts, and one exported AWS session.
API_KEY = "EXAMPLE_API_TOKEN"
ZAI = "ZAI_API_KEY"
ZAI_SERVICE = "example-service"
ZAI_ACCOUNT = "personal-user"
ACCOUNTS = ("personal-user", "work-user")
AWS_PROFILE = "example-dev"


@dataclass(frozen=True)
class Call:
    """One call a stand-in recorded: its command, its argv, and the standard input it
    read."""

    command: str
    argv: tuple[str, ...]
    stdin: str | None

    @property
    def line(self) -> str:
        """The command and its argv joined by spaces."""
        return " ".join((self.command, *self.argv))


def session_document(secret: str) -> str:
    """The JSON `aws configure export-credentials` prints, every field holding
    `secret`."""
    return json.dumps(
        {
            "Version": 1,
            "AccessKeyId": secret,
            "SecretAccessKey": secret,
            "SessionToken": secret,
            "Expiration": "2999-01-01T00:00:00Z",
        }
    )


class MacStubs:
    """The four stand-ins in one directory under `root`, and what each says is
    present."""

    def __init__(self, root: Path) -> None:
        self.bin_dir = root / "mac-bin"
        self.bin_dir.mkdir()
        self._state = root / "mac-state"
        self._state.mkdir()
        self._items: list[dict[str, str | float | None]] = []
        self._answers: dict[str, dict[str, str]] = {"git": {}, "gh": {}, "aws": {}}
        self._home = root / "mac-home"
        self._home.mkdir()
        for name in STUBBED_COMMANDS:
            script = (
                _SOURCE.replace(_INTERPRETER_MARKER, sys.executable)
                .replace(_STATE_MARKER, repr(str(self._state)))
                .replace(_NAME_MARKER, repr(name))
                .replace("__SECURITY_MISSING__", str(SECURITY_MISSING))
                .replace("__SECURITY_UNANSWERED__", str(SECURITY_UNANSWERED))
                .replace("__GH_MISSING__", str(GH_MISSING))
                .replace("__AWS_MISSING__", str(AWS_MISSING))
                .replace("__GIT_MISSING__", str(GIT_MISSING))
            )
            executable = self.bin_dir / name
            executable.write_text(script, encoding="utf-8")
            executable.chmod(0o755)
        self._write()

    def _write(self) -> None:
        document = {"security": self._items, **self._answers}
        (self._state / "present.json").write_text(
            json.dumps(document), encoding="utf-8"
        )

    def keychain_has(self, service: str, account: str | None, value: str) -> None:
        """The keychain holds an item of this service, and of this account when one is
        given."""
        self._items.append({"service": service, "account": account, "value": value})
        self._write()

    def keychain_never_answers(self, service: str, account: str | None) -> None:
        """Reading this item waits on an access prompt nobody answers.

        The stand-in ends itself after `stand_in_lifetime_seconds`, so a runner that
        sets no deadline gets an answer that is not a password, and the case fails on
        its assertion.
        """
        self._items.append(
            {
                "service": service,
                "account": account,
                "lifetime": stand_in_lifetime_seconds(),
            }
        )
        self._write()

    def keychain_answers_with(
        self, service: str, account: str | None, answer: bytes
    ) -> None:
        """Reading this item prints `answer`, which a case gives as bytes that are not
        UTF-8."""
        self._items.append(
            {"service": service, "account": account, "raw_hex": answer.hex()}
        )
        self._write()

    def git_knows(self, username: str, secret: str) -> None:
        """`git credential fill` answers for this account with `secret` as its
        password."""
        self._answers["git"][username] = secret
        self._write()

    def gh_knows(self, username: str, secret: str) -> None:
        """`gh auth token --user <username>` prints `secret`."""
        self._answers["gh"][username] = secret
        self._write()

    def aws_has_session(self, profile: str, secret: str) -> None:
        """`aws configure export-credentials --profile <profile>` prints a session of
        `secret`."""
        self._answers["aws"][profile] = session_document(secret)
        self._write()

    def calls(self, command: str | None = None) -> list[Call]:
        """Every recorded call in order, or only those of `command`."""
        log = self._state / "calls.jsonl"
        if not log.exists():
            return []
        recorded: list[Call] = []
        for line in log.read_text(encoding="utf-8").splitlines():
            document: Mapping[str, object] = json.loads(line)
            argv = document["argv"]
            stdin = document["stdin"]
            assert isinstance(argv, list), (
                f"a recorded argv is not a list: {document!r}"
            )
            assert stdin is None or isinstance(stdin, str), (
                f"a recorded stdin is not text: {line!r}"
            )
            recorded.append(
                Call(str(document["command"]), tuple(str(word) for word in argv), stdin)
            )
        return [call for call in recorded if command is None or call.command == command]

    def argv_text(self) -> str:
        """Every command line the stand-ins were given, which holds no value."""
        return "\n".join(call.line for call in self.calls())

    def environment(self, **extra: str) -> dict[str, str]:
        """A process environment with the stand-ins first on PATH, and `extra` set.

        It holds PATH, a home folder of its own and the variables `extra` names, and
        nothing else of the session's, so no variable the session exports can decide
        what a case sees, and the run reads no git configuration of the person running
        the suite.
        """
        path = os.pathsep.join([str(self.bin_dir), os.environ["PATH"]])
        return {"PATH": path, "HOME": str(self._home), **extra}

    def on_path(self, monkeypatch: pytest.MonkeyPatch, *, deadline: float) -> float:
        """Put the stand-ins first on PATH of this process, for a case that runs
        `hostcreds.subprocess_runner` itself, and give the runner the deadline the
        case names.

        `deadline` is the seconds the runner waits for a command: `deadline_seconds()`
        for a case about a stand-in that never answers, which is the deadline that
        ends it, and `answer_deadline_seconds()` for a case that expects an answer,
        which no load makes a stand-in miss. Returns the deadline in seconds. Nothing
        of the session's real PATH is reached before a stand-in, so no run can reach
        the real keychain.
        """
        for variable, value in self.environment().items():
            monkeypatch.setenv(variable, value)
        monkeypatch.setenv(COMMAND_TIMEOUT_VARIABLE, str(deadline))
        return deadline


def stock_the_fixture_profile(
    stubs: MacStubs,
    *,
    token_service: str,
    keychain: bool = True,
    git: Iterable[str] = ACCOUNTS,
    gh: Iterable[str] = ACCOUNTS,
    aws: bool = True,
) -> list[str]:
    """Make present what the fixture profile names, as far as the case says, and return
    every value planted, each a sentinel no output may hold.

    `token_service` is the service of the keychain item `EXAMPLE_API_TOKEN` has by
    default, which is named for the project.
    """
    planted: list[str] = []

    def value(label: str) -> str:
        planted.append(sentinel(label))
        return planted[-1]

    if keychain:
        stubs.keychain_has(token_service, None, value("keychain-token"))
        stubs.keychain_has(ZAI_SERVICE, ZAI_ACCOUNT, value("keychain-zai"))
    for username in git:
        stubs.git_knows(username, value(f"git-{username}"))
    for username in gh:
        stubs.gh_knows(username, value(f"gh-{username}"))
    if aws:
        stubs.aws_has_session(AWS_PROFILE, value("aws"))
    return planted
