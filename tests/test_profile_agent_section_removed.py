"""A profile has no section for the agent the container dropped, and refuses one that has.

Release 1 let a profile list the providers a second coding agent in the container may call, in a
section of its own. The container no longer installs that agent (`docs/adr/0005-remove-<agent>.md`
says what was removed and why), so the section configures nothing. It is removed from the schema,
and a profile that still has one is refused, once, with a message that names the key, says it was
removed and says to delete it. The refusal does not read the section: a profile written for
release 1 holds a valid one, and a profile with a broken one is told the same single thing.

The agent's name is written in two parts here, as it is in `tests/test_agent_harness_removal.py`,
so this file is not a hit of itself. Four properties keep the section removed:

- a profile without it is valid, and one with it is refused with the one message, listed beside
  every other problem and never as an unknown key;
- nothing of it is left in the package: not the model, the renderer, the state or the exports;
- no section of a state is for it, and a push, a diff or a verification reads no toggle;
- the build names no provider variable.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest
from profile_push_support import a_container, a_mac, module, profile_of
from profile_support import (
    TEMPLATES,
    changed,
    fixture_document,
    load,
    problems_of,
    profile_module,
    write_profile,
)

# The removed agent's name, in two parts so this file does not name it.
_AGENT = "open" + "code"

# The one line the refusal adds to the problems of a profile, as `parse_profile` words it.
_REFUSAL = (
    f"profile: the key '{_AGENT}' was removed, because the container no longer installs "
    f"{_AGENT}; delete the '{_AGENT}' section from the profile"
)


def _document(*, with_section: bool) -> dict[str, Any]:
    """The fixture profile without the section, or with the one release 1 required."""
    kept = {key: value for key, value in fixture_document().items() if key != _AGENT}
    return {**kept, _AGENT: {"providers": ["zai"]}} if with_section else kept


# ---------------------------------------------------------------------------
# the schema
# ---------------------------------------------------------------------------


def test_a_profile_without_the_section_is_valid(tmp_path: Path) -> None:
    profile = load(tmp_path, _document(with_section=False))

    assert profile.name == "demo"
    assert profile.claude.provider == "anthropic-oauth"


def test_a_profile_with_the_section_is_refused_with_one_message(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, _document(with_section=True))

    assert problems == (_REFUSAL,)


def test_the_refusal_names_the_file_it_was_read_from(tmp_path: Path) -> None:
    kit = profile_module()
    path = write_profile(tmp_path, _document(with_section=True))

    with pytest.raises(kit.ProfileError) as raised:
        kit.load_profile(path)

    assert str(raised.value) == f"ERROR: {path}: {_REFUSAL}"


def test_the_refusal_is_listed_with_every_other_problem_and_once(tmp_path: Path) -> None:
    document = changed(
        _document(with_section=True),
        (("claude", "provider"), "no-such-provider"),
        (("engine",), 7),
    )

    problems = problems_of(tmp_path, document)

    assert problems.count(_REFUSAL) == 1
    assert len(problems) >= 3, f"the other problems are listed with it: {problems}"
    assert not [problem for problem in problems if "unknown key" in problem]


@pytest.mark.parametrize(
    "content",
    [{"providers": ["no-such-provider"]}, {}, [], "nonsense", None, 7],
    ids=["a bad provider", "empty", "a list", "text", "null", "a number"],
)
def test_the_content_of_the_section_is_not_read(tmp_path: Path, content: object) -> None:
    document = {**_document(with_section=False), _AGENT: content}

    assert problems_of(tmp_path, document) == (_REFUSAL,)


def test_an_unknown_key_is_reported_and_its_list_of_keys_leaves_the_removed_one_out(
    tmp_path: Path,
) -> None:
    document = {**_document(with_section=False), "no-such-key": 1}

    (problem,) = problems_of(tmp_path, document)

    assert problem.startswith("profile: unknown key 'no-such-key'; the keys are ")
    assert _AGENT not in problem


def test_the_removed_key_is_in_neither_list_of_keys() -> None:
    validate = profile_module("validate")

    assert _AGENT not in validate.TOP_LEVEL_KEYS
    assert _AGENT not in validate.OPTIONAL_TOP_LEVEL_KEYS


def test_a_key_removed_inside_a_section_is_not_refused_as_removed(tmp_path: Path) -> None:
    """Only the top level has a removed key, so one anywhere else is an unknown key."""
    document = _document(with_section=False)
    document["claude"] = {"provider": "anthropic-oauth", _AGENT: {}}

    (problem,) = problems_of(tmp_path, document)

    assert problem.startswith(f"claude: unknown key '{_AGENT}'")


# ---------------------------------------------------------------------------
# the package
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("submodule", "name"),
    [
        ("model", _AGENT.capitalize()),
        ("model", f"{_AGENT.upper()}_PROVIDERS"),
        ("", _AGENT.capitalize()),
        ("", f"render_{_AGENT}_toggles"),
        ("render_agents", f"render_{_AGENT}_toggles"),
        ("render_agents", f"{_AGENT}_toggle_name"),
        ("state", f"SECTION_{_AGENT.upper()}"),
    ],
)
def test_the_package_holds_nothing_of_the_removed_section(submodule: str, name: str) -> None:
    assert not hasattr(profile_module(submodule), name), f"gd_kit.profile still has {name}"


def test_a_profile_and_a_state_have_no_field_for_the_removed_section(tmp_path: Path) -> None:
    profile = load(tmp_path, _document(with_section=False))
    state = profile_module("state").desired_state(profile)

    assert _AGENT not in {field.name for field in dataclasses.fields(profile)}
    assert _AGENT not in {field.name for field in dataclasses.fields(state)}


def test_no_section_of_a_state_is_for_the_removed_agent() -> None:
    state = profile_module("state")

    assert _AGENT not in state.SECTIONS
    assert state.REBUILD_SECTIONS == (state.SECTION_BUNDLES, state.SECTION_TOOL)


# ---------------------------------------------------------------------------
# the container
# ---------------------------------------------------------------------------


def test_the_collector_is_given_five_words_and_no_toggle_name(tmp_path: Path) -> None:
    """The managed settings path, the prefix of the AWS exports and three variable names."""
    profile = profile_of()
    _, values = a_mac()
    container = a_container(tmp_path, values)

    module("profile_state").collect(profile, container, "{}")

    (call,) = container.calls
    assert call.argv[:3] == ("sh", "-s", "--")
    assert len(call.argv[3:]) == 5, f"the collector takes five words: {call.argv[3:]}"
    assert "shift" not in (call.stdin or "")


def test_a_container_that_sets_the_old_provider_variables_differs_in_nothing_for_them(
    tmp_path: Path,
) -> None:
    profile = profile_of()
    _, values = a_mac()
    container = a_container(
        tmp_path, values, environment={"ZAI_ENABLED": "1", "OPENROUTER_ENABLED": "1"}
    )

    state = module("profile_state").collect(profile, container, "{}")
    found = module("profile_push").diff_profile(
        profile, templates_dir=TEMPLATES, container=container
    )

    assert not hasattr(state, _AGENT)
    entries = [*found.added, *found.changed, *found.removed]
    assert [entry for entry in entries if entry.name.endswith("_ENABLED")] == []
    assert [entry for entry in entries if entry.section == _AGENT] == []
