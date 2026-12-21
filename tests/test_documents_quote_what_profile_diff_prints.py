"""The documents quote the lines `make profile-diff` and `make verify-container` print, and the code
prints those lines.

The two profile skills and the profiles page describe the output of `make profile-diff`, which an
operator reads before a push, and of `make verify-container`, which they read after one. A
description that is written from memory drifts: one skill said an empty result means the container
matches, and the command prints one line that says so; another said the lines name a `remove` or a
`change`, and the command marks them `+`, `~` and `-`.

Each diff line quoted below is made by `diff_lines`, the function the command prints through, from a
difference built here, and each verification line is made by `verify` over a container in a folder,
the function and the container the command checks. The test fails when a document does not hold the
line. A reword in the producer fails the documents that quote it, and a document that stops quoting
it fails here.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import devcontainer_config.profile_push as profile_push
import pytest
from devcontainer_config.repo import find_root
from gd_kit.profile.state import SECTION_OPENCODE, SECTION_SECRETS, Diff, Entry
from markdown_blocks import collapse
from profile_push_support import FakeContainer, a_container, a_mac, profile_of, verify_profile

_ROOT = find_root(Path(__file__).resolve().parent)

DOCTOR = ".agents/skills/gd-profile-doctor/SKILL.md"
APPLY = ".agents/skills/gd-profile-apply/SKILL.md"
PAGE = "docs/profiles.md"

# The placeholder every document writes for a profile name.
NAME = "<name>"
ADDED_NAME = "EXAMPLE_API_TOKEN"
REMOVED_NAME = "RETIRED_TOKEN"
TOGGLE_NAME = "ZAI_ENABLED"
ADDED_BUNDLE = "terraform"
REMOVED_BUNDLE = "azure"
NOT_RECORDED = "(not recorded)"

# The sections and the entry the environment's record gives names to. They are the names the
# difference carries, and a document quotes them as the command prints them.
BUNDLES_SECTION = "bundles"
TOOL_SECTION = "tool"
REF_NAME = "ref"


def _line(difference: Diff) -> str:
    """The one line `diff_lines` prints for a difference that holds one entry or none."""
    (line,) = profile_push.diff_lines(NAME, difference)
    return line


NONE_LINE = _line(Diff((), (), ()))
ADDED_LINE = _line(Diff((Entry(SECTION_SECRETS, ADDED_NAME),), (), ()))
REMOVED_LINE = _line(Diff((), (), (Entry(SECTION_SECRETS, REMOVED_NAME),)))
TOGGLE_LINE = _line(Diff((), (Entry(SECTION_OPENCODE, TOGGLE_NAME),), ()))
BUNDLE_ADDED_LINE = _line(Diff((Entry(BUNDLES_SECTION, ADDED_BUNDLE),), (), ()))
BUNDLE_REMOVED_LINE = _line(Diff((), (), (Entry(BUNDLES_SECTION, REMOVED_BUNDLE),)))
REF_LINE = _line(Diff((), (Entry(TOOL_SECTION, REF_NAME),), ()))
UNRECORDED_LINE = _line(Diff((), (Entry(BUNDLES_SECTION, NOT_RECORDED),), ()))

# (the document, the line it quotes)
QUOTES = [
    (DOCTOR, NONE_LINE),
    (DOCTOR, ADDED_LINE),
    (DOCTOR, REMOVED_LINE),
    (DOCTOR, UNRECORDED_LINE),
    (APPLY, NONE_LINE),
    (APPLY, ADDED_LINE),
    (APPLY, TOGGLE_LINE),
    (APPLY, BUNDLE_ADDED_LINE),
    (APPLY, UNRECORDED_LINE),
    (PAGE, NONE_LINE),
    (PAGE, ADDED_LINE),
    (PAGE, REMOVED_LINE),
    (PAGE, TOGGLE_LINE),
    (PAGE, BUNDLE_ADDED_LINE),
    (PAGE, BUNDLE_REMOVED_LINE),
    (PAGE, REF_LINE),
    (PAGE, UNRECORDED_LINE),
]


@pytest.mark.parametrize(("relative", "line"), QUOTES, ids=[f"{d}: {q[:40]}" for d, q in QUOTES])
def test_a_document_quotes_a_line_the_command_prints(relative: str, line: str) -> None:
    text = collapse((_ROOT / relative).read_text(encoding="utf-8"))

    assert line in text, f"{relative} does not quote the line the command prints: {line!r}"


# ---------------------------------------------------------------------------
# the lines of `make verify-container` that are about the bundles and the ref
# ---------------------------------------------------------------------------

_Maker = Callable[[Path], str]


def _failure(
    tmp_path: Path,
    prefix: str,
    *,
    bundles: tuple[str, ...] | None,
    installed: tuple[str, ...],
    selects: list[str] | None = None,
    tool_ref: str = "",
    wants_ref: str | None = None,
) -> str:
    """The one line `verify` prints that starts with `FAIL <prefix>` for a container built with
    `bundles` that holds `installed`, checked against a profile that selects `selects`."""
    _, values = a_mac()
    container: FakeContainer = a_container(
        tmp_path, values, bundles=bundles, installed=installed, tool_ref=tool_ref
    )
    edits: list[tuple[tuple[str, ...], object]] = []
    if selects is not None:
        edits.append((("bundles",), selects))
    if wants_ref is not None:
        edits.append((("tool_ref",), wants_ref))
    lines = verify_profile(profile_of(*edits), container).lines()
    found = [line for line in lines if line.startswith(f"FAIL {prefix}")]
    assert len(found) == 1, f"the verification printed {len(found)} lines that start FAIL {prefix}"
    return found[0]


def _selected_and_missing(tmp_path: Path) -> str:
    return _failure(
        tmp_path,
        "bundle terraform",
        bundles=("aws", "azure", "k8s", "terraform"),
        installed=("aws", "azure", "k8s"),
    )


def _unselected_and_present(tmp_path: Path) -> str:
    return _failure(
        tmp_path,
        "no bundle azure",
        bundles=("aws",),
        installed=("aws", "azure"),
        selects=["aws"],
    )


def _bundle_differs(tmp_path: Path) -> str:
    return _failure(
        tmp_path,
        "bundles terraform",
        bundles=("aws", "azure", "k8s"),
        installed=("aws", "azure", "k8s", "terraform"),
    )


def _not_recorded(tmp_path: Path) -> str:
    return _failure(
        tmp_path,
        "bundles (not recorded)",
        bundles=None,
        installed=("aws", "azure", "k8s", "terraform"),
    )


def _ref_differs(tmp_path: Path) -> str:
    return _failure(
        tmp_path,
        "tool ref",
        bundles=("aws", "azure", "k8s", "terraform"),
        installed=("aws", "azure", "k8s", "terraform"),
        tool_ref="devcontainer--v1.0.0",
        wants_ref="devcontainer--v1.1.0",
    )


# (the document, the producer of the line it quotes)
VERIFY_QUOTES: list[tuple[str, _Maker]] = [
    (DOCTOR, _not_recorded),
    (DOCTOR, _unselected_and_present),
    (PAGE, _selected_and_missing),
    (PAGE, _unselected_and_present),
    (PAGE, _bundle_differs),
    (PAGE, _not_recorded),
    (PAGE, _ref_differs),
]


@pytest.mark.parametrize(
    ("relative", "maker"),
    VERIFY_QUOTES,
    ids=[f"{document}: {maker.__name__}" for document, maker in VERIFY_QUOTES],
)
def test_a_document_quotes_a_line_the_verification_prints(
    tmp_path: Path, relative: str, maker: _Maker
) -> None:
    line = maker(tmp_path)
    text = collapse((_ROOT / relative).read_text(encoding="utf-8"))

    assert line in text, f"{relative} does not quote the line the command prints: {line!r}"
