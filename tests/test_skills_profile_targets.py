"""The skills name the profile they act on and hold none of what the profile build
removed.

A container belongs to a profile, so a skill that tells a reader to run `make build`
without `PROFILE=<name>` tells them to run a command that refuses. This module reads
every `SKILL.md`, and `docs/skills.md`, which carries the roster the skills are indexed
by, and asserts two things.

- Every `make <acting target>` command names a container: `PROFILE=<name>`, or `ALL=1`
  on the fleet forms that take it. The reading of a command, and the list of acting
  targets, are `acting_targets`, which the test over the other documents shares. A test
  over `make help` keeps that list true: each target in it advertises `PROFILE=<name>`,
  and each fleet target `ALL=1`.
- No skill holds a term of `tests/data/superseded-references.txt`: an interface the
  profile build deleted. The terms are read through `superseded_terms`, which also
  proves each one finds the line it was written for and leaves its replacement alone.

Only the skills and the roster are read here. The scan of every tracked file is its own
test, `tests/test_superseded_references.py`.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from acting_targets import (
    ACTING_TARGETS,
    FLEET_TARGETS,
    _position,
    commands,
    refused,
    unselected,
)
from devcontainer_config.repo import find_root
from superseded_terms import hits_in
from test_help_snapshot import MAKE_HELP_FIXTURE, _advertised_target_rows

_SKILLS_GLOB = ".agents/skills/*/SKILL.md"
_ROSTER = "docs/skills.md"
# What `make help` says a target takes: `PROFILE=<name>`, or `PROFILE=<new>` on the
# target that makes a profile, which is still a profile argument.
_PROFILE_ARGUMENT = "PROFILE=<"
_FLEET_ARGUMENT = "ALL=1"


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _skill_files() -> list[Path]:
    """Every `SKILL.md` and the roster, the files this module reads."""
    root = _root()
    files = sorted(root.glob(_SKILLS_GLOB)) + [root / _ROSTER]
    assert len(files) > 1, f"no SKILL.md found under {root / '.agents' / 'skills'}"
    return files


def _label(path: Path) -> str:
    return path.relative_to(_root()).as_posix()


# ---------------------------------------------------------------------------
# The skills and the roster, as they stand
# ---------------------------------------------------------------------------


def test_no_skill_or_doc_runs_an_acting_target_without_profile() -> None:
    findings = [
        f"{_label(path)}:{command.line}: {command.text}"
        for path in _skill_files()
        for command in unselected(path.read_text(encoding="utf-8"))
    ]

    assert not findings, (
        f"{len(findings)} command(s) act on a container without PROFILE=<name> "
        "(or ALL=1 on a fleet form):\n" + "\n".join(findings)
    )


def test_no_skill_or_doc_names_a_profile_beside_the_fleet() -> None:
    findings = [
        f"{_label(path)}:{command.line}: {command.text}"
        for path in _skill_files()
        for command in refused(path.read_text(encoding="utf-8"))
    ]

    assert not findings, (
        "PROFILE and ALL=1 are refused together, so no command may carry both:\n"
        + "\n".join(findings)
    )


def test_no_skill_or_doc_holds_a_removed_term() -> None:
    findings = [
        f"{_label(path)}:{hit}"
        for path in _skill_files()
        for hit in hits_in(path.read_text(encoding="utf-8"))
    ]

    assert not findings, (
        f"{len(findings)} line(s) hold an interface the profile build removed:\n"
        + "\n".join(findings)
    )


def test_every_acting_target_advertises_profile_in_make_help() -> None:
    rows = _advertised_target_rows(MAKE_HELP_FIXTURE.read_text(encoding="utf-8"))
    advertised = {name: row for row, names in rows for name in names}

    missing = [target for target in ACTING_TARGETS if target not in advertised]
    without_profile = [
        target
        for target in ACTING_TARGETS
        if target in advertised and _PROFILE_ARGUMENT not in advertised[target]
    ]

    assert not missing, f"`make help` no longer advertises: {missing}"
    assert not without_profile, (
        f"`make help` does not say these take PROFILE: {without_profile}"
    )


def test_every_fleet_target_advertises_the_fleet_form_in_make_help() -> None:
    rows = _advertised_target_rows(MAKE_HELP_FIXTURE.read_text(encoding="utf-8"))
    advertised = {name: row for row, names in rows for name in names}

    without_fleet = [
        target
        for target in FLEET_TARGETS
        if target not in advertised or _FLEET_ARGUMENT not in advertised[target]
    ]

    assert not without_fleet, (
        f"`make help` does not say these take ALL=1: {without_fleet}"
    )


def test_the_fleet_targets_are_acting_targets() -> None:
    assert set(FLEET_TARGETS) <= set(ACTING_TARGETS)


@pytest.mark.parametrize("target", ["profile-init", "profile-validate", "profile-diff"])
def test_a_profile_target_is_an_acting_target_the_shared_reader_reads(
    target: str,
) -> None:
    """These three take `PROFILE=<name>` too, so the one list holds them and no file has
    its own."""
    assert target in ACTING_TARGETS

    (command,) = commands(f"`make {target} PROFILE=<name>`\n")

    assert (command.target, command.names_a_profile) == (target, True)
    assert [command.target for command in unselected(f"`make {target}`\n")] == [target]


# ---------------------------------------------------------------------------
# The reading of a command, against Markdown built here
# ---------------------------------------------------------------------------


def _md(text: str) -> str:
    return textwrap.dedent(text).strip("\n") + "\n"


@pytest.mark.parametrize("target", ACTING_TARGETS)
def test_an_acting_target_with_a_profile_names_a_container(target: str) -> None:
    text = f"Run `make {target} PROFILE=<name>` now.\n"

    found = commands(text)

    assert [(command.target, command.selects_a_container) for command in found] == [
        (target, True)
    ]
    assert unselected(text) == []


@pytest.mark.parametrize("target", ACTING_TARGETS)
def test_an_acting_target_without_a_profile_is_unselected(target: str) -> None:
    text = f"Run `make {target}` now.\n"

    assert [(command.target, command.line) for command in unselected(text)] == [
        (target, 1)
    ]


def test_a_command_is_read_up_to_the_first_word_that_is_not_a_variable() -> None:
    text = (
        "`make clean ALLOW_UNPUSHED=1 PROFILE=<name> CONFIRM=destroy` or then "
        "PROFILE=<name>.\n"
    )

    (command,) = commands(text)

    assert command.assignments == (
        ("ALLOW_UNPUSHED", "1"),
        ("PROFILE", "<name>"),
        ("CONFIRM", "destroy"),
    )
    assert command.text == "make clean ALLOW_UNPUSHED=1 PROFILE=<name> CONFIRM=destroy"


def test_a_profile_after_the_closing_backtick_is_not_part_of_the_command() -> None:
    assert [
        command.target for command in unselected("`make build` PROFILE=<name>\n")
    ] == ["build"]


def test_variables_before_make_belong_to_the_command() -> None:
    selected, unselected_one = commands(
        "`ENGINE=local PROFILE=<name> make build` and `ENGINE=local make start`\n"
    )

    assert selected.prefix == (("ENGINE", "local"), ("PROFILE", "<name>"))
    assert selected.text == "ENGINE=local PROFILE=<name> make build"
    assert selected.selects_a_container
    assert unselected_one.prefix == (("ENGINE", "local"),)
    assert not unselected_one.selects_a_container


def test_a_command_wrapped_across_lines_is_one_command() -> None:
    text = _md(
        """
        Run `make verify-container
        PROFILE=<name>` and then `make
        restart` for the rest.
        """
    )

    found = commands(text)

    assert [
        (command.target, command.names_a_profile, command.line) for command in found
    ] == [
        ("verify-container", True, 1),
        ("restart", False, 2),
    ]


def test_a_variable_on_the_next_paragraph_does_not_complete_the_command() -> None:
    text = _md(
        """
        Run `make build`.

        PROFILE=<name> goes on every target.
        """
    )

    assert [command.target for command in unselected(text)] == ["build"]


def test_each_fenced_line_is_its_own_command() -> None:
    text = _md(
        """
        ```sh
        make build
        PROFILE=<name> make start
        make stop PROFILE=<name>
        ```
        """
    )

    assert [(command.target, command.line) for command in unselected(text)] == [
        ("build", 2)
    ]


def test_a_command_in_a_nested_list_item_reports_its_own_line() -> None:
    text = _md(
        """
        - Rebuild
          - What this skill runs: `make rebuild`
          - Then: `make push-creds PROFILE=<name>`
        """
    )

    assert [(command.target, command.line) for command in unselected(text)] == [
        ("rebuild", 2)
    ]


def test_two_commands_on_one_line_are_each_located() -> None:
    text = "`make start` or `make stop PROFILE=<name>`\n"

    assert [(c.target, c.names_a_profile, c.line) for c in commands(text)] == [
        ("start", False, 1),
        ("stop", True, 1),
    ]


def test_a_longer_target_name_is_never_read_as_a_shorter_one() -> None:
    text = "`make build-no-cache PROFILE=<name>` and `make rebuild-no-cache`\n"

    assert [
        (command.target, command.names_a_profile) for command in commands(text)
    ] == [
        ("build-no-cache", True),
        ("rebuild-no-cache", False),
    ]


@pytest.mark.parametrize(
    "text",
    [
        "`make status` and `make list-containers`",
        "`make instance-init INSTANCE=<name>` and `make cert-status`",
        "`make profile-check PROFILE_FILE=<path>` and `make profile-list`",
        "`make <target>` stands for any of them",
        "the `build` target and the `rebuild-no-cache` target",
    ],
)
def test_text_that_is_not_an_acting_command_is_ignored(text: str) -> None:
    assert commands(text + "\n") == []


def test_the_words_make_and_an_acting_target_in_a_sentence_read_as_a_command() -> None:
    # The reader cannot tell English from a command, so a sentence that means the
    # English words is reworded in the skill and not excused here.
    assert [
        command.target for command in unselected("to make clean copies of it\n")
    ] == ["clean"]


@pytest.mark.parametrize("target", FLEET_TARGETS)
def test_the_fleet_form_names_a_container_on_a_fleet_target(target: str) -> None:
    text = f"`make {target} ALL=1`\n"

    (command,) = commands(text)

    assert command.names_the_fleet and command.selects_a_container
    assert unselected(text) == []


@pytest.mark.parametrize(
    "target", [t for t in ACTING_TARGETS if t not in FLEET_TARGETS]
)
def test_the_fleet_form_names_nothing_on_a_target_that_has_none(target: str) -> None:
    (command,) = commands(f"`make {target} ALL=1`\n")

    assert not command.names_the_fleet
    assert not command.selects_a_container


def test_all_with_a_value_other_than_one_is_not_the_fleet() -> None:
    (command,) = commands("`make clean ALL=0`\n")

    assert not command.selects_a_container


def test_a_profile_beside_the_fleet_is_refused() -> None:
    text = "`make clean PROFILE=<name> ALL=1`\n"

    assert [command.text for command in refused(text)] == [
        "make clean PROFILE=<name> ALL=1"
    ]
    assert refused("`make clean PROFILE=<name>` and `make clean ALL=1`\n") == []


def test_a_command_the_raw_text_does_not_hold_is_a_defect_and_not_a_skip() -> None:
    with pytest.raises(LookupError, match="make build"):
        _position("nothing here", (), "build", (), 0)
