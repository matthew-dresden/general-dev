"""What each release of this repository gives the Python feature, held to the release
the build names and to the files that speak of it.

A build refuses an image whose Python interpreter the feature did not verify, and a
profile whose `tool_ref` names a release that gives the feature `latest` builds such an
image. `lib.sh` names the first release that does not (`RD_FIRST_RELEASE_WITH_THE_PIN`),
and the refusal, the docs and the CI profile that pins a release follow it. Only a
release says which release that is, so `tests/data/python-feature-by-release.json` lists
the `version` option of the Python feature in the `.devcontainer/devcontainer.json` of
every release tag, and these cases read that file and no tag: a CI checkout is shallow
and holds none.

The files that describe what a workflow builds are read for sentences that stopped being
true when the profile that pins a release moved to the first release the build does not
refuse.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from build_support import lib_constant
from devcontainer_config.tool_ref import RELEASE_PREFIX
from gd_kit.profile.model import SCHEMA_VERSION, TOOL_REF_FLOOR
from gd_kit.semver import version_of
from python_version_support import (
    FIRST_LINE_THE_FEATURE_CANNOT_VERIFY,
    interpreter_line,
)
from test_build_unverified_python import _flattened

_ROOT = Path(__file__).resolve().parents[1]
_TABLE = _ROOT / "tests" / "data" / "python-feature-by-release.json"
_PINNED_PROFILE = _ROOT / "tests" / "data" / "profiles" / "ci-pinned" / "profile.json"
FIRST_RELEASE_NAME = "RD_FIRST_RELEASE_WITH_THE_PIN"

# What an option that is no line says: the feature takes the newest release.
LATEST = "latest"

Version = tuple[int, int, int]


def _release(tag: str) -> Version:
    """The version a release tag names."""
    version = version_of(tag, RELEASE_PREFIX)
    assert version is not None, f"{tag!r} is not a release tag of {RELEASE_PREFIX}"
    return version


def _table() -> dict[str, str]:
    """The `version` option of the Python feature of each release tag."""
    assert _TABLE.is_file(), f"{_TABLE.relative_to(_ROOT)} does not exist"
    table = json.loads(_TABLE.read_text(encoding="utf-8"))
    assert isinstance(table, dict) and table, "the table is an object, a row a release"
    assert all(isinstance(value, str) for value in table.values()), (
        "every option is text, as the file writes it"
    )
    return {str(tag): str(value) for tag, value in table.items()}


def _verified(option: str) -> bool:
    """Whether the option names a line the feature verifies. `latest` does not, since
    the feature takes the newest release for it, and a line the feature cannot verify
    does not."""
    if option == LATEST:
        return False
    line = interpreter_line(option, "an option of the table")
    return line < FIRST_LINE_THE_FEATURE_CANNOT_VERIFY


def _first_verified() -> str:
    """The oldest release whose option names a line the feature verifies."""
    verified = [tag for tag, option in _table().items() if _verified(option)]
    assert verified, "no release of the table gives the feature a line it verifies"
    return min(verified, key=_release)


def test_the_table_lists_each_release_tag_once_oldest_first() -> None:
    versions = [_release(tag) for tag in _table()]

    assert versions == sorted(set(versions))


def test_every_option_of_the_table_is_latest_or_a_line() -> None:
    for tag, option in _table().items():
        if option != LATEST:
            interpreter_line(option, f"the option of {tag}")


def test_the_floor_is_a_row_of_the_table() -> None:
    assert TOOL_REF_FLOOR[SCHEMA_VERSION] in _table()


def test_the_constant_is_the_first_release_that_gives_a_line_the_feature_verifies() -> (
    None
):
    assert lib_constant(FIRST_RELEASE_NAME) == _first_verified(), (
        f"{FIRST_RELEASE_NAME} in lib.sh is not the first release of "
        f"{_TABLE.relative_to(_ROOT)} whose option names a line the feature verifies"
    )


def test_each_release_from_the_floor_to_the_constant_gives_an_unverified_image() -> (
    None
):
    """A release before the floor cannot be named, so the rows from the floor up are
    the ones a profile can name, and each of them is refused: its option is `latest` or
    a line the feature cannot verify."""
    floor = _release(TOOL_REF_FLOOR[SCHEMA_VERSION])
    first = _release(lib_constant(FIRST_RELEASE_NAME))

    named = {
        tag: option
        for tag, option in _table().items()
        if floor <= _release(tag) < first
    }

    assert named, "the table has no release between the floor and the constant"
    assert {tag: option for tag, option in named.items() if _verified(option)} == {}


def test_the_profile_that_pins_a_release_names_that_release_or_a_later_one() -> None:
    document = json.loads(_PINNED_PROFILE.read_text(encoding="utf-8"))

    assert _release(document["tool_ref"]) >= _release(_first_verified())


# The sentences no file may say any more. A profile of the CI was pinned to the oldest
# release until that release became one the build refuses, and the comment on the first
# release that carries the pin said every release before it gives `latest`, which the
# ten releases before the floor do not. Each is read with the mark of a comment and the
# breaks of a line taken out, so a sentence wrapped over two lines is found.
_STALE = [
    "pinned to the oldest release",
    "every release before it gives the feature",
]


def _files_that_describe_what_a_workflow_builds() -> list[Path]:
    this = Path(__file__).resolve()
    return [
        *sorted((_ROOT / ".github" / "workflows").glob("*.yml")),
        *sorted(path for path in (_ROOT / "tests").glob("*.py") if path != this),
        *sorted((_ROOT / "docs").rglob("*.md")),
        *sorted((_ROOT / ".devcontainer" / "remote-docker").glob("*.sh")),
    ]


@pytest.mark.parametrize("sentence", _STALE)
def test_no_file_says(sentence: str) -> None:
    said = [
        str(path.relative_to(_ROOT))
        for path in _files_that_describe_what_a_workflow_builds()
        if sentence in _flattened(path)
    ]

    assert said == [], f"these files say {sentence!r}: {said}"


def test_the_scan_finds_a_sentence_wrapped_over_two_comment_lines(
    tmp_path: Path,
) -> None:
    wrapped = tmp_path / "comment.yml"
    wrapped.write_text(
        "# a profile pinned to the\n# oldest release\n", encoding="utf-8"
    )

    assert _STALE[0] in _flattened(wrapped)
