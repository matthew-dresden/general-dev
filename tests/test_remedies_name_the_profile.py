"""A message that tells an operator to run an acting make target says which profile it acts on.

A container belongs to a profile, so `make push-creds`, `make creds-init` and the other acting
targets (`acting_targets.ACTING_TARGETS`) refuse to run without `PROFILE=<name>`. A message that
tells someone to run one bare sends them to a command that fails. These cases pin that for the
modules of the credential, state and detector code, in two ways:

- every string literal, docstring and comment of those modules that names an acting target also
  names the profile in the same text, read from the syntax tree and the token stream and not by a
  text search, so a message added later is held to the same rule;
- the messages a person reads when a push or `creds-init` stops name the profile it was run for,
  and where the push knows the profile, the real one.
"""

from __future__ import annotations

import ast
import io
import tokenize
from collections.abc import Callable, Iterator
from pathlib import Path

import devcontainer_config
import pytest
from acting_targets import commands
from devcontainer_config import hostcreds
from gitfixtures import import_cli, run_cli
from keychain_support import FakeKeychain, StubGetpass
from profile_push_support import FakeMac, a_container, a_mac, module, profile_of, push_profile
from push_wire_support import ROOT, profile_on_disk

PACKAGE = Path(devcontainer_config.__file__).resolve().parent

# The modules of the credential, state and detector code: what resolves a value, pushes and
# verifies a profile, reads a container back, checks this machine and scans for a value.
MODULES = (
    "hostcreds",
    "gitcreds",
    "profile_state",
    "profile_push",
    "profile_verify",
    "profile_checks",
    "profile_ready",
    "secrets",
    "ci_signin",
    "cli",
)

# What the text of a formatted value stands for when a message is read without running it.
HOLE = "{}"


def _texts(source: str) -> Iterator[tuple[int, str]]:
    """Every literal and every comment of `source`, as the `(line, text)` a reader sees.

    An f-string is its constant parts with a hole for each value, and a literal written as several
    adjacent strings is one text, because the syntax tree joins them as the language does.
    """
    tree = ast.parse(source)
    parts = {
        id(part)
        for node in ast.walk(tree)
        if isinstance(node, ast.JoinedStr)
        for part in node.values
    }
    for node in ast.walk(tree):
        if id(node) in parts:
            continue
        if isinstance(node, ast.JoinedStr):
            yield (
                node.lineno,
                "".join(
                    str(part.value) if isinstance(part, ast.Constant) else HOLE
                    for part in node.values
                ),
            )
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            yield token.start[0], token.string


@pytest.mark.parametrize("name", MODULES)
def test_no_text_names_an_acting_target_without_a_profile(name: str) -> None:
    source = (PACKAGE / f"{name}.py").read_text(encoding="utf-8")

    bare = [
        f"{name}.py:{line}: {command.text}"
        for line, text in _texts(source)
        for command in commands(text)
        if not command.selects_a_container
    ]

    assert not bare, "an acting target is named with no PROFILE=<name>:\n" + "\n".join(bare)


def _bare_commands(message: str) -> list[str]:
    return [command.text for command in commands(message) if not command.selects_a_container]


def _no_keychain_item(mac: FakeMac) -> None:
    mac.keychain.clear()


def _empty_keychain_item(mac: FakeMac) -> None:
    for service in mac.keychain:
        mac.keychain[service] = ""


def _no_aws_session(mac: FakeMac) -> None:
    mac.aws.clear()


def _failed_push(tmp_path: Path, spoil: Callable[[FakeMac], None]) -> str:
    """The message of a push of the profile `demo` that stops while it resolves a value."""
    mac, values = a_mac()
    spoil(mac)
    with pytest.raises(module("profile_push").PushError) as raised:
        push_profile(profile_of(name="demo"), a_container(tmp_path, values), mac)
    return str(raised.value)


KEYCHAIN_FAILURES = [
    pytest.param(_no_keychain_item, id="a keychain item that is not there"),
    pytest.param(_empty_keychain_item, id="a keychain item that holds nothing"),
]


@pytest.mark.parametrize(
    "spoil", [*KEYCHAIN_FAILURES, pytest.param(_no_aws_session, id="an AWS session")]
)
def test_a_push_that_cannot_resolve_a_value_names_the_profile_in_each_command(
    tmp_path: Path, spoil: Callable[[FakeMac], None]
) -> None:
    message = _failed_push(tmp_path, spoil)

    assert commands(message), f"the message names no command to run: {message}"
    assert _bare_commands(message) == [], message


@pytest.mark.parametrize("spoil", KEYCHAIN_FAILURES)
def test_a_push_that_cannot_read_a_keychain_item_says_which_profile_stores_it(
    tmp_path: Path, spoil: Callable[[FakeMac], None]
) -> None:
    message = _failed_push(tmp_path, spoil)

    assert "make creds-init PROFILE=demo" in message


def test_creds_init_names_the_profile_when_it_is_given_no_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile_file = profile_on_disk(tmp_path, name="demo")
    monkeypatch.setattr(hostcreds, "subprocess_runner", FakeKeychain())
    monkeypatch.setattr(import_cli(), "getpass", StubGetpass([""]))

    code = run_cli(monkeypatch, ROOT, ["creds-init", "--profile-file", str(profile_file)])

    assert code == 1
    assert "make creds-init PROFILE=demo" in capsys.readouterr().err
