"""A message that tells an operator to run an acting make target says which profile it
acts on.

A container belongs to a profile, so `make push-creds`, `make creds-init` and the other
acting targets (`acting_targets.ACTING_TARGETS`) refuse to run without `PROFILE=<name>`.
A message that tells someone to run one bare sends them to a command that fails. These
cases run the messages a person reads when a push or `creds-init` stops, and check each
names the profile it was run for, and where the push knows the profile, the real one.
That every text of every module, script and example names the profile with an acting
target is `tests/test_messages_name_the_profile.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import devcontainer_config.hostcreds as hostcreds
import pytest
from acting_targets import commands
from gitfixtures import import_cli, run_cli
from keychain_support import FakeKeychain, StubGetpass
from profile_push_support import (
    FakeMac,
    a_container,
    a_mac,
    module,
    profile_of,
    push_profile,
)
from push_wire_support import ROOT, profile_on_disk


def _bare_commands(message: str) -> list[str]:
    return [
        command.text for command in commands(message) if not command.selects_a_container
    ]


def _no_keychain_item(mac: FakeMac) -> None:
    mac.keychain.clear()


def _empty_keychain_item(mac: FakeMac) -> None:
    for service in mac.keychain:
        mac.keychain[service] = ""


def _no_aws_session(mac: FakeMac) -> None:
    mac.aws.clear()


def _failed_push(tmp_path: Path, spoil: Callable[[FakeMac], None]) -> str:
    """The message of a push of the profile `demo` that stops while it resolves a
    value."""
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


def test_a_push_that_finds_an_empty_keychain_item_says_creds_init_stores_over_it(
    tmp_path: Path,
) -> None:
    """`creds-init` stores over an item whose password is empty (`-U`), so the line that
    names it covers that state as well as a missing item: a person who reads "if the
    item is not in the keychain yet" about an item that is there would pass it by."""
    message = _failed_push(tmp_path, _empty_keychain_item)

    hint = message.splitlines()[-1]
    assert hint.endswith("store it with: make creds-init PROFILE=demo")
    assert "holds no password" in hint
    assert "an empty one under another account is named" in hint, (
        "the store updates the account it writes, and says so of an empty item under "
        "another"
    )


def test_creds_init_names_the_profile_when_it_is_given_no_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile_file = profile_on_disk(tmp_path, name="demo")
    monkeypatch.setattr(hostcreds, "subprocess_runner", FakeKeychain())
    monkeypatch.setattr(import_cli(), "getpass", StubGetpass([""]))

    code = run_cli(
        monkeypatch, ROOT, ["creds-init", "--profile-file", str(profile_file)]
    )

    assert code == 1
    assert "make creds-init PROFILE=demo" in capsys.readouterr().err


def test_a_push_that_cannot_get_an_aws_session_does_not_send_anyone_to_the_keychain(
    tmp_path: Path,
) -> None:
    """`creds-init` stores a keychain item and cannot store an AWS session, so the line
    that names it belongs to a failed keychain read and to no other source."""
    message = _failed_push(tmp_path, _no_aws_session)

    assert "creds-init" not in message
    assert "keychain" not in message
    assert "aws" in message, (
        "the message is about the AWS session, which is what failed"
    )
