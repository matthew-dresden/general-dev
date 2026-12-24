"""A document names the profile an acting `make` command acts on, and no removed form.

Every container belongs to one profile, so the targets that act on a container need
`PROFILE=<name>`. A document that shows `make build` alone teaches a command that fails,
and a reader cannot tell a stale page from a wrong invocation. This module reads every
tracked Markdown file except the skills and the skill roster (the skills have their own
file, `tests/test_skills_profile_targets.py`) for:

- an acting `make` command that names no container. What a command is, and which targets
  act on a container or on a profile, is `acting_targets`, which the test over the
  skills shares: a command names `PROFILE=<name>`, or `ALL=1` on the fleet forms that
  take it, in the `NAME=value` words beside it, and `PROFILE_FILE=` does not count;
- a command that names a profile and the fleet together, which the target refuses;
- the forms the profile flow removed, which `tests/data/superseded-references.txt` lists
  and `superseded_terms` reads, so this module names none of them.

The module reads files and runs nothing.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from acting_targets import commands, refused, unselected
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import tracked_files
from superseded_terms import hits_in

_ROOT = find_root(Path(__file__).resolve().parent)
_TIMEOUT_ENV_VAR = "DOCS_PROFILE_TARGETS_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0
_SKILLS_PREFIX = ".agents/skills/"
_SKILL_ROSTER = "docs/skills.md"


def _documents() -> list[str]:
    """Every tracked Markdown file but the skills and the skill roster, sorted."""
    timeout = read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    return [
        name
        for name in tracked_files(_ROOT, "*.md", timeout=timeout)
        if not name.startswith(_SKILLS_PREFIX) and name != _SKILL_ROSTER
    ]


def _read(name: str) -> str:
    return (_ROOT / name).read_text(encoding="utf-8")


def test_the_scope_is_every_document_but_the_skills_and_the_roster() -> None:
    names = _documents()
    assert "README.md" in names and "docs/environment-setup.md" in names
    assert _SKILL_ROSTER not in names
    assert not [name for name in names if name.startswith(_SKILLS_PREFIX)]


@pytest.mark.parametrize("name", _documents())
def test_no_document_runs_an_acting_target_without_a_profile(name: str) -> None:
    found = [
        f"{name}:{command.line}: {command.text}" for command in unselected(_read(name))
    ]
    assert not found, (
        f"{name} shows an acting command that names no container: PROFILE=<name>, or "
        "ALL=1 "
        "on a fleet form:\n" + "\n".join(found)
    )


@pytest.mark.parametrize("name", _documents())
def test_no_document_names_a_profile_beside_the_fleet(name: str) -> None:
    found = [
        f"{name}:{command.line}: {command.text}" for command in refused(_read(name))
    ]
    assert not found, (
        f"{name} shows a command with PROFILE and ALL=1, which the target refuses:\n"
        + "\n".join(found)
    )


def test_the_documents_show_the_acting_commands_the_reader_finds() -> None:
    """A reader that found no command at all would pass on nothing."""
    carried = [name for name in _documents() if commands(_read(name))]
    assert len(carried) >= 5, (
        f"only {carried} show an acting command; the scan may be stale"
    )


# ---------------------------------------------------------------------------
# The forms the profile flow removed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", _documents())
def test_no_document_names_a_removed_form(name: str) -> None:
    found = hits_in(_read(name))
    assert not found, f"{name} names a form the profile flow removed:\n" + "\n".join(
        f"{name}:{hit}" for hit in found
    )


@pytest.mark.parametrize(
    "text",
    [
        "A bind mount reports a driver name, as /etc/hosts does.\n",
        "Name=attachment.vpc-id,Values=x\n",
        "Rename the session with tm-session-rename.\n",
        "The PROFILE_NAME= variable and GD_PROFILES_DIR=x stay.\n",
        "The container is built with CONTAINER_SHELL set to bash.\n",
        "The engine manifest is engine.json, and its filename is a constant of its "
        "own.\n",
    ],
    ids=[
        "resource-monitor",
        "aws-filter",
        "tmux",
        "other-variables",
        "container-shell",
        "engine-manifest",
    ],
)
def test_what_is_not_a_removed_form_is_left_alone(text: str) -> None:
    """The survivors of a word a removed form shares: nothing finds them."""
    assert hits_in(text) == []
