"""The record of the removal of the skills targets exists, has the shape of a record,
and is listed.

`docs/adr/0006-remove-the-skills-targets.md` records why release 2.0.0 removed the
targets `skills-install`, `skills-remove` and `skills-list`, and the three skills that
drove them. Claude Code gets the roster from the released plugin, so nothing in this
repository needs a target that reports, wires or unwires it. The record states, once,
that the link an earlier release made for Claude Code is now deleted by hand, and points
at the upgrade note, which names it. The README lists the record.

That no target, skill or document still names the removed surface is pinned where each
is read: `tests/test_skills_coverage.py` fails when a target or a skill folder of those
names returns, and the tests that check every `make <target>` a document or a skill
names fail on a command that does not exist.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import pytest
from devcontainer_config.repo import find_root
from markdown_blocks import collapse
from test_docs_bundles_and_tool_ref import _anchors

_ROOT = find_root(Path(__file__).resolve().parent)

_ADR_NAME = "0006-remove-the-skills-targets.md"
_ADR = f"docs/adr/{_ADR_NAME}"
_README = "README.md"
_RUNBOOK = "docs/environment-setup.md"

_ADR_HEADINGS = ("## Status", "## Context", "## Decision", "## Consequences")

# The targets are named without `make` before them, because a document that writes `make
# <name>` is read by `tests/test_docs_structure.py` as a command to run, and these no
# longer exist.
_REMOVED = (
    "skills-install",
    "skills-remove",
    "skills-list",
    "gd-skills-install",
    "gd-skills-remove",
    "gd-skills-scope",
)


@cache
def _text(relative: str) -> str:
    path = _ROOT / relative
    assert path.is_file(), f"{relative} does not exist"
    return path.read_text(encoding="utf-8")


def test_the_record_has_the_title_and_the_sections_of_a_decision_record() -> None:
    lines = _text(_ADR).splitlines()

    assert lines[0].startswith("# 0006: ")
    headings = [line for line in lines if line.startswith("## ")]
    assert tuple(headings) == _ADR_HEADINGS
    status = _text(_ADR).split("## Status", 1)[1].split("## Context", 1)[0]
    assert status.strip() == "Accepted."


@pytest.mark.parametrize("removed", _REMOVED)
def test_the_record_names_each_target_and_skill_it_removed(removed: str) -> None:
    assert f"`{removed}`" in collapse(_text(_ADR)), f"{_ADR} does not name {removed}"


def test_the_record_says_the_released_plugin_is_how_claude_code_gets_the_roster() -> (
    None
):
    flat = collapse(_text(_ADR))

    assert "released plugin" in flat
    assert "(../skills.md#releasing-the-plugin)" in flat


def test_the_record_says_the_old_link_goes_by_hand_and_the_upgrade_note_names_it() -> (
    None
):
    flat = collapse(_text(_ADR))
    note = "(../environment-setup.md#upgrading-from-a-release-before-200)"

    assert "by hand" in flat
    assert note in flat
    assert "upgrading-from-a-release-before-200" in _anchors(_RUNBOOK)
    assert "~/.claude/skills/general-dev-skills" not in flat, (
        "the upgrade note is the one home"
    )
    assert "~/.claude/skills/general-dev-skills" in collapse(_text(_RUNBOOK))


def test_the_readme_lists_the_record() -> None:
    assert f"(docs/adr/{_ADR_NAME})" in _text(_README)
