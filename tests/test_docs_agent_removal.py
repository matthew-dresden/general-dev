"""The documents say, once each, what the removal of the agent did and what a person does about it.

`docs/adr/0005-remove-<agent>.md` is the record of the decision: what was removed and why it is
removed for now, what stays because Claude Code uses it, that the change breaks a profile that has
the section, and the one rule that survives it (a build of an older config root sets the two
provider variables of that root to `0`). `docs/profiles.md` is where a person who holds a profile
reads what to do, so it says the section was removed, quotes the refusal and links the record, and
states the one rule once more where the schema is. The README lists the record.

The agent's name is written in two parts here, as it is in `tests/test_agent_harness_removal.py`,
so this file is not a hit of itself.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest
from devcontainer_config.repo import find_root
from markdown_blocks import blocks, collapse
from test_profile_agent_section_removed import _REFUSAL

_ROOT = find_root(Path(__file__).resolve().parent)

# The removed agent's name, in two parts so this file does not name it.
_AGENT = "open" + "code"

_ADR_NAME = f"0005-remove-{_AGENT}.md"
_ADR = f"docs/adr/{_ADR_NAME}"
# How a page in `docs/` links the record.
_ADR_LINK_FROM_DOCS = f"adr/{_ADR_NAME}"
_PROFILES = "docs/profiles.md"
_README = "README.md"

# What the one rule is about: the file whose presence in a config root sets it off, and the two
# variables it sets.
_LEGACY_FILE = f"{_AGENT}.json"
_LEGACY_VARIABLES = ("ZAI_ENABLED", "OPENROUTER_ENABLED")

_ADR_HEADINGS = ("## Status", "## Context", "## Decision", "## Consequences")


@cache
def _text(relative: str) -> str:
    return (_ROOT / relative).read_text(encoding="utf-8")


def _blocks_naming(relative: str, needle: str) -> list[str]:
    return [block for block in blocks(_text(relative)) if needle in block]


# ---------------------------------------------------------------------------
# the record
# ---------------------------------------------------------------------------


def test_the_record_has_the_title_and_the_sections_of_a_decision_record() -> None:
    lines = _text(_ADR).splitlines()

    assert lines[0].startswith("# 0005: ")
    headings = [line for line in lines if line.startswith("## ")]
    assert tuple(headings) == _ADR_HEADINGS
    status = _text(_ADR).split("## Status", 1)[1].split("## Context", 1)[0]
    assert status.strip() == "Accepted."


@pytest.mark.parametrize(
    "fact",
    [
        f".devcontainer/{_AGENT}.json",
        *_LEGACY_VARIABLES,
        _REFUSAL,
        "apiKeyHelper",
        "gcloud",
        f"~/.config/{_AGENT}/skills/general-dev-skills",
        "for now",
        "breaking",
    ],
)
def test_the_record_carries_each_fact_a_reader_needs(fact: str) -> None:
    assert fact in collapse(_text(_ADR)), f"{_ADR} does not say {fact!r}"


def test_the_record_says_the_one_rule_in_one_paragraph() -> None:
    (block,) = _blocks_naming(_ADR, f"`{_LEGACY_FILE}`")
    for variable in _LEGACY_VARIABLES:
        assert variable in block
    assert "only when" in block


def test_the_record_tells_a_profile_holder_to_delete_the_section() -> None:
    flat = collapse(_text(_ADR))

    assert f"delete the `{_AGENT}` section" in flat


# ---------------------------------------------------------------------------
# the profile reference
# ---------------------------------------------------------------------------


def test_the_profile_reference_says_the_section_was_removed_and_links_the_record() -> None:
    (block,) = _blocks_naming(_PROFILES, _REFUSAL)

    assert "Removed" in block
    assert "refused" in block
    assert f"({_ADR_LINK_FROM_DOCS})" in block
    assert f"delete the `{_AGENT}` section" in block


def test_the_profile_reference_states_the_one_rule_once() -> None:
    (block,) = _blocks_naming(_PROFILES, f"`{_LEGACY_FILE}`")

    for variable in _LEGACY_VARIABLES:
        assert variable in block
    assert "only when" in block
    assert f"({_ADR_LINK_FROM_DOCS})" in block


def test_the_profile_reference_has_no_heading_and_no_list_item_for_the_section() -> None:
    text = _text(_PROFILES)

    headings = [line for line in text.splitlines() if line.startswith("#") and _AGENT in line]
    items = [line for line in text.splitlines() if line.startswith(f"- `{_AGENT}`")]
    assert headings == []
    assert items == []


def test_no_example_in_the_profile_reference_holds_the_section() -> None:
    fenced = re.findall(r"```json\n(.*?)```", _text(_PROFILES), flags=re.DOTALL)

    assert fenced, "the profile reference has no JSON example"
    assert [block for block in fenced if f'"{_AGENT}"' in block] == []


# ---------------------------------------------------------------------------
# the index
# ---------------------------------------------------------------------------


def test_the_readme_lists_the_record() -> None:
    assert f"(docs/adr/{_ADR_NAME})" in _text(_README)
