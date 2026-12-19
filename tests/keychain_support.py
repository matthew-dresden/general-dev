"""A keychain and a password prompt that are fakes, for the suites of `creds-init`.

`FakeKeychain` is a `hostcreds.Runner`: it answers `security find-generic-password` from an
in-memory map of items and runs the `security -i` document that stores one, so a store can be read
back by the next probe the way the real keychain is. It records every command and its standard
input, so a case can say where a value may appear: in the store document on standard input, and
nowhere on a command line.
"""

from __future__ import annotations

import shlex
import subprocess
import uuid
from collections.abc import Mapping, Sequence


def seeded_value() -> str:
    """A generated placeholder value, unique per call, never a real credential."""
    return f"seeded-value-{uuid.uuid4().hex}"


class FakeKeychain:
    """A `hostcreds.Runner` double backing a real-shaped in-memory keychain.

    A probe answers non-zero for an absent item and the value plus one trailing newline for a
    present one, as the real command does. A probe with no `-a` matches any account for the
    service. A `security -i` document is parsed with shlex, which reads the same double-quoted,
    backslash-escaped forms `cli._security_command_quoted` writes, and the item it adds is found by
    the next probe. Anything else is a failure of the case: nothing but the keychain is asked.
    """

    def __init__(self) -> None:
        self.items: dict[tuple[str, str | None], str] = {}
        self.calls: list[tuple[tuple[str, ...], str | None]] = []
        # Setting this to False makes a store whose item is gone at once, for the re-probe.
        self.persist = True

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        command = tuple(argv)
        self.calls.append((command, stdin))
        if "find-generic-password" in command:
            return self._probe(command)
        if command == ("security", "-i"):
            return self._store(stdin or "")
        raise AssertionError(
            f"FakeKeychain was asked something that is not the keychain: {command}"
        )

    def _probe(self, command: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        service = command[command.index("-s") + 1]
        if "-a" in command:
            value = self.items.get((service, command[command.index("-a") + 1]))
        else:
            found = [v for (s, _a), v in self.items.items() if s == service]
            value = found[0] if found else None
        if value is None:
            return subprocess.CompletedProcess(
                [], 44, stdout="", stderr="The specified item could not be found"
            )
        return subprocess.CompletedProcess([], 0, stdout=value + "\n", stderr="")

    def _store(self, document: str) -> subprocess.CompletedProcess[str]:
        words = shlex.split(document)
        if not words or words[0] != "add-generic-password":
            return subprocess.CompletedProcess(
                [], 1, stdout="", stderr=f"unknown command: {document!r}"
            )
        service = words[words.index("-s") + 1]
        account = words[words.index("-a") + 1] if "-a" in words else None
        value = words[words.index("-w") + 1]
        if self.persist:
            self.items[(service, account)] = value
        return subprocess.CompletedProcess([], 0, stdout="", stderr="")

    def stores(self) -> list[tuple[tuple[str, ...], str | None]]:
        """Every `security -i` call: its command line, and the document it was given."""
        return [(argv, stdin) for argv, stdin in self.calls if argv == ("security", "-i")]

    def argv_text(self) -> str:
        """Every command line, which holds no value."""
        return "\n".join(" ".join(argv) for argv, _ in self.calls)


class StubGetpass:
    """A `getpass` double that records its prompts and answers from a queue.

    An empty queue raises, so a case that expects no prompt fails on the first unexpected one
    instead of being answered with an empty string.
    """

    def __init__(self, values: Sequence[str] = ()) -> None:
        self._values = list(values)
        self.prompts: list[str] = []

    def getpass(self, prompt: str = "") -> str:
        self.prompts.append(prompt)
        return self._values.pop(0)
