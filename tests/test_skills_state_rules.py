"""A skill states the rule the code decides by, and a test derives the set the rule
selects.

A skill that lists what the code decides, the detectors the doctor runs or the tools
`make test` needs, is wrong the next time the code adds one. So each skill states the
rule and names the place the code keeps it, and these tests read the code and the
Makefile, not the skill, to say what the rule selects:

- the doctor runs every generic detector whose `printable` is false, plus
  `hostcreds-value`;
- `make test` needs the tools of `TEST_PREREQUISITE_TOOLS`.

A skill that names a detector or a tool by hand fails, and so does one that names
something that is not there. Each check is a pure function, so the cases below also show
it failing on the lines the skills carried before.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

import pytest
from conftest import _makefile_text
from markdown_blocks import Record, records
from test_repo_tooling_targets import _root

_DOCTOR = ".agents/skills/gd-env-doctor/SKILL.md"
_QUALITY = ".agents/skills/gd-quality/SKILL.md"

_DOCTOR_ROW = "`shell.env`'s active configuration holds no credential-shaped value"
_QUALITY_ENTRIES = ("`test`", "A precondition check fails")

_RULE_PARTS = (
    "`gd_kit.secrets_scan.GENERIC_DETECTORS`",
    "whose `printable` is false",
    "`hostcreds-value`",
)
_DETECTOR_ID = re.compile(r"`([a-z0-9]+(?:-[a-z0-9]+)+)`")


def _entry(path: str, lead: str) -> Record:
    """The one list entry of the skill at `path` whose first line is `lead`."""
    text = (_root() / path).read_text(encoding="utf-8")
    found = [entry for entry in records(text) if entry.first == lead]
    assert len(found) == 1, f"{path} has {len(found)} entries that start with {lead!r}"
    return found[0]


def _entry_text(entry: Record) -> str:
    """Everything the entry says: its second part, or each of its labeled parts in
    order."""
    return entry.second or " ".join(entry.fields.values())


# ---------------------------------------------------------------------------
# the doctor's credential scan: every non-printable generic detector, and
# hostcreds-value
# ---------------------------------------------------------------------------


def _generic_detectors() -> Mapping[str, bool]:
    """The identifier of each generic detector, with whether it prints what it found."""
    from gd_kit import secrets_scan

    return {
        detector.identifier: detector.printable
        for detector in secrets_scan.GENERIC_DETECTORS
    }


def _source_detector_ids() -> frozenset[str]:
    """The identifiers of the detectors this repository adds to the generic ones."""
    from devcontainer_config import secrets

    detectors = secrets.source_detectors(
        shell_env_lines=("EXAMPLE=1",),
        hostcreds_values=(("EXAMPLE_NAME", "example-value"),),
    )
    return frozenset(detector.identifier for detector in detectors)


def _detector_statement_problems(
    source: str, generic: Mapping[str, bool], added: frozenset[str]
) -> list[str]:
    """What is wrong with `source`, the text that says which detectors the doctor
    runs."""
    problems = [f"does not state {part}" for part in _RULE_PARTS if part not in source]
    named = set(_DETECTOR_ID.findall(source))
    problems += [
        f"names {name}, which is not a detector"
        for name in sorted(named - set(generic) - added)
    ]
    problems += [
        f"names {name} by hand, which the rule on `printable` already decides"
        for name in sorted(named & set(generic))
    ]
    return problems


def test_the_doctor_states_which_detectors_it_runs_as_a_rule_the_code_decides() -> None:
    entry = _entry(_DOCTOR, _DOCTOR_ROW)
    assert list(entry.fields) == ["Source", "Remedy"], (
        "the finding, its source and its remedy"
    )
    source = entry.fields["Source"]

    problems = _detector_statement_problems(
        source, _generic_detectors(), _source_detector_ids()
    )

    assert problems == []


def test_the_rule_selects_a_set_of_detectors_neither_empty_nor_all_of_them() -> None:
    generic = _generic_detectors()

    credential_bearing = sorted(
        name for name, printable in generic.items() if not printable
    )

    assert credential_bearing
    assert len(credential_bearing) < len(generic)
    assert {"anthropic-key", "openrouter-key"} <= set(credential_bearing)
    assert "hostcreds-value" in _source_detector_ids()


_OLD_DOCTOR_SOURCE = (
    "restricted to seven credential-bearing detectors: the six of "
    "`gd_kit.secrets_scan.GENERIC_DETECTORS` that carry a credential "
    "(`aws-access-key-id`, `aws-secret-access-key`, `private-key-block`, "
    "`github-token`, `slack-token`, `bearer-token`) and the `hostcreds-value` detector "
    "`devcontainer_config.secrets.source_detectors` builds. The three printable "
    "detectors (`sso-portal-url`, `account-id`, `ec2-instance-id`) are excluded. "
    "`shell-env-line`, the other detector it builds, is excluded too."
)

_RULE_SOURCE = (
    "restricted to every entry of `gd_kit.secrets_scan.GENERIC_DETECTORS` whose "
    "`printable` is false, and the `hostcreds-value` detector `source_detectors` "
    "builds. `shell-env-line`, the other detector it builds, is excluded."
)


def test_the_line_the_doctor_carried_before_fails_the_check() -> None:
    problems = _detector_statement_problems(
        _OLD_DOCTOR_SOURCE, _generic_detectors(), _source_detector_ids()
    )

    assert "does not state whose `printable` is false" in problems
    assert (
        "names aws-access-key-id by hand, which the rule on `printable` already decides"
        in problems
    )
    assert (
        "names sso-portal-url by hand, which the rule on `printable` already decides"
        in problems
    )


def test_a_statement_that_names_a_detector_that_does_not_exist_fails_the_check() -> (
    None
):
    source = _RULE_SOURCE + " It also runs `anthropic-key-v2`."

    problems = _detector_statement_problems(
        source, _generic_detectors(), _source_detector_ids()
    )

    assert problems == ["names anthropic-key-v2, which is not a detector"]


def test_a_statement_of_the_rule_that_names_no_detector_by_hand_passes_the_check() -> (
    None
):
    problems = _detector_statement_problems(
        _RULE_SOURCE, _generic_detectors(), _source_detector_ids()
    )

    assert problems == []


def test_a_statement_that_leaves_out_the_hostcreds_detector_fails_the_check() -> None:
    source = _RULE_SOURCE.replace("`hostcreds-value`", "the hostcreds one")

    problems = _detector_statement_problems(
        source, _generic_detectors(), _source_detector_ids()
    )

    assert problems == ["does not state `hostcreds-value`"]


# ---------------------------------------------------------------------------
# the quality skill: the tools `make test` needs are the Makefile's, not a list
# kept here
# ---------------------------------------------------------------------------


def _prerequisite_tools() -> list[str]:
    match = re.search(
        r"^TEST_PREREQUISITE_TOOLS\s*:=\s*(.+)$", _makefile_text(), re.MULTILINE
    )
    assert match is not None, "the Makefile no longer defines TEST_PREREQUISITE_TOOLS"
    return match.group(1).split()


def _tool_statement_problems(statement: str, tools: Sequence[str]) -> list[str]:
    """What is wrong with `statement`, which says which tools `make test` needs."""
    problems = (
        []
        if "`TEST_PREREQUISITE_TOOLS`" in statement
        else ["does not name `TEST_PREREQUISITE_TOOLS`"]
    )
    problems += [f"names {tool} by hand" for tool in tools if f"`{tool}`" in statement]
    return problems


@pytest.mark.parametrize("lead", _QUALITY_ENTRIES)
def test_the_quality_skill_names_the_variable_that_lists_the_tools_and_no_tool(
    lead: str,
) -> None:
    statement = _entry_text(_entry(_QUALITY, lead))

    assert _tool_statement_problems(statement, _prerequisite_tools()) == []


_OLD_QUALITY_ROW = (
    "or its own leading prerequisite loop found `uv` or `zsh` missing. A missing host "
    "tool needs no further diagnosis."
)


def test_the_line_the_quality_skill_carried_before_fails_the_check() -> None:
    problems = _tool_statement_problems(_OLD_QUALITY_ROW, _prerequisite_tools())

    assert problems[0] == "does not name `TEST_PREREQUISITE_TOOLS`"
    assert "names uv by hand" in problems
    assert "names zsh by hand" in problems


def test_a_statement_that_names_the_variable_and_no_tool_passes_the_check() -> None:
    statement = (
        "or its own leading prerequisite loop found a tool of "
        "`TEST_PREREQUISITE_TOOLS` missing."
    )

    assert _tool_statement_problems(statement, _prerequisite_tools()) == []
