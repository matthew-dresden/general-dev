"""A keychain and a password prompt that are fakes, for the suites of `creds-init`.

`FakeKeychain` is a `hostcreds.Runner`: it answers `security find-generic-password` from
an in-memory map of items and runs the `security -i` document that stores one, so a
store can be read back by the next probe the way the real keychain is. It records every
command and its standard input, so a case can say where a value may appear: in the store
document on standard input, and nowhere on a command line.
"""

from __future__ import annotations

import shlex
import subprocess
import uuid
from collections.abc import Mapping, Sequence

# What `security add-generic-password` does with an item that already exists, from its
# man page: `-U` is "Update item if it already exists (if omitted, the item cannot
# already exist)". The refusal is the command's duplicate-item status, 45, and its text.
UPDATE_FLAG = "-U"
DUPLICATE_ITEM_STATUS = 45
# What a read answers for an item that is not there, and for one it may not read: 44 is
# the command's item-not-found status, and 36 is "User interaction is not allowed",
# which a locked keychain or a denied access prompt gives. The text of a failed read
# holds a marker, so a case can say that what the command printed is never repeated.
ITEM_NOT_FOUND_STATUS = 44
ITEM_NOT_FOUND_MESSAGE = "The specified item could not be found"
READ_REFUSED_STATUS = 36
READ_REFUSED_MESSAGE = (
    "security: SecKeychainSearchCopyNext: User interaction is not allowed."
)
DUPLICATE_ITEM_MESSAGE = (
    "security: SecKeychainItemCreateFromContent (<unknown>): "
    "The specified item already exists in the keychain."
)

# What a keychain item can hold, as the one rule of the newline reads it: `security`
# adds one newline to what it prints and a value is what is left when exactly that one
# is removed, so a password of one newline or one space is a password and only an empty
# one is not. Each row is what is stored, whether it is a password, and what the row is
# called. The push, the readiness check and `creds-init` read an item by this rule, and
# a suite that pins one of them to it takes its rows from here.
STORED_PASSWORDS: tuple[tuple[str, bool, str], ...] = (
    ("", False, "an empty password"),
    ("\n", True, "a password of one newline"),
    (" ", True, "a password of one space"),
    ("a password", True, "a password"),
)

# The options of `add-generic-password` that take a word, and the two that stand alone,
# as the man page lists them. An option's word may itself read like a flag (a password
# of `-U`), so the words are read by position and never searched.
_OPTIONS_WITH_A_WORD = frozenset("-a -c -C -D -G -j -l -p -s -T -w -X".split())
_OPTIONS_ALONE = frozenset({"-A", UPDATE_FLAG})


def _add_generic_password_options(
    words: Sequence[str],
) -> tuple[dict[str, str], set[str]]:
    """The options that took a word, and the ones that stood alone, of one document's
    words.

    Anything the man page does not list is a failure of the case: the double never
    guesses at a command the real one would refuse.
    """
    taking: dict[str, str] = {}
    alone: set[str] = set()
    position = 0
    while position < len(words):
        option = words[position]
        if option in _OPTIONS_WITH_A_WORD:
            taking[option] = words[position + 1]
            position += 2
        elif option in _OPTIONS_ALONE:
            alone.add(option)
            position += 1
        else:
            raise AssertionError(
                f"FakeKeychain was given an option security does not list: {option}"
            )
    return taking, alone


def seeded_value() -> str:
    """A generated placeholder value, unique per call, never a real credential."""
    return f"seeded-value-{uuid.uuid4().hex}"


class FakeKeychain:
    """A `hostcreds.Runner` double backing a real-shaped in-memory keychain.

    A probe answers non-zero for an absent item and the value plus one trailing newline
    for a present one, as the real command does. A probe with no `-a` matches any
    account for the service. A `security -i` document is parsed with shlex, which reads
    the same double-quoted, backslash-escaped forms `cli._security_command_quoted`
    writes, and the item it adds is found by the next probe. A store of an item that
    exists is refused with the duplicate-item status unless the document carries `-U`,
    as the man page says of the real command, so an item whose password is empty cannot
    be stored over by a command that leaves `-U` out. Anything else is a failure of the
    case: nothing but the keychain is asked.
    """

    def __init__(self) -> None:
        self.items: dict[tuple[str, str | None], str] = {}
        self.calls: list[tuple[tuple[str, ...], str | None]] = []
        # Setting this to False makes a store whose item is gone at once, for the
        # re-probe.
        self.persist = True
        # A service in this map is one whose read fails with the status it maps to,
        # whether or not the item is there: a locked keychain, or an access prompt that
        # was denied.
        self.read_fails: dict[str, int] = {}
        # The same, but only once a store has run: the keychain locks, or the access
        # prompt is denied, between a store and the read that follows it.
        self.read_fails_after_a_store: dict[str, int] = {}
        # A read by service alone, with no account, answers with the first item added;
        # with this set it answers with the one added last. Which of two items of one
        # service the real command returns is not known, so a case that depends on it
        # says which it assumes.
        self.newest_first = False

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
        refused = self.read_fails.get(service)
        if refused is None and self.stores():
            refused = self.read_fails_after_a_store.get(service)
        if refused is not None:
            return subprocess.CompletedProcess(
                [], refused, stdout="", stderr=READ_REFUSED_MESSAGE
            )
        if "-a" in command:
            value = self.items.get((service, command[command.index("-a") + 1]))
        else:
            found = [v for (s, _a), v in self.items.items() if s == service]
            value = (found[-1] if self.newest_first else found[0]) if found else None
        if value is None:
            return subprocess.CompletedProcess(
                [],
                ITEM_NOT_FOUND_STATUS,
                stdout="",
                stderr=ITEM_NOT_FOUND_MESSAGE,
            )
        return subprocess.CompletedProcess([], 0, stdout=value + "\n", stderr="")

    def _store(self, document: str) -> subprocess.CompletedProcess[str]:
        words = shlex.split(document)
        if not words or words[0] != "add-generic-password":
            return subprocess.CompletedProcess(
                [], 1, stdout="", stderr=f"unknown command: {document!r}"
            )
        options, flags = _add_generic_password_options(words[1:])
        service = options["-s"]
        account = options.get("-a")
        value = options["-w"]
        if (service, account) in self.items and UPDATE_FLAG not in flags:
            return subprocess.CompletedProcess(
                [], DUPLICATE_ITEM_STATUS, stdout="", stderr=DUPLICATE_ITEM_MESSAGE
            )
        if self.persist:
            self.items[(service, account)] = value
        return subprocess.CompletedProcess([], 0, stdout="", stderr="")

    def stores(self) -> list[tuple[tuple[str, ...], str | None]]:
        """Every `security -i` call: its command line, and the document it was given."""
        return [
            (argv, stdin) for argv, stdin in self.calls if argv == ("security", "-i")
        ]

    def argv_text(self) -> str:
        """Every command line, which holds no value."""
        return "\n".join(" ".join(argv) for argv, _ in self.calls)


class StubGetpass:
    """A `getpass` double that records its prompts and answers from a queue.

    An empty queue raises, so a case that expects no prompt fails on the first
    unexpected one instead of being answered with an empty string.
    """

    def __init__(self, values: Sequence[str] = ()) -> None:
        self._values = list(values)
        self.prompts: list[str] = []

    def getpass(self, prompt: str = "") -> str:
        self.prompts.append(prompt)
        return self._values.pop(0)
