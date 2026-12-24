"""The keychain double of the `creds-init` suites refuses what the real `security`
refuses.

`security add-generic-password` cannot add an item that exists unless it is given `-U`
(its man page: "Update item if it already exists (if omitted, the item cannot already
exist)"), so a case that stores over an item is only about the command under test if the
double says the same.
"""

from __future__ import annotations

import pytest
from keychain_support import (
    DUPLICATE_ITEM_STATUS,
    ITEM_NOT_FOUND_STATUS,
    READ_REFUSED_MESSAGE,
    READ_REFUSED_STATUS,
    UPDATE_FLAG,
    FakeKeychain,
    seeded_value,
)

SERVICE = "a-service"
ACCOUNT = "an-account"


def _document(value: str, *flags: str) -> str:
    return (
        " ".join(
            [
                "add-generic-password",
                *flags,
                "-s",
                SERVICE,
                "-a",
                ACCOUNT,
                "-w",
                f'"{value}"',
            ]
        )
        + "\n"
    )


def _store(keychain: FakeKeychain, document: str) -> int:
    return keychain(("security", "-i"), document).returncode


def test_existing_item_is_refused_without_the_update_flag_and_is_left_alone() -> None:
    keychain = FakeKeychain()
    first, second = seeded_value(), seeded_value()
    assert _store(keychain, _document(first)) == 0

    status = _store(keychain, _document(second))

    assert status == DUPLICATE_ITEM_STATUS
    assert keychain.items == {(SERVICE, ACCOUNT): first}


def test_an_item_that_exists_is_updated_by_the_update_flag() -> None:
    keychain = FakeKeychain()
    keychain.items[(SERVICE, ACCOUNT)] = ""
    value = seeded_value()

    status = _store(keychain, _document(value, UPDATE_FLAG))

    assert status == 0
    assert keychain.items == {(SERVICE, ACCOUNT): value}


def test_an_item_that_does_not_exist_is_added_with_or_without_the_update_flag() -> None:
    plain, updating = FakeKeychain(), FakeKeychain()
    value = seeded_value()

    assert _store(plain, _document(value)) == 0
    assert _store(updating, _document(value, UPDATE_FLAG)) == 0

    assert plain.items == updating.items == {(SERVICE, ACCOUNT): value}


def test_a_password_that_reads_like_the_update_flag_does_not_turn_it_on() -> None:
    keychain = FakeKeychain()
    keychain.items[(SERVICE, ACCOUNT)] = seeded_value()

    status = _store(keychain, _document(UPDATE_FLAG))

    assert status == DUPLICATE_ITEM_STATUS


def test_an_option_the_man_page_does_not_list_fails_the_case_and_stores_nothing() -> (
    None
):
    """The double never guesses at a command the real one would refuse: an option it
    does not know is a failure of the case, so a flag `security` rejects cannot slip
    through a `creds-init` case that stores with it."""
    keychain = FakeKeychain()
    document = (
        f'add-generic-password -Z -s {SERVICE} -a {ACCOUNT} -w "{seeded_value()}"\n'
    )

    with pytest.raises(AssertionError, match="-Z"):
        _store(keychain, document)

    assert keychain.items == {}


def _probe(keychain: FakeKeychain) -> tuple[int, str]:
    done = keychain(("security", "find-generic-password", "-w", "-s", SERVICE), None)
    return done.returncode, done.stdout + done.stderr


def test_a_read_that_is_refused_answers_its_status_for_an_item_that_is_there() -> None:
    keychain = FakeKeychain()
    value = seeded_value()
    keychain.items[(SERVICE, ACCOUNT)] = value
    keychain.read_fails[SERVICE] = READ_REFUSED_STATUS

    status, said = _probe(keychain)

    assert status == READ_REFUSED_STATUS
    assert said == READ_REFUSED_MESSAGE
    assert value not in said


def test_a_read_of_an_item_that_is_not_there_answers_the_not_found_status() -> None:
    status, _ = _probe(FakeKeychain())

    assert status == ITEM_NOT_FOUND_STATUS
