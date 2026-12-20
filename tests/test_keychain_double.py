"""The keychain double of the `creds-init` suites refuses what the real `security` refuses.

`security add-generic-password` cannot add an item that exists unless it is given `-U` (its man
page: "Update item if it already exists (if omitted, the item cannot already exist)"), so a case
that stores over an item is only about the command under test if the double says the same.
"""

from __future__ import annotations

from keychain_support import (
    DUPLICATE_ITEM_STATUS,
    UPDATE_FLAG,
    FakeKeychain,
    seeded_value,
)

SERVICE = "a-service"
ACCOUNT = "an-account"


def _document(value: str, *flags: str) -> str:
    return (
        " ".join(["add-generic-password", *flags, "-s", SERVICE, "-a", ACCOUNT, "-w", f'"{value}"'])
        + "\n"
    )


def _store(keychain: FakeKeychain, document: str) -> int:
    return keychain(("security", "-i"), document).returncode


def test_an_item_that_exists_is_refused_without_the_update_flag_and_is_left_as_it_was() -> None:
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
