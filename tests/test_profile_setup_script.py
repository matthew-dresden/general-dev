"""The per-profile setup hook: the schema field, the state slot, and the documents.

A profile may name a setup script that sits beside its `profile.json`, and the push
delivers that script into the container and runs it there, after everything postCreate
did, the project script included. This suite holds the pins of that behavior in the
order the layers are built:

- the schema pins: `setup` is optional, names a path inside the profile folder, and is
  refused in every shape that is not one;
- the state pins: the desired state carries the declared name as a slot, and a
  difference lists the script as added or removed by that slot, and lists nothing when
  the two sides agree;
- the document pins: the profile page names the field and the rules, and the container
  page says once where in the chain the hook runs.

The delivery, the run, the changed pin and the removal pins are in the sections below
them, and read the container the way every push suite does, through
`profile_push_support`.

The path of the delivered copy and the item name are literals here, as the container
paths in `profile_push_support` are: each is one design fact of this unit, and the code
constants that carry them are read back by the cases that assert the delivery, so a
constant and its pin cannot drift apart silently. The `setup` field itself is read by
name (`_setup_of`), so this suite type-checks while the field is still absent and keeps
type-checking once it exists.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from gd_kit.profile import Entry, Profile, State, desired_state, diff, parse_profile
from profile_support import (
    changed,
    fixture_document,
    mentioning,
    problems_of,
)
from token_samples_support import a_github_token

# The name the example profile gives its script, the one place the delivered copy lands
# in the container, home-relative like every managed file, and the item a report names.
SETUP_NAME = "profile-setup.sh"
SETUP_PATH = ".config/devcontainer/profile-setup.sh"
SETUP_ITEM = "profile setup script"
SETUP_ENTRY = ("setup", "script")

_ROOT = Path(__file__).resolve().parent.parent
_PROFILES_PAGE = _ROOT / "docs" / "profiles.md"
_CONTAINER_PAGE = _ROOT / "docs" / "devcontainer.md"


def _a_profile_with_setup(name: str = SETUP_NAME) -> Profile:
    """The fixture profile with `setup` naming `name` beside its file."""
    return parse_profile(changed(fixture_document(), (("setup",), name)), name="demo")


def _bare_profile() -> Profile:
    """The fixture profile, which names no script."""
    return parse_profile(fixture_document(), name="demo")


def _setup_of(profile: Profile) -> Any:
    """The profile's `setup` field, read by name so the pin survives the field's
    absence and its arrival alike. The name sits in a local, since a literal would
    have the linter rewrite this read into an attribute access the field cannot
    carry yet."""
    field = "setup"
    return getattr(profile, field)


def _setup_slot_of(state: State) -> Any:
    """The state's `setup` slot, read by name as `_setup_of` reads the field."""
    field = "setup"
    return getattr(state, field)


def _desired(profile: Profile) -> State:
    return desired_state(profile)


# ---------------------------------------------------------------------------
# the schema
# ---------------------------------------------------------------------------


def test_the_field_names_the_script_beside_profile_json() -> None:
    assert _setup_of(_a_profile_with_setup()) == SETUP_NAME


def test_a_profile_that_names_no_script_has_none() -> None:
    assert _setup_of(_bare_profile()) is None


@pytest.mark.parametrize(
    ("value", "said"),
    [
        ("/x.sh", "profile folder"),
        ("a//b.sh", "profile folder"),
        ("./x.sh", "profile folder"),
        ("a/./b.sh", "profile folder"),
        ("../x.sh", "profile folder"),
        ("a/../b.sh", "profile folder"),
        ("x.sh/", "profile folder"),
        ("", "profile folder"),
        ("a\nb", "profile folder"),
        (3, "must be a string"),
        (None, "must be a string"),
    ],
)
def test_a_value_that_is_not_a_path_in_the_profile_folder_is_refused(
    tmp_path: Path, value: object, said: str
) -> None:
    problems = problems_of(tmp_path, changed(fixture_document(), (("setup",), value)))

    assert mentioning(problems, "setup", said) != []


def test_the_folder_root_is_not_a_path_in_the_folder(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, changed(fixture_document(), (("setup",), "/")))

    assert mentioning(problems, "setup", "profile folder") != []


def test_a_value_that_looks_like_a_credential_is_refused_as_one(
    tmp_path: Path,
) -> None:
    problems = problems_of(
        tmp_path, changed(fixture_document(), (("setup",), a_github_token("setup")))
    )

    assert mentioning(problems, "credential") != []


# ---------------------------------------------------------------------------
# the state
# ---------------------------------------------------------------------------


def test_the_desired_state_holds_the_declared_name() -> None:
    assert _setup_slot_of(_desired(_a_profile_with_setup())) == SETUP_NAME
    assert _setup_slot_of(_desired(_bare_profile())) is None


def test_the_sections_hold_the_setup_slot() -> None:
    from gd_kit.profile import SECTIONS

    assert "setup" in SECTIONS


def test_the_difference_lists_the_script_added() -> None:
    found = diff(_desired(_a_profile_with_setup()), _desired(_bare_profile()))

    assert Entry(*SETUP_ENTRY) in found.added
    assert not found.is_empty


def test_the_difference_lists_the_script_removed() -> None:
    found = diff(_desired(_bare_profile()), _desired(_a_profile_with_setup()))

    assert Entry(*SETUP_ENTRY) in found.removed


def test_two_sides_that_agree_list_nothing() -> None:
    found = diff(_desired(_a_profile_with_setup()), _desired(_a_profile_with_setup()))

    assert found.is_empty


def test_the_entry_reads_as_the_item_a_report_names() -> None:
    assert Entry(*SETUP_ENTRY).label == "setup script"


# ---------------------------------------------------------------------------
# the documents
# ---------------------------------------------------------------------------


def test_the_profile_page_names_the_field_as_optional() -> None:
    text = _PROFILES_PAGE.read_text(encoding="utf-8")

    assert "`setup`: Optional." in text


def test_the_profile_page_has_a_setup_section() -> None:
    text = _PROFILES_PAGE.read_text(encoding="utf-8")

    assert re.search(r"^### `setup`$", text, re.MULTILINE)


def test_the_profile_page_names_the_container_path_and_the_run() -> None:
    text = _PROFILES_PAGE.read_text(encoding="utf-8")

    assert SETUP_PATH in text, "where the delivered copy lands"
    assert SETUP_ITEM in text, "the item the push, the diff and verify name"
    assert "runs it as the container user" in text


def test_the_container_page_says_where_in_the_chain_the_hook_runs() -> None:
    text = _CONTAINER_PAGE.read_text(encoding="utf-8")

    assert "setup script" in text
    assert "after the project script" in text, "the order the issue asks about"
