"""The documents quote the lines `make profile-diff` prints, and the code prints those lines.

The two profile skills and the profiles page describe the output of `make profile-diff`, which an
operator reads before a push. A description that is written from memory drifts: one skill said an
empty result means the container matches, and the command prints one line that says so; another
said the lines name a `remove` or a `change`, and the command marks them `+`, `~` and `-`.

Each line quoted below is made by `diff_lines`, the function the command prints through, from a
difference built here, and the test fails when a document does not hold it. A reword in the
producer fails the documents that quote it, and a document that stops quoting it fails here.
"""

from __future__ import annotations

from pathlib import Path

import devcontainer_config.profile_push as profile_push
import pytest
from devcontainer_config.repo import find_root
from gd_kit.profile.state import SECTION_OPENCODE, SECTION_SECRETS, Diff, Entry
from markdown_blocks import collapse

_ROOT = find_root(Path(__file__).resolve().parent)

DOCTOR = ".agents/skills/gd-profile-doctor/SKILL.md"
APPLY = ".agents/skills/gd-profile-apply/SKILL.md"
PAGE = "docs/profiles.md"

# The placeholder every document writes for a profile name.
NAME = "<name>"
ADDED_NAME = "EXAMPLE_API_TOKEN"
REMOVED_NAME = "RETIRED_TOKEN"
TOGGLE_NAME = "ZAI_ENABLED"


def _line(difference: Diff) -> str:
    """The one line `diff_lines` prints for a difference that holds one entry or none."""
    (line,) = profile_push.diff_lines(NAME, difference)
    return line


NONE_LINE = _line(Diff((), (), ()))
ADDED_LINE = _line(Diff((Entry(SECTION_SECRETS, ADDED_NAME),), (), ()))
REMOVED_LINE = _line(Diff((), (), (Entry(SECTION_SECRETS, REMOVED_NAME),)))
TOGGLE_LINE = _line(Diff((), (Entry(SECTION_OPENCODE, TOGGLE_NAME),), ()))

# (the document, the line it quotes)
QUOTES = [
    (DOCTOR, NONE_LINE),
    (DOCTOR, ADDED_LINE),
    (DOCTOR, REMOVED_LINE),
    (APPLY, NONE_LINE),
    (APPLY, ADDED_LINE),
    (APPLY, TOGGLE_LINE),
    (PAGE, NONE_LINE),
    (PAGE, ADDED_LINE),
    (PAGE, REMOVED_LINE),
    (PAGE, TOGGLE_LINE),
]


@pytest.mark.parametrize(("relative", "line"), QUOTES, ids=[f"{d}: {q[:40]}" for d, q in QUOTES])
def test_a_document_quotes_a_line_the_command_prints(relative: str, line: str) -> None:
    text = collapse((_ROOT / relative).read_text(encoding="utf-8"))

    assert line in text, f"{relative} does not quote the line the command prints: {line!r}"
