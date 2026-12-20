"""A document names the profile an acting `make` command acts on, and no removed form.

Every container belongs to one profile, so the targets that act on a container need
`PROFILE=<name>`. A document that shows `make build` alone teaches a command that fails, and a
reader cannot tell a stale page from a wrong invocation. This module reads every tracked Markdown
file except the skills and the skill roster (the skills have their own file,
`tests/test_skills_profile_targets.py`) for:

- an acting `make` command that names no container. What a command is, and which targets act on a
  container or on a profile, is `acting_targets`, which the test over the skills shares: a command
  names `PROFILE=<name>`, or `ALL=1` on the fleet forms that take it, in the `NAME=value` words
  beside it, and `PROFILE_FILE=` does not count;
- a command that names a profile and the fleet together, which the target refuses;
- the forms the profile flow removed: `CONTAINER=`, the build-time `NAME=`,
  `make rename`, `hostcreds.map.json`, `aws-profile-map.json`, `GIT_USER` and
  `GIT_USER_EMAIL`, `claude-settings`, and a bind mount of the checkout.

The module reads files and runs nothing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from acting_targets import commands, refused, unselected
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import tracked_files
from markdown_blocks import collapse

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
    found = [f"{name}:{command.line}: {command.text}" for command in unselected(_read(name))]
    assert not found, (
        f"{name} shows an acting command that names no container: PROFILE=<name>, or ALL=1 "
        "on a fleet form:\n" + "\n".join(found)
    )


@pytest.mark.parametrize("name", _documents())
def test_no_document_names_a_profile_beside_the_fleet(name: str) -> None:
    found = [f"{name}:{command.line}: {command.text}" for command in refused(_read(name))]
    assert not found, (
        f"{name} shows a command with PROFILE and ALL=1, which the target refuses:\n"
        + "\n".join(found)
    )


def test_the_documents_show_the_acting_commands_the_reader_finds() -> None:
    """A reader that found no command at all would pass on nothing."""
    carried = [name for name in _documents() if commands(_read(name))]
    assert len(carried) >= 5, f"only {carried} show an acting command; the scan may be stale"


# ---------------------------------------------------------------------------
# The forms the profile flow removed
# ---------------------------------------------------------------------------

_CHECKOUT = re.compile(
    r"\b(?:checkout|your mac|mac path|local folder|workspace folder|repository folder)\b",
    re.IGNORECASE,
)
_BIND_MOUNT = re.compile(r"\bbind[- ]?mount(?:s|ed|ing)?\b", re.IGNORECASE)

_REMOVED_FORMS: dict[str, re.Pattern[str]] = {
    "CONTAINER=": re.compile(r"(?<![A-Za-z0-9_])CONTAINER="),
    "the build-time NAME=": re.compile(r"(?<![A-Za-z0-9_])NAME="),
    "make rename": re.compile(r"\bmake\s+rename\b"),
    "hostcreds.map.json": re.compile(r"hostcreds\.map\.json"),
    "aws-profile-map.json": re.compile(r"aws-profile-map\.json"),
    "GIT_USER": re.compile(r"\bGIT_USER(?:_EMAIL)?\b"),
    "claude-settings": re.compile(r"claude-settings"),
}


_ITEM_START = re.compile(r"^\s*(?:[-*+]|\d+\.)\s")


def _statements(text: str) -> list[tuple[int, str]]:
    """Each `(line, statement)`: a paragraph, heading or list item (nested ones apart), one line."""
    statements: list[tuple[int, str]] = []
    current: list[str] = []
    first = 0

    def close() -> None:
        if current:
            statements.append((first, collapse(" ".join(current))))
            current.clear()

    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            close()
        elif _ITEM_START.match(line) or line.startswith("#"):
            close()
            first = number
            current.append(line)
        else:
            if not current:
                first = number
            current.append(line)
    close()
    return statements


def removed_forms(text: str) -> list[str]:
    """Each `line: form` of `text` that names an interface the profile flow removed."""
    findings: list[tuple[int, str]] = []
    for label, pattern in _REMOVED_FORMS.items():
        findings.extend(
            (text.count("\n", 0, match.start()) + 1, label) for match in pattern.finditer(text)
        )
    findings.extend(
        (number, "a bind mount of the checkout")
        for number, statement in _statements(text)
        if _BIND_MOUNT.search(statement) and _CHECKOUT.search(statement)
    )
    return [f"{number}: {label}" for number, label in sorted(findings)]


@pytest.mark.parametrize("label", list(_REMOVED_FORMS))
def test_the_form_scanner_finds_each_removed_form(label: str) -> None:
    examples = {
        "CONTAINER=": "make exec CONTAINER=x",
        "the build-time NAME=": "make build NAME=x",
        "make rename": "Run make rename now.",
        "hostcreds.map.json": "Edit hostcreds.map.json here.",
        "aws-profile-map.json": "Edit aws-profile-map.json here.",
        "GIT_USER": "Set GIT_USER_EMAIL in shell.env.",
        "claude-settings": "Edit claude-settings.json here.",
    }
    assert removed_forms("Line one.\n" + examples[label] + "\n") == [f"2: {label}"]


def test_the_form_scanner_finds_a_bind_mount_of_the_checkout() -> None:
    text = "Fine.\n\nThe checkout is bind-mounted\ninto the container.\n"
    assert removed_forms(text) == ["3: a bind mount of the checkout"]


@pytest.mark.parametrize(
    "text",
    [
        "A bind mount reports a driver name, as /etc/hosts does.\n",
        "Name=attachment.vpc-id,Values=x\n",
        "Rename the session with tm-session-rename.\n",
        "The PROFILE_NAME= variable and GD_PROFILES_DIR=x stay.\n",
    ],
    ids=["resource-monitor", "aws-filter", "tmux", "other-variables"],
)
def test_the_form_scanner_leaves_what_is_not_a_removed_form_alone(text: str) -> None:
    assert removed_forms(text) == []


@pytest.mark.parametrize("name", _documents())
def test_no_document_names_a_removed_form(name: str) -> None:
    found = removed_forms(_read(name))
    assert not found, f"{name} names a form the profile flow removed:\n" + "\n".join(
        f"{name}:{line}" for line in found
    )
