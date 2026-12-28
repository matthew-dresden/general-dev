"""What the profile selection reads from git does not depend on how git is set up for
the person.

A selection asks git for the last commit of a profile's folder and for the commits that
are not pushed, and parses the answer. Porcelain commands read the user's configuration:
`log.showSignature` prints the verdict on a signed commit before the commit, `color.ui`
set to `always` colors what `--oneline` prints, and `log.decorate` adds the names that
point at a commit. None of them may change what is parsed or what a refusal lists, so
each case sets one in the profiles repository's own configuration, where a person who
signs their commits plausibly has it, and runs `profile-resolve` in a child process,
which is the contract.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from gitfixtures import commit_text
from profile_select_support import (
    PROFILE,
    git,
    keys_of,
    profiles_repo,
    pushed,
    resolve,
    valid_documents,
)
from profile_support import changed, fixture_document
from signed_commit_support import (
    commit_signed,
    show_signatures,
    signing_key,
    verify_with,
)

_PROFILE_FILE = f"profiles/{PROFILE}/profile.json"
_SUBJECT = "rename the account"


def _renamed() -> str:
    """The demo profile with another account name: a valid edit, so a commit can carry
    it."""
    document = changed(
        fixture_document(),
        (("github", "accounts", "personal-user", "name"), "Someone Else"),
    )
    return json.dumps(document, indent=2) + "\n"


def _listed_commits(stderr: str) -> list[str]:
    """The lines of a refusal that list a commit: the ones indented by two spaces."""
    return [line for line in stderr.splitlines() if line.startswith("  ")]


@pytest.mark.parametrize(
    "selection", [{}, {"ALLOW_UNSAVED": "1"}], ids=["guarded", "allowed"]
)
def test_the_ref_is_the_commit_when_git_prints_the_signature_of_a_signed_one(
    tmp_path: Path, selection: dict[str, str]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    key = signing_key(tmp_path / "keys")
    verify_with(root, key)
    signed = commit_signed(root, _PROFILE_FILE, _renamed(), _SUBJECT, key)
    pushed(root)
    show_signatures(root)
    shown = git(
        root, "log", "-1", "--format=%H", "--", f"profiles/{PROFILE}/"
    ).splitlines()
    assert len(shown) > 1, (
        "the setting is not in effect, so this case would pass for any code"
    )

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, **selection)

    assert done.returncode == 0, done.stderr
    assert keys_of(done.stdout)["PROFILE_REF"] == signed


def test_the_unpushed_commits_are_listed_one_line_each_when_git_prints_signatures(
    tmp_path: Path,
) -> None:
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    key = signing_key(tmp_path / "keys")
    verify_with(root, key)
    commit_signed(root, _PROFILE_FILE, _renamed(), _SUBJECT, key)
    show_signatures(root)

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert done.returncode == 1
    assert done.stdout == ""
    assert "has commits that are not pushed" in done.stderr
    listed_lines = _listed_commits(done.stderr)
    assert len(listed_lines) == 1, listed_lines
    (listed,) = listed_lines
    assert re.fullmatch(rf"  [0-9a-f]{{7,64}} {_SUBJECT}", listed), listed


@pytest.mark.parametrize(
    ("setting", "value"),
    [("color.ui", "always"), ("log.decorate", "full")],
    ids=["color-always", "decorate-full"],
)
def test_the_unpushed_commits_are_listed_plain_whatever_git_is_set_to_print(
    tmp_path: Path, setting: str, value: str
) -> None:
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    commit_text(root, _PROFILE_FILE, _renamed(), _SUBJECT)
    git(root, "config", setting, value)
    shown = git(
        root, "log", "--oneline", "@{upstream}..HEAD", "--", f"profiles/{PROFILE}/"
    )
    assert not re.fullmatch(rf"[0-9a-f]{{7,64}} {_SUBJECT}\n", shown), (
        "the setting is not in effect, so this case would pass for any code"
    )

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert done.returncode == 1
    assert "has commits that are not pushed" in done.stderr
    listed_lines = _listed_commits(done.stderr)
    assert len(listed_lines) == 1, listed_lines
    (listed,) = listed_lines
    assert re.fullmatch(rf"  [0-9a-f]{{7,64}} {_SUBJECT}", listed), repr(listed)
