"""Pinning tests for the `docs/devcontainer.md` provisioning-flow documentation
of the hostcreds credential-startup block, and for the facts the document
states about the auto-approval policy of the VS Code chat tools (issue #116).

`configure_shell_env` in `.devcontainer/.devcontainer.postcreate.sh`
renders that block once through `devcontainer_config.cli shell-block`
(`render_hostcreds_shell_block`) and appends it to both startup files,
aborting provisioning via `exit_with_error` on a non-zero render. This
module owns the two facts of the 'Provisioning flow (postCreate)' section
that describe that step: the step-list item for `shell.env` sourcing
(AC-DOC-001, AC-DOC-002), and the sentence above the table enumerating
every `required` step that aborts the build through `exit_with_error`
(AC-DOC-003).

Every fact-presence assertion below reads the rendered document text, the
same discipline `tests/test_docs_environment_files.py` documents, so a
future edit that drops any one of these facts fails the assertion that
names it, instead of surviving as an unnoticed drift.

The two `_function_body`-based tests do not stop at the substring
`exit_with_error` appearing anywhere in `configure_shell_env` -- that
substring is already true for the unrelated, pre-existing
`shell.env`-missing precondition, so asserting only its presence would stay
green whether or not the render call existed at all (the defect a prior
round of this task shipped: its cross-check test read `assert
"exit_with_error" in _configure_shell_env_body()` and passed against a
script that had no render step, per that round's own TDD Cycle Log showing
it as the '1 passed' case in an otherwise-red run). Instead these tests
assert the render invocation and its abort branch specifically: that
`configure_shell_env` routes its `render_hostcreds_shell_block`
call through `|| exit_with_error` on the same statement, and that
`render_hostcreds_shell_block` itself sets `PYTHONPATH` and invokes
`python3 -m devcontainer_config.cli shell-block`.

`_function_body`, `_provisioning_flow_steps` and
`_provisioning_flow_required_steps_prose` are imported from
`tests/conftest.py` rather than defined here: `tests/test_postcreate_hooks.py`
needs the identical script reader, the identical brace-depth
function-body scan, and the identical provisioning-flow doc regions, so
this module builds its row lookup and its enumeration-prose assertion on
the same shared extractors that module's own `_git_hooks_step`, `_main_body`
and required-step-count assertion use, instead of a second, divergent
implementation of each.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from conftest import (
    _function_body,
    _provisioning_flow_required_steps_prose,
    _provisioning_flow_steps,
)
from markdown_blocks import collapse

_DOCS_RELATIVE_PATH = "docs/devcontainer.md"
_DOCUMENT_TEXT = (Path(__file__).resolve().parents[1] / _DOCS_RELATIVE_PATH).read_text(
    encoding="utf-8"
)

# One case per fact the provisioning-flow row must state (AC-DOC-001,
# AC-DOC-002). Parametrized over a single tuple, rather than three
# near-identical test bodies (AC-TEST-003), so each case fails
# independently naming the missing fact.
_REQUIRED_ROW_SUBSTRINGS: tuple[tuple[str, str], ...] = (
    ("startup_block_named", "hostcreds credential-startup block"),
    (
        "pythonpath_dependency_named",
        "`python3` with `PYTHONPATH` holding the plugin scripts directory "
        "and `packages/gd-kit/src`",
    ),
    # The trailing ", required" shape, not the bare word "required": a
    # tighter needle than the word alone, which could be satisfied by an
    # unrelated occurrence anywhere in the row. `_ANCHORED_FACTS` also requires
    # it to close the row.
    ("required_marker_present", ", required"),
)

# The one fact that must close the item, not merely appear in it: the `required`
# marker is the last cell of the step, so a stray ", required" elsewhere in the
# row cannot satisfy it.
_ANCHORED_FACTS = frozenset({"required_marker_present"})


def _provisioning_flow_row() -> str:
    """The step-list item documenting `shell.env` sourcing, as `step: depends on`.

    Located by its stable item-opening prefix (`` `shell.env` sourcing ``) within
    the shared `_provisioning_flow_steps()` list, rather than a fixed line
    number, so a step inserted or removed elsewhere in the list does not move
    this assertion off its target. The item is whitespace-collapsed, since the
    document wraps it over several lines.
    """
    for step in _provisioning_flow_steps():
        if step.first.startswith("`shell.env` sourcing"):
            return f"{step.first}: {step.second}"
    raise AssertionError(
        "no 'shell.env sourcing' step found in the provisioning-flow list of "
        f"{_DOCS_RELATIVE_PATH}"
    )


@pytest.mark.parametrize(
    "fact_id,needle",
    _REQUIRED_ROW_SUBSTRINGS,
    ids=[fact_id for fact_id, _ in _REQUIRED_ROW_SUBSTRINGS],
)
def test_provisioning_flow_row_states_startup_block_fact(
    fact_id: str, needle: str
) -> None:
    row = _provisioning_flow_row()
    found = row.endswith(needle) if fact_id in _ANCHORED_FACTS else needle in row
    assert found, (
        f"provisioning-flow row is missing fact {fact_id!r}: expected {needle!r} in "
        f"{row!r}"
    )


def test_exit_with_error_enumeration_names_the_startup_block_render() -> None:
    prose = _provisioning_flow_required_steps_prose()
    assert "hostcreds startup block render" in prose, (
        f"{_DOCS_RELATIVE_PATH}'s exit_with_error enumeration does not name the "
        "hostcreds "
        "startup block render (AC-DOC-003)."
    )
    assert "worse than a container that failed to create" in prose, (
        f"{_DOCS_RELATIVE_PATH}'s exit_with_error enumeration no longer states why a "
        "non-zero "
        "render is fatal (AC-DOC-003)."
    )


def test_configure_shell_env_routes_the_render_call_through_exit_with_error() -> None:
    """AC-DOC-004 / AC-TEST-002: `configure_shell_env` actually calls the
    hostcreds block renderer, and the call's failure routes to
    `exit_with_error` on the same statement -- not merely the substring
    `exit_with_error` occurring anywhere in the function for the unrelated
    `shell.env`-missing precondition.
    """
    body = _function_body("configure_shell_env")
    pattern = re.compile(r'render_hostcreds_shell_block\)"\s*\|\|\s*exit_with_error')
    assert pattern.search(body), (
        "configure_shell_env does not route a failed render_hostcreds_shell_block "
        "call to exit_with_error; the provisioning-flow section's fatal-render "
        "contract would then describe an abort path the script does not implement "
        "(AC-DOC-004)."
    )


def test_render_hostcreds_shell_block_invokes_python3_module_with_pythonpath_set() -> (
    None
):
    """AC-DOC-002 / AC-DOC-004: the row's `python3` + `devcontainer_config`
    on `PYTHONPATH` dependency matches the actual invocation."""
    body = _function_body("render_hostcreds_shell_block")
    assert "PYTHONPATH=" in body, (
        "render_hostcreds_shell_block does not set PYTHONPATH; docs/devcontainer.md's "
        "provisioning-flow row would then document a dependency the script does not "
        "have "
        "(AC-DOC-004)."
    )
    assert "python3 -m devcontainer_config.cli shell-block" in body, (
        "render_hostcreds_shell_block does not invoke "
        "'python3 -m devcontainer_config.cli shell-block'; "
        "docs/devcontainer.md's provisioning-flow row would then document a dependency "
        "the script does not have (AC-DOC-004)."
    )


# ---------------------------------------------------------------------------
# the auto-approval policy of the chat tools (issue #116)
# ---------------------------------------------------------------------------

_AUTO_APPROVAL_HEADING = "### Auto-approval of the chat tools"
_NEXT_HEADING = "### Telemetry"

# One needle per fact the section must state. The needles are read against the
# collapsed text of the section, so a rewrap of the document cannot move a fact
# out of reach.
_AUTO_APPROVAL_FACTS: tuple[tuple[str, str], ...] = (
    (
        "policy_form_and_lookup",
        "registers it as an object that maps a tool id to a boolean, and looks a "
        "tool up as a property of the value",
    ),
    (
        "derivation_named",
        "devcontainer_config.chat_tools",
    ),
    (
        "rule_stated",
        "must always ask when it starts code running, changes files, reaches the "
        "network, or sets an agent working unattended",
    ),
    (
        "staleness_refused",
        "A key the release does not register is refused, not pruned",
    ),
    (
        "fetch_governed_by_urls",
        "chat.tools.urls.autoApprove",
    ),
    (
        "terminal_half_named",
        "chat.tools.terminal",
    ),
)


def _auto_approval_section() -> str:
    start = _DOCUMENT_TEXT.find(_AUTO_APPROVAL_HEADING)
    assert start >= 0, (
        f"{_DOCS_RELATIVE_PATH} has no {_AUTO_APPROVAL_HEADING!r} section"
    )
    end = _DOCUMENT_TEXT.find(_NEXT_HEADING, start)
    assert end > start, (
        f"{_DOCS_RELATIVE_PATH} has no {_NEXT_HEADING!r} after the auto-approval "
        "section"
    )
    return collapse(_DOCUMENT_TEXT[start:end])


@pytest.mark.parametrize(
    ("fact_id", "needle"),
    _AUTO_APPROVAL_FACTS,
    ids=[fact_id for fact_id, _ in _AUTO_APPROVAL_FACTS],
)
def test_the_auto_approval_section_states_fact(fact_id: str, needle: str) -> None:
    section = _auto_approval_section()

    assert needle in section, (
        f"the auto-approval section is missing fact {fact_id!r}: expected {needle!r}"
    )


def test_the_auto_approval_section_does_not_repeat_the_release_version() -> None:
    """The release the ids were read at is stated once, in the audit's version
    sentence, and the section extends it instead of repeating it."""
    section = _auto_approval_section()

    assert "1.151.1" not in section, (
        f"the auto-approval section repeats the release version, which the audit's "
        f"version sentence already states once in {_DOCS_RELATIVE_PATH}"
    )


def test_the_audit_version_sentence_states_where_the_policy_ids_come_from() -> None:
    assert (
        "and the ids of the auto-approval policy of the chat tools are read from "
        "that release" in collapse(_DOCUMENT_TEXT)
    ), (
        f"the audit's version sentence of {_DOCS_RELATIVE_PATH} does not state "
        "that the ids of the auto-approval policy are read from that release"
    )
