"""`gd_kit.github_settings`: declared GitHub repository settings, verified and applied.

A JSON file declares the merge options, auto-merge, branch deletion and a list of
rulesets: one branch ruleset with its rules and required checks, and any number of tag
rulesets. `verify` reads the live settings and reports every difference; `apply` writes
them, the rulesets before auto-merge is enabled, after backing up the live repository
settings and every declared ruleset. The `gh` runner is injected, so these cases drive a
stateful fake (`tests/github_fakes.py`) that keeps a repository and its rulesets the way
the API would, records every call, and touches no network. The cases of a declaration
with a tag ruleset, driven through the command line, are in
`tests/test_github_settings_rulesets.py`.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import gd_kit
import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.github_settings import (
    GitHubSettingsError,
    Settings,
    apply,
    differences,
    load_settings,
    main,
    read_live,
    verify,
)
from gd_kit.runner import REPOSITORY_ENV_VAR, CommandError
from gitfixtures import generated_root
from github_fakes import (
    ACTIONS_APP_ID,
    APPLY_DONE,
    BRANCH_RULESET,
    LISTING,
    OWNER_NAME,
    SEE_LIVE,
    TAG_RULESET,
    FakeGitHub,
    checked,
    declared,
    differs,
    settings_of,
    write_config,
)
from refusal_support import name_too_long
from release_fakes import completed

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "GITHUB_SETTINGS_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0


def _drift(live: FakeGitHub, mutate: Callable[[FakeGitHub], None]) -> FakeGitHub:
    mutate(live)
    return live


def _check_rule(live: FakeGitHub) -> dict[str, Any]:
    (rule,) = [
        r for r in live.live_ruleset()["rules"] if r["type"] == "required_status_checks"
    ]
    parameters: dict[str, Any] = rule["parameters"]
    return parameters


# ---------------------------------------------------------------------------
# the declaration
# ---------------------------------------------------------------------------


def test_a_complete_declaration_loads_as_settings(tmp_path: Path) -> None:
    declaration = declared(tag=True)

    loaded = load_settings(write_config(generated_root(tmp_path), declaration))

    assert loaded.repository == declaration["repository"]
    assert loaded.rulesets == tuple(declaration["rulesets"])
    assert loaded.ruleset_names == (BRANCH_RULESET, TAG_RULESET)


@pytest.mark.parametrize(
    "branch_first", [True, False], ids=["branch-first", "branch-last"]
)
def test_the_branch_ruleset_is_the_one_that_targets_a_branch_wherever_it_is_listed(
    tmp_path: Path, branch_first: bool
) -> None:
    declaration = declared(tag=True)
    if not branch_first:
        declaration["rulesets"].reverse()

    loaded = load_settings(write_config(generated_root(tmp_path), declaration))

    assert loaded.branch_ruleset["name"] == BRANCH_RULESET
    assert loaded.branch_ruleset["target"] == "branch"


def test_a_missing_file_is_named(tmp_path: Path) -> None:
    with pytest.raises(GitHubSettingsError, match="cannot read"):
        load_settings(generated_root(tmp_path) / "absent.json")


def test_text_that_is_not_json_is_refused(tmp_path: Path) -> None:
    path = generated_root(tmp_path) / "github-settings.json"
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(GitHubSettingsError, match="not valid JSON"):
        load_settings(path)


def _without(path: tuple[str | int, ...]) -> Callable[[dict[str, Any]], None]:
    def mutate(declaration: dict[str, Any]) -> None:
        node: Any = declaration
        for key in path[:-1]:
            node = node[key]
        del node[path[-1]]

    return mutate


def _set(
    path: tuple[str | int, ...], value: object
) -> Callable[[dict[str, Any]], None]:
    def mutate(declaration: dict[str, Any]) -> None:
        node: Any = declaration
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value

    return mutate


def _check_entries(declaration: dict[str, Any]) -> list[dict[str, Any]]:
    (rule,) = [
        r
        for r in declaration["rulesets"][0]["rules"]
        if r["type"] == "required_status_checks"
    ]
    entries: list[dict[str, Any]] = rule["parameters"]["required_status_checks"]
    return entries


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        pytest.param(_without(("rulesets",)), "must declare exactly", id="no-rulesets"),
        pytest.param(
            _set(("extra",), 1), "must declare exactly", id="unknown-top-level-key"
        ),
        pytest.param(
            _without(("repository", "allow_auto_merge")),
            "repository.*allow_auto_merge",
            id="missing-repository-key",
        ),
        pytest.param(
            _set(("repository", "allow_forking"), True),
            "repository.*allow_forking",
            id="unknown-repository-key",
        ),
        pytest.param(
            _set(("repository", "allow_auto_merge"), "yes"),
            "allow_auto_merge.*boolean",
            id="boolean-key-holds-a-string",
        ),
        pytest.param(
            _set(("repository", "squash_merge_commit_title"), 7),
            "squash_merge_commit_title.*string",
            id="string-key-holds-a-number",
        ),
        pytest.param(
            _set(("repository",), []),
            "repository. must be an object",
            id="repository-a-list",
        ),
        pytest.param(
            _set(("rulesets", 0, "name"), ""),
            r"rulesets\[0\].*name",
            id="blank-ruleset-name",
        ),
        pytest.param(
            _without(("rulesets", 0, "name")),
            r"rulesets\[0\].*name",
            id="no-ruleset-name",
        ),
        pytest.param(
            _set(("rulesets", 0, "rules"), {}),
            r"rulesets\[0\] \('protect-default'\) 'rules'.*list",
            id="rules-not-a-list",
        ),
        pytest.param(
            _set(("rulesets", 0, "rules"), ["deletion"]),
            r"rulesets\[0\].*rule 0.*object",
            id="rule-not-an-object",
        ),
        pytest.param(
            _set(("rulesets", 0, "rules"), [{"parameters": {}}]),
            r"rulesets\[0\].*rule 0.*type",
            id="rule-without-type",
        ),
        pytest.param(
            _set(
                ("rulesets", 0, "rules"), [{"type": "deletion"}, {"type": "deletion"}]
            ),
            r"rulesets\[0\].*more than one.*deletion",
            id="duplicate-rule-type",
        ),
        pytest.param(
            _set(("rulesets", 1, "rules"), [{"type": "update"}, {"type": "update"}]),
            r"rulesets\[1\] \('release-tags'\) declares more than one rule of type "
            r"'update'",
            id="duplicate-rule-type-in-a-tag-ruleset",
        ),
        pytest.param(
            _set(("rulesets", 1, "rules"), [{"type": "update"}, "deletion"]),
            r"rulesets\[1\] \('release-tags'\) rule 1 must be an object",
            id="rule-not-an-object-in-a-tag-ruleset",
        ),
    ],
)
def test_a_declaration_with_a_wrong_shape_is_refused_naming_the_cause(
    tmp_path: Path, mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    declaration = declared(tag=True)
    mutate(declaration)
    with pytest.raises(GitHubSettingsError, match=message):
        load_settings(write_config(generated_root(tmp_path), declaration))


# What every ruleset must declare, whatever it targets, and the words the refusal uses
# when it does not. A key that is left out is as wrong as one that holds the wrong
# thing: nothing is assumed.
_ABSENT = object()
_ENFORCEMENT_CHOICE = "; it must be one of active, evaluate, disabled"
_WHAT_EVERY_RULESET_DECLARES = [
    pytest.param(
        ("enforcement",),
        _ABSENT,
        f"has no 'enforcement'{_ENFORCEMENT_CHOICE}",
        id="no-enforcement",
    ),
    pytest.param(
        ("enforcement",),
        "paused",
        f"has the enforcement 'paused'{_ENFORCEMENT_CHOICE}",
        id="an-enforcement-that-is-not-one-of-the-three",
    ),
    pytest.param(
        ("enforcement",),
        7,
        f"has the enforcement 7{_ENFORCEMENT_CHOICE}",
        id="an-enforcement-that-is-not-text",
    ),
    pytest.param(
        ("conditions",),
        _ABSENT,
        "'conditions.ref_name' must be an object",
        id="no-conditions",
    ),
    pytest.param(
        ("conditions",),
        [],
        "'conditions.ref_name' must be an object",
        id="conditions-a-list",
    ),
    pytest.param(
        ("conditions", "ref_name"),
        _ABSENT,
        "'conditions.ref_name' must be an object",
        id="no-ref-name",
    ),
    pytest.param(
        ("conditions", "ref_name"),
        [],
        "'conditions.ref_name' must be an object",
        id="ref-name-a-list",
    ),
    pytest.param(
        ("conditions", "ref_name"),
        "main",
        "'conditions.ref_name' must be an object",
        id="ref-name-text",
    ),
    pytest.param(
        ("conditions", "ref_name", "include"),
        _ABSENT,
        "'conditions.ref_name.include' must be a non-empty list of strings",
        id="no-include",
    ),
    pytest.param(
        ("conditions", "ref_name", "include"),
        [],
        "'conditions.ref_name.include' must be a non-empty list of strings",
        id="an-empty-include",
    ),
    pytest.param(
        ("conditions", "ref_name", "include"),
        "~DEFAULT_BRANCH",
        "'conditions.ref_name.include' must be a non-empty list of strings",
        id="include-text",
    ),
    pytest.param(
        ("conditions", "ref_name", "include"),
        ["~DEFAULT_BRANCH", 7],
        "'conditions.ref_name.include' must be a non-empty list of strings",
        id="include-holding-a-number",
    ),
    pytest.param(
        ("conditions", "ref_name", "include"),
        None,
        "'conditions.ref_name.include' must be a non-empty list of strings",
        id="include-null",
    ),
    pytest.param(
        ("conditions", "ref_name", "exclude"),
        _ABSENT,
        "'conditions.ref_name.exclude' must be a list of strings",
        id="no-exclude",
    ),
    pytest.param(
        ("conditions", "ref_name", "exclude"),
        "refs/heads/main",
        "'conditions.ref_name.exclude' must be a list of strings",
        id="exclude-text",
    ),
    pytest.param(
        ("conditions", "ref_name", "exclude"),
        {"refs/heads/main": True},
        "'conditions.ref_name.exclude' must be a list of strings",
        id="exclude-an-object",
    ),
    pytest.param(
        ("conditions", "ref_name", "exclude"),
        None,
        "'conditions.ref_name.exclude' must be a list of strings",
        id="exclude-null",
    ),
    pytest.param(
        ("conditions", "ref_name", "exclude"),
        [7],
        "'conditions.ref_name.exclude' must be a list of strings",
        id="exclude-holding-a-number",
    ),
    pytest.param(
        ("bypass_actors",),
        _ABSENT,
        "'bypass_actors' must be a list",
        id="no-bypass-actors",
    ),
    pytest.param(
        ("bypass_actors",),
        {},
        "'bypass_actors' must be a list",
        id="bypass-actors-an-object",
    ),
    pytest.param(
        ("bypass_actors",),
        None,
        "'bypass_actors' must be a list",
        id="bypass-actors-null",
    ),
    pytest.param(
        ("bypass_actors",),
        "none",
        "'bypass_actors' must be a list",
        id="bypass-actors-text",
    ),
]


def _in_entry(
    index: int, path: tuple[str, ...], value: object
) -> Callable[[dict[str, Any]], None]:
    """Leave `path` out of the entry at `index`, or put `value` there."""
    if value is _ABSENT:
        return _without(("rulesets", index, *path))
    return _set(("rulesets", index, *path), value)


@pytest.mark.parametrize(
    "auto_merge", [True, False], ids=["auto-merge-on", "auto-merge-off"]
)
@pytest.mark.parametrize("index", [0, 1], ids=["branch-entry", "tag-entry"])
@pytest.mark.parametrize(("path", "value", "fragment"), _WHAT_EVERY_RULESET_DECLARES)
def test_a_ruleset_that_leaves_out_or_misstates_what_every_ruleset_declares_is_refused(
    tmp_path: Path,
    auto_merge: bool,
    index: int,
    path: tuple[str, ...],
    value: object,
    fragment: str,
) -> None:
    declaration = declared(tag=True)
    declaration["repository"]["allow_auto_merge"] = auto_merge
    _in_entry(index, path, value)(declaration)
    name = declaration["rulesets"][index]["name"]
    config = write_config(generated_root(tmp_path), declaration)

    with pytest.raises(GitHubSettingsError) as exc_info:
        load_settings(config)

    message = str(exc_info.value)
    assert str(config) in message
    assert f"rulesets[{index}] ({name!r}) {fragment}" in message


@pytest.mark.parametrize("index", [0, 1], ids=["branch-entry", "tag-entry"])
@pytest.mark.parametrize(
    "surround",
    ["{} ", " {}", "\t{}", "{}\n", "  {}  "],
    ids=[
        "trailing-space",
        "leading-space",
        "leading-tab",
        "trailing-newline",
        "both-ends",
    ],
)
def test_a_ruleset_name_with_white_space_at_either_end_is_refused_naming_the_entry(
    tmp_path: Path, index: int, surround: str
) -> None:
    declaration = declared(tag=True)
    padded = surround.format(declaration["rulesets"][index]["name"])
    declaration["rulesets"][index]["name"] = padded
    config = write_config(generated_root(tmp_path), declaration)

    with pytest.raises(GitHubSettingsError) as exc_info:
        load_settings(config)

    message = str(exc_info.value)
    assert str(config) in message
    assert (
        f"rulesets[{index}] ({padded!r}) has a 'name' with leading or trailing white "
        "space"
    ) in message


@pytest.mark.parametrize("not_a_list", [{}, "lint", None, 7])
def test_the_required_checks_of_the_declaration_must_be_a_list(
    tmp_path: Path, not_a_list: object
) -> None:
    declaration = declared()
    (rule,) = [
        r
        for r in declaration["rulesets"][0]["rules"]
        if r["type"] == "required_status_checks"
    ]
    rule["parameters"]["required_status_checks"] = not_a_list

    with pytest.raises(
        GitHubSettingsError, match="required_status_checks.*must be a list"
    ):
        load_settings(write_config(generated_root(tmp_path), declaration))


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        pytest.param(
            lambda e: e[0].pop("context"), "context", id="check-without-context"
        ),
        pytest.param(
            lambda e: e[0].pop("integration_id"),
            "integration_id",
            id="check-without-integration",
        ),
        pytest.param(
            lambda e: e[0].update(integration_id="15368"),
            "integration_id.*integer",
            id="integration-id-is-text",
        ),
        pytest.param(
            lambda e: e.append(dict(e[0])), "more than once.*lint", id="duplicate-check"
        ),
    ],
)
def test_a_required_check_without_a_context_and_integration_id_is_refused(
    tmp_path: Path, mutate: Callable[[list[dict[str, Any]]], object], message: str
) -> None:
    declaration = declared()
    mutate(_check_entries(declaration))
    with pytest.raises(GitHubSettingsError, match=message) as exc_info:
        load_settings(write_config(generated_root(tmp_path), declaration))

    assert BRANCH_RULESET in str(exc_info.value)


# ---------------------------------------------------------------------------
# reading the live settings
# ---------------------------------------------------------------------------


def test_the_live_settings_are_read_through_gh_api_for_the_repository_given() -> None:
    live = FakeGitHub()

    state = read_live(live, OWNER_NAME, [BRANCH_RULESET])

    assert live.calls == [
        ["gh", "api", f"repos/{OWNER_NAME}"],
        ["gh", "api", f"repos/{OWNER_NAME}{LISTING}"],
        ["gh", "api", f"repos/{OWNER_NAME}/rulesets/7"],
    ]
    assert state.repository["allow_auto_merge"] is True
    found = state.rulesets[BRANCH_RULESET]
    assert found is not None
    assert found.ruleset_id == 7
    assert found.ruleset["name"] == BRANCH_RULESET


def test_every_ruleset_asked_for_is_read_by_its_own_id_from_one_listing() -> None:
    live = FakeGitHub(declared(tag=True))

    state = read_live(live, OWNER_NAME, [BRANCH_RULESET, TAG_RULESET])

    assert live.calls == [
        ["gh", "api", f"repos/{OWNER_NAME}"],
        ["gh", "api", f"repos/{OWNER_NAME}{LISTING}"],
        ["gh", "api", f"repos/{OWNER_NAME}/rulesets/7"],
        ["gh", "api", f"repos/{OWNER_NAME}/rulesets/8"],
    ]
    assert list(state.rulesets) == [BRANCH_RULESET, TAG_RULESET]
    tag = state.rulesets[TAG_RULESET]
    assert tag is not None and tag.ruleset_id == 8 and tag.ruleset["target"] == "tag"


def test_a_ruleset_that_does_not_exist_reads_as_none_beside_one_that_does() -> None:
    live = FakeGitHub(declared(tag=True), absent=[TAG_RULESET])

    state = read_live(live, OWNER_NAME, [BRANCH_RULESET, TAG_RULESET])

    assert state.rulesets[TAG_RULESET] is None
    assert state.rulesets[BRANCH_RULESET] is not None
    assert live.calls[-1] == ["gh", "api", f"repos/{OWNER_NAME}/rulesets/7"]


def test_without_a_repository_gh_resolves_the_placeholders_from_its_checkout() -> None:
    live = FakeGitHub()

    read_live(live, None, [BRANCH_RULESET])

    assert live.calls[0] == ["gh", "api", "repos/{owner}/{repo}"]
    assert live.calls[1][-1] == f"repos/{{owner}}/{{repo}}{LISTING}"


def test_a_repository_without_the_ruleset_reads_as_having_none() -> None:
    state = read_live(FakeGitHub(ruleset_present=False), OWNER_NAME, [BRANCH_RULESET])

    assert state.rulesets == {BRANCH_RULESET: None}


def test_two_rulesets_of_the_same_name_are_refused() -> None:
    live = FakeGitHub()
    live.rulesets[8] = {**live.rulesets[7], "id": 8}
    with pytest.raises(GitHubSettingsError, match="more than one ruleset named"):
        read_live(live, OWNER_NAME, [BRANCH_RULESET])


def test_a_failing_gh_call_names_the_command_and_its_stderr() -> None:
    with pytest.raises(CommandError, match="exited 4: GET repos/owner/name refused"):
        read_live(FakeGitHub(fail="GET repos/owner/name"), OWNER_NAME, [BRANCH_RULESET])


def test_a_missing_gh_is_named_not_left_as_a_traceback() -> None:
    with pytest.raises(CommandError, match="gh is not installed"):
        read_live(FakeGitHub(missing=True), OWNER_NAME, [BRANCH_RULESET])


@pytest.mark.parametrize(
    ("runner_output", "message"),
    [
        pytest.param("not json", "not valid JSON", id="not-json"),
        pytest.param("[1, 2]", "expected a JSON object", id="repository-is-a-list"),
    ],
)
def test_an_answer_that_is_not_the_expected_shape_is_refused(
    runner_output: str, message: str
) -> None:
    def runner(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return completed(argv, out=runner_output)

    with pytest.raises(GitHubSettingsError, match=message):
        read_live(runner, OWNER_NAME, [BRANCH_RULESET])


def test_a_ruleset_listing_that_is_not_a_list_is_refused() -> None:
    answers = iter(["{}", "{}"])

    def runner(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return completed(argv, out=next(answers))

    with pytest.raises(GitHubSettingsError, match="expected a JSON list"):
        read_live(runner, OWNER_NAME, [BRANCH_RULESET])


def test_only_a_ruleset_the_repository_itself_holds_is_considered() -> None:
    """An organization ruleset of the same name is another object; apply must not write
    to it."""
    live = FakeGitHub()
    live.rulesets[8] = {
        **live.rulesets[7],
        "id": 8,
        "source": "the-org",
        "source_type": "Organization",
        "enforcement": "evaluate",
    }

    state = read_live(live, OWNER_NAME, [BRANCH_RULESET])

    found = state.rulesets[BRANCH_RULESET]
    assert found is not None
    assert found.ruleset_id == 7
    assert found.ruleset["enforcement"] == "active"


def test_a_name_held_only_by_an_organization_ruleset_reads_as_having_none() -> None:
    live = FakeGitHub(ruleset_present=False)
    live.rulesets[8] = {
        **FakeGitHub().rulesets[7],
        "id": 8,
        "source_type": "Organization",
    }

    state = read_live(live, OWNER_NAME, [BRANCH_RULESET])

    assert state.rulesets == {BRANCH_RULESET: None}


def _full_page(live: FakeGitHub, entries: int) -> None:
    for number in range(entries):
        live.rulesets[number + 1] = {
            "name": f"other-{number}",
            "source_type": "Repository",
            "id": number + 1,
        }


def test_full_page_listing_is_refused_because_the_ruleset_might_be_beyond_it() -> None:
    live = FakeGitHub(ruleset_present=False)
    _full_page(live, 100)

    with pytest.raises(GitHubSettingsError, match="listing is full") as exc_info:
        read_live(live, OWNER_NAME, [BRANCH_RULESET])

    assert "100" in str(exc_info.value)


def test_a_full_page_is_refused_naming_every_ruleset_that_might_be_beyond_it() -> None:
    live = FakeGitHub(ruleset_present=False)
    _full_page(live, 100)

    with pytest.raises(GitHubSettingsError, match="listing is full") as exc_info:
        read_live(live, OWNER_NAME, [BRANCH_RULESET, TAG_RULESET])

    assert f"'{BRANCH_RULESET}'" in str(exc_info.value)
    assert f"'{TAG_RULESET}'" in str(exc_info.value)


def test_a_listing_one_short_of_the_page_is_read_in_full() -> None:
    live = FakeGitHub(ruleset_present=False)
    _full_page(live, 99)

    assert read_live(live, OWNER_NAME, [BRANCH_RULESET]).rulesets == {
        BRANCH_RULESET: None
    }


def _listing_runner(listing: object) -> Callable[..., subprocess.CompletedProcess[str]]:
    """A runner whose repository answer is an empty object and whose listing is
    `listing`."""
    answers = iter([json.dumps({}), json.dumps(listing)])

    def runner(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return completed(argv, out=next(answers))

    return runner


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        pytest.param(
            {"name": BRANCH_RULESET, "source_type": "Repository"},
            "'id'",
            id="listing-entry-without-id",
        ),
        pytest.param(
            {"name": BRANCH_RULESET, "id": "7", "source_type": "Repository"},
            "'id'.*integer",
            id="listing-entry-with-a-text-id",
        ),
        pytest.param(
            {"name": BRANCH_RULESET, "id": True, "source_type": "Repository"},
            "'id'.*integer",
            id="listing-entry-with-a-boolean-id",
        ),
        pytest.param(
            {"name": BRANCH_RULESET, "id": 7},
            "'source_type'",
            id="listing-entry-without-source-type",
        ),
    ],
)
def test_a_listing_entry_of_the_declared_name_without_fields_needed_is_refused_by_name(
    entry: dict[str, Any], message: str
) -> None:
    with pytest.raises(GitHubSettingsError, match=message) as exc_info:
        read_live(_listing_runner([entry]), OWNER_NAME, [BRANCH_RULESET])

    assert BRANCH_RULESET in str(exc_info.value)


@pytest.mark.parametrize("entry", ["main-protection", 7, None, ["x"]])
def test_a_listing_entry_that_is_not_an_object_is_refused(entry: object) -> None:
    with pytest.raises(GitHubSettingsError, match="not an object"):
        read_live(_listing_runner([entry]), OWNER_NAME, [BRANCH_RULESET])


def test_a_listing_entry_of_another_name_needs_none_of_the_fields() -> None:
    state = read_live(
        _listing_runner([{"name": "someone-elses"}]), OWNER_NAME, [BRANCH_RULESET]
    )

    assert state.rulesets == {BRANCH_RULESET: None}


def _live_with(mutate: Callable[[dict[str, Any]], None]) -> FakeGitHub:
    live = FakeGitHub()
    mutate(live.live_ruleset())
    return live


def _first_check(ruleset: dict[str, Any]) -> dict[str, Any]:
    (rule,) = [r for r in ruleset["rules"] if r["type"] == "required_status_checks"]
    first: dict[str, Any] = rule["parameters"]["required_status_checks"][0]
    return first


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        pytest.param(
            lambda r: r.update(rules={}), "rules.*not a list", id="rules-not-a-list"
        ),
        pytest.param(
            lambda r: r["rules"].append("deletion"),
            r"rules\[4\].*not an object",
            id="rule-text",
        ),
        pytest.param(
            lambda r: r["rules"][0].pop("type"), r"rules\[0\].*'type'", id="no-type"
        ),
        pytest.param(
            lambda r: r["rules"][0].update(type=7),
            r"rules\[0\].*'type'",
            id="type-not-text",
        ),
        pytest.param(
            lambda r: _first_check(r).pop("context"),
            r"rules\[3\].*'context'",
            id="no-context",
        ),
        pytest.param(
            lambda r: _first_check(r).update(context=None),
            r"rules\[3\].*'context'",
            id="context-not-text",
        ),
        pytest.param(
            lambda r: r["rules"][3]["parameters"]["required_status_checks"].append(
                "lint"
            ),
            r"rules\[3\].*check 2.*not an object",
            id="check-text",
        ),
    ],
)
def test_live_ruleset_missing_a_field_the_comparison_needs_is_refused_naming_the_field(
    mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    with pytest.raises(GitHubSettingsError, match=message) as exc_info:
        read_live(_live_with(mutate), OWNER_NAME, [BRANCH_RULESET])

    assert "rulesets/7" in str(exc_info.value)


def test_a_live_tag_ruleset_with_a_non_object_rule_is_refused_naming_its_id() -> None:
    live = FakeGitHub(declared(tag=True))
    live.live_ruleset(TAG_RULESET)["rules"].append("creation")

    with pytest.raises(
        GitHubSettingsError, match=r"rules\[2\].*not an object"
    ) as exc_info:
        read_live(live, OWNER_NAME, [BRANCH_RULESET, TAG_RULESET])

    assert "rulesets/8" in str(exc_info.value)


# ---------------------------------------------------------------------------
# verify: every difference is reported
# ---------------------------------------------------------------------------


def test_settings_that_match_report_no_difference_even_with_fields_the_api_adds() -> (
    None
):
    assert verify(settings_of(), FakeGitHub(), OWNER_NAME) == []


def test_every_ruleset_of_the_declaration_is_read_and_compared() -> None:
    declaration = declared(tag=True)
    live = FakeGitHub(declaration)

    assert verify(settings_of(declaration), live, OWNER_NAME) == []
    assert [call[-1] for call in live.calls] == [
        f"repos/{OWNER_NAME}",
        f"repos/{OWNER_NAME}{LISTING}",
        f"repos/{OWNER_NAME}/rulesets/7",
        f"repos/{OWNER_NAME}/rulesets/8",
    ]


def test_a_repository_setting_that_differs_is_reported_with_both_values() -> None:
    live = _drift(FakeGitHub(), lambda g: g.repository.update(allow_auto_merge=False))

    assert verify(settings_of(), live, OWNER_NAME) == [
        "repository.allow_auto_merge: live false, declared true"
    ]


def test_every_difference_is_reported_not_only_the_first() -> None:
    def drift(live: FakeGitHub) -> None:
        live.repository.update(
            allow_merge_commit=True, squash_merge_commit_title="COMMIT_OR_PR_TITLE"
        )
        live.live_ruleset()["enforcement"] = "evaluate"

    found = verify(settings_of(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found == [
        "repository.allow_merge_commit: live true, declared false",
        'repository.squash_merge_commit_title: live "COMMIT_OR_PR_TITLE", declared '
        '"PR_TITLE"',
        f'ruleset {BRANCH_RULESET}.enforcement: live "evaluate", declared "active"',
    ]


def test_repository_differences_go_first_then_each_ruleset_in_declared_order() -> None:
    declaration = declared(tag=True)
    live = FakeGitHub(declaration)
    live.repository.update(allow_merge_commit=True)
    live.live_ruleset(BRANCH_RULESET)["enforcement"] = "evaluate"
    live.live_ruleset(TAG_RULESET)["enforcement"] = "evaluate"

    found = differences(
        settings_of(declaration),
        read_live(live, OWNER_NAME, [BRANCH_RULESET, TAG_RULESET]),
    )

    assert found == [
        "repository.allow_merge_commit: live true, declared false",
        f'ruleset {BRANCH_RULESET}.enforcement: live "evaluate", declared "active"',
        f'ruleset {TAG_RULESET}.enforcement: live "evaluate", declared "active"',
    ]


def test_a_ruleset_that_does_not_exist_is_reported() -> None:
    assert verify(settings_of(), FakeGitHub(ruleset_present=False), OWNER_NAME) == [
        f"ruleset {BRANCH_RULESET}: does not exist"
    ]


def test_each_ruleset_that_does_not_exist_is_reported_by_name() -> None:
    declaration = declared(tag=True)

    found = verify(
        settings_of(declaration),
        FakeGitHub(declaration, ruleset_present=False),
        OWNER_NAME,
    )

    assert found == [
        f"ruleset {BRANCH_RULESET}: does not exist",
        f"ruleset {TAG_RULESET}: does not exist",
    ]


def test_a_required_check_that_is_not_yet_required_is_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        checks = _check_rule(live)["required_status_checks"]
        _check_rule(live)["required_status_checks"] = [
            c for c in checks if c["context"] != "test"
        ]

    found = verify(settings_of(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found == [
        f"ruleset {BRANCH_RULESET}.rules.required_status_checks.parameters."
        f"required_status_checks.test: missing live, declared "
        + json.dumps(
            {"context": "test", "integration_id": ACTIONS_APP_ID}, sort_keys=True
        )
    ]


def test_a_required_check_the_declaration_does_not_name_is_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        _check_rule(live)["required_status_checks"].append(
            {"context": "extra", "integration_id": ACTIONS_APP_ID}
        )

    (found,) = verify(settings_of(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found.startswith(
        f"ruleset {BRANCH_RULESET}.rules.required_status_checks.parameters."
        "required_status_checks.extra: not declared, live "
    )


def test_a_required_check_bound_to_another_integration_is_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        _check_rule(live)["required_status_checks"][0]["integration_id"] = 1

    (found,) = verify(settings_of(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found == (
        f"ruleset {BRANCH_RULESET}.rules.required_status_checks.parameters."
        f"required_status_checks.lint.integration_id: live 1, declared {ACTIONS_APP_ID}"
    )


def test_the_strict_policy_is_compared_like_any_other_parameter() -> None:
    def drift(live: FakeGitHub) -> None:
        _check_rule(live)["strict_required_status_checks_policy"] = True

    (found,) = verify(settings_of(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found.endswith(
        "parameters.strict_required_status_checks_policy: live true, declared false"
    )


def test_a_rule_missing_live_and_one_missing_declared_are_both_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        rules = live.live_ruleset()["rules"]
        live.live_ruleset()["rules"] = [r for r in rules if r["type"] != "deletion"] + [
            {"type": "creation"}
        ]

    found = verify(settings_of(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found == [
        f"ruleset {BRANCH_RULESET}.rules.deletion: missing live, declared {{}}",
        f"ruleset {BRANCH_RULESET}.rules.creation: not declared, live {{}}",
    ]


def test_the_order_of_rules_checks_and_merge_methods_is_not_a_difference() -> None:
    def drift(live: FakeGitHub) -> None:
        live.live_ruleset()["rules"].reverse()
        _check_rule(live)["required_status_checks"].reverse()
        (pull_request,) = [
            r for r in live.live_ruleset()["rules"] if r["type"] == "pull_request"
        ]
        pull_request["parameters"]["allowed_merge_methods"].reverse()

    assert verify(settings_of(), _drift(FakeGitHub(), drift), OWNER_NAME) == []


def test_a_merge_method_that_is_allowed_live_and_not_declared_is_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        (pull_request,) = [
            r for r in live.live_ruleset()["rules"] if r["type"] == "pull_request"
        ]
        pull_request["parameters"]["allowed_merge_methods"] = [
            "squash",
            "merge",
            "rebase",
        ]

    (found,) = verify(settings_of(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert "allowed_merge_methods: live " in found and "declared " in found


def test_a_bypass_actor_that_is_not_declared_is_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        live.live_ruleset()["bypass_actors"] = [
            {"actor_id": 5, "actor_type": "RepositoryRole"}
        ]

    (found,) = verify(settings_of(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found.startswith(f"ruleset {BRANCH_RULESET}.bypass_actors: live ")


def test_a_declared_field_the_live_ruleset_lacks_is_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        del live.live_ruleset()["conditions"]["ref_name"]["include"]

    (found,) = verify(settings_of(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found == (
        f"ruleset {BRANCH_RULESET}.conditions.ref_name.include: "
        'missing live, declared ["~DEFAULT_BRANCH"]'
    )


def test_a_live_value_that_is_not_an_object_where_one_is_declared_is_reported() -> None:
    live = FakeGitHub()
    live.live_ruleset()["conditions"] = "everything"
    state = read_live(live, OWNER_NAME, [BRANCH_RULESET])

    declared_conditions = json.dumps(
        declared()["rulesets"][0]["conditions"], sort_keys=True
    )
    assert differences(settings_of(), state) == [
        f'ruleset {BRANCH_RULESET}.conditions: live "everything", declared '
        f"{declared_conditions}"
    ]


def test_differences_compares_without_calling_gh() -> None:
    live = FakeGitHub()
    state = read_live(live, OWNER_NAME, [BRANCH_RULESET])
    calls = len(live.calls)

    assert differences(settings_of(), state) == []
    assert len(live.calls) == calls


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------


def _apply(settings: Settings, live: FakeGitHub, backup: Path) -> list[str]:
    """Apply against `live` and return each step as apply reported it, in order."""
    messages: list[str] = []
    apply(settings, live, OWNER_NAME, backup, report=messages.append)
    return messages


def _out_of_sync(**options: Any) -> FakeGitHub:
    """Live settings with auto-merge off, branches kept, and the `test` check not
    required; `options` are the ways the fake may misbehave."""
    live = FakeGitHub(**options)
    live.repository.update(allow_auto_merge=False, delete_branch_on_merge=False)
    checks = _check_rule(live)["required_status_checks"]
    _check_rule(live)["required_status_checks"] = [
        c for c in checks if c["context"] != "test"
    ]
    return live


def test_the_ruleset_is_changed_before_auto_merge_is_enabled(tmp_path: Path) -> None:
    live = _out_of_sync()

    _apply(settings_of(), live, tmp_path / "backup.json")

    assert live.writes() == [
        f"PUT repos/{OWNER_NAME}/rulesets/7",
        f"PATCH repos/{OWNER_NAME}",
    ]


def test_auto_merge_is_disabled_before_the_ruleset_is_loosened(tmp_path: Path) -> None:
    declaration = declared()
    declaration["repository"]["allow_auto_merge"] = False
    declaration["rulesets"][0]["rules"] = [{"type": "deletion"}]
    live = FakeGitHub()

    _apply(settings_of(declaration), live, tmp_path / "backup.json")

    assert live.writes() == [
        f"PATCH repos/{OWNER_NAME}",
        f"PUT repos/{OWNER_NAME}/rulesets/7",
    ]


def test_the_bodies_written_are_the_declaration_and_nothing_else(
    tmp_path: Path,
) -> None:
    live = _out_of_sync()

    _apply(settings_of(), live, tmp_path / "backup.json")

    ruleset_body, repository_body = live.bodies
    assert ruleset_body == declared()["rulesets"][0]
    assert repository_body == declared()["repository"]


def _declared_repository_keys() -> list[str]:
    return sorted(declared()["repository"])


def test_the_live_settings_are_backed_up_before_anything_is_written(
    tmp_path: Path,
) -> None:
    backup = tmp_path / "backup.json"
    live = _out_of_sync()
    live.backup = backup
    ruleset_before = copy.deepcopy(live.live_ruleset())
    repository_before = {
        key: live.repository[key] for key in _declared_repository_keys()
    }

    messages = _apply(settings_of(), live, backup)

    assert live.backup_existed_at_first_write is True
    saved = json.loads(backup.read_text(encoding="utf-8"))
    assert saved == {
        "repository": repository_before,
        "rulesets": {BRANCH_RULESET: ruleset_before},
    }
    assert (
        messages[0]
        == f"backed up the live repository settings and ruleset {BRANCH_RULESET} to "
        f"{backup}"
    )


def test_the_backup_holds_the_live_value_of_every_declared_repository_key(
    tmp_path: Path,
) -> None:
    backup = tmp_path / "backup.json"
    live = _out_of_sync()

    _apply(settings_of(), live, backup)

    saved = json.loads(backup.read_text(encoding="utf-8"))["repository"]
    assert sorted(saved) == _declared_repository_keys()
    assert saved["allow_auto_merge"] is False
    assert saved["delete_branch_on_merge"] is False
    assert "id" not in saved and "full_name" not in saved


def test_the_backup_directory_is_created_when_it_is_missing(tmp_path: Path) -> None:
    backup = tmp_path / "nested" / "dir" / "backup.json"

    _apply(settings_of(), _out_of_sync(), backup)

    assert backup.is_file()


def test_a_backup_the_disk_refuses_to_create_stops_apply_naming_the_path(
    tmp_path: Path,
) -> None:
    """A backup whose name the file system refuses (one byte over `NAME_MAX`)
    is the `OSError` branch of the backup write, distinct from the two the
    suite already names: the folder was created, the write itself was
    refused. GitHub holds the live state, so nothing was changed and every
    write is still to do.
    """
    live = _out_of_sync()
    backup = tmp_path / name_too_long(tmp_path)

    with pytest.raises(GitHubSettingsError, match="cannot write the backup") as refused:
        _apply(settings_of(), live, backup)

    assert str(backup) in str(refused.value)
    assert "nothing was changed" in str(refused.value)
    assert live.writes() == []


def test_apply_reports_each_step_and_that_each_response_was_checked(
    tmp_path: Path,
) -> None:
    backup = tmp_path / "backup.json"

    messages = _apply(settings_of(), _out_of_sync(), backup)

    assert messages == [
        f"backed up the live repository settings and ruleset {BRANCH_RULESET} to "
        f"{backup}",
        f"updated ruleset {BRANCH_RULESET}",
        checked(f"ruleset {BRANCH_RULESET}"),
        "updated repository settings",
        checked("the repository settings"),
        APPLY_DONE,
    ]


def test_each_step_is_reported_as_it_completes_not_all_at_the_end(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    live = _out_of_sync()

    def recording(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        if "--method" in argv:
            events.append(f"write {argv[argv.index('--method') + 1]}")
        return live(argv, stdin)

    apply(
        settings_of(),
        recording,
        OWNER_NAME,
        tmp_path / "backup.json",
        report=lambda message: events.append(f"report {message.split(' ')[0]}"),
    )

    assert events == [
        "report backed",
        "write PUT",
        "report updated",
        "report checked",
        "write PATCH",
        "report updated",
        "report checked",
        "report done:",
    ]


def test_settings_already_in_sync_are_not_written_and_nothing_is_said_to_be_checked(
    tmp_path: Path,
) -> None:
    live = FakeGitHub()

    messages = _apply(settings_of(), live, tmp_path / "backup.json")

    assert live.writes() == []
    assert messages[-1] == "nothing differs, so nothing was written"
    assert f"updated ruleset {BRANCH_RULESET}" not in messages
    assert not any(
        "verified" in message or "checked" in message for message in messages
    )


def test_nothing_differs_is_not_said_when_something_was_written(tmp_path: Path) -> None:
    messages = _apply(settings_of(), _out_of_sync(), tmp_path / "backup.json")

    assert "nothing differs, so nothing was written" not in messages


def test_only_the_repository_settings_are_written_when_only_they_differ(
    tmp_path: Path,
) -> None:
    live = FakeGitHub()
    live.repository.update(delete_branch_on_merge=False)

    _apply(settings_of(), live, tmp_path / "backup.json")

    assert live.writes() == [f"PATCH repos/{OWNER_NAME}"]


def test_only_the_ruleset_is_written_when_only_it_differs(tmp_path: Path) -> None:
    live = FakeGitHub()
    live.live_ruleset()["enforcement"] = "evaluate"

    _apply(settings_of(), live, tmp_path / "backup.json")

    assert live.writes() == [f"PUT repos/{OWNER_NAME}/rulesets/7"]
    assert live.live_ruleset()["enforcement"] == "active"


def test_a_missing_ruleset_is_created_and_the_backup_still_holds_the_repository_values(
    tmp_path: Path,
) -> None:
    live = FakeGitHub(ruleset_present=False)
    live.repository.update(allow_auto_merge=False)
    backup = tmp_path / "backup.json"
    live.backup = backup

    messages = _apply(settings_of(), live, backup)

    assert live.writes() == [
        f"POST repos/{OWNER_NAME}/rulesets",
        f"PATCH repos/{OWNER_NAME}",
    ]
    assert live.backup_existed_at_first_write is True
    saved = json.loads(backup.read_text(encoding="utf-8"))
    assert saved["rulesets"] == {BRANCH_RULESET: None}
    assert saved["repository"]["allow_auto_merge"] is False
    assert sorted(saved["repository"]) == _declared_repository_keys()
    assert (
        f"backed up the live repository settings to {backup} "
        f"(no ruleset {BRANCH_RULESET} exists yet)"
    ) in messages
    assert f"created ruleset {BRANCH_RULESET}" in messages


def test_every_ruleset_that_does_not_exist_is_named_in_the_backup_report(
    tmp_path: Path,
) -> None:
    declaration = declared(tag=True)
    backup = tmp_path / "backup.json"

    messages = _apply(
        settings_of(declaration), FakeGitHub(declaration, ruleset_present=False), backup
    )

    assert messages[0] == (
        f"backed up the live repository settings to {backup} "
        f"(no rulesets {BRANCH_RULESET}, {TAG_RULESET} exist yet)"
    )
    assert json.loads(backup.read_text(encoding="utf-8"))["rulesets"] == {
        BRANCH_RULESET: None,
        TAG_RULESET: None,
    }


def test_the_response_to_a_ruleset_write_is_checked_before_auto_merge_is_enabled(
    tmp_path: Path,
) -> None:
    """A ruleset write whose response shows the old state must stop apply while
    auto-merge is still off."""
    backup = tmp_path / "backup.json"
    live = _out_of_sync()
    live.ignore_writes = True

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(settings_of(), live, backup)

    message = str(exc_info.value)
    assert differs(f"ruleset {BRANCH_RULESET}") in message
    assert "required_status_checks.test: missing live" in message
    assert SEE_LIVE in message
    assert f"writes already made: updated ruleset {BRANCH_RULESET}" in message
    assert str(backup) in message
    assert live.writes() == [f"PUT repos/{OWNER_NAME}/rulesets/7"]
    assert live.repository["allow_auto_merge"] is False
    assert live.reads_after_the_last_write() == []
    assert "--method" in live.calls[-1], "a read followed the response that differs"


def test_a_repository_write_whose_response_shows_the_old_state_is_an_error(
    tmp_path: Path,
) -> None:
    live = _out_of_sync()
    live.ignore_repository_writes = True

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(settings_of(), live, tmp_path / "backup.json")

    lines = str(exc_info.value).splitlines()
    assert differs("the repository settings") in lines[0]
    assert "  repository.allow_auto_merge: live false, declared true" in lines
    assert "  repository.delete_branch_on_merge: live false, declared true" in lines
    assert SEE_LIVE in lines
    assert (
        "writes already made: updated ruleset "
        f"{BRANCH_RULESET}, updated repository settings"
    ) in lines
    assert live.reads_after_the_last_write() == []
    assert "--method" in live.calls[-1], "a read followed the response that differs"


def test_the_repository_response_is_checked_before_a_ruleset_is_loosened(
    tmp_path: Path,
) -> None:
    """With auto-merge off the repository settings go first, so a write whose response
    shows the old state must stop apply before any ruleset is written."""
    declaration = declared()
    declaration["repository"]["allow_auto_merge"] = False
    declaration["rulesets"][0]["rules"] = [{"type": "deletion"}]
    live = FakeGitHub(ignore_repository_writes=True)

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(settings_of(declaration), live, tmp_path / "backup.json")

    assert live.writes() == [f"PATCH repos/{OWNER_NAME}"]
    assert differs("the repository settings") in str(exc_info.value)
    assert "repository.allow_auto_merge: live true, declared false" in str(
        exc_info.value
    )
    assert live.reads_after_the_last_write() == []
    assert "--method" in live.calls[-1], "a read followed the response that differs"


def test_a_response_that_lacks_a_declared_setting_is_a_difference_naming_it(
    tmp_path: Path,
) -> None:
    """What the response does not hold cannot be read as matching."""
    live = FakeGitHub(write_answer="{}")
    live.repository.update(delete_branch_on_merge=False)

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(settings_of(), live, tmp_path / "backup.json")

    assert "repository.delete_branch_on_merge: missing live, declared true" in str(
        exc_info.value
    )


# What a write needs the live settings to look like, and the words that say which write
# it was: the three writes `apply` sends, the repository `PATCH` and the ruleset `PUT`
# and `POST`. The words of the ruleset write are held once, here, and the f-strings
# below are built from them.
_UPDATE_RULESET = "update ruleset "
_WRITE_KINDS = [
    pytest.param("PATCH", "update repository settings", id="repository-patch"),
    pytest.param("PUT", f"{_UPDATE_RULESET}{BRANCH_RULESET}", id="ruleset-put"),
    pytest.param("POST", f"create ruleset {BRANCH_RULESET}", id="ruleset-post"),
]
_THE_WRITE = {
    "PATCH": f"PATCH repos/{OWNER_NAME}",
    "PUT": f"PUT repos/{OWNER_NAME}/rulesets/7",
    "POST": f"POST repos/{OWNER_NAME}/rulesets",
}


def _needing_only(method: str, **options: Any) -> FakeGitHub:
    """Live settings that differ in the one place the `method` write puts right."""
    if method == "POST":
        return FakeGitHub(ruleset_present=False, **options)
    live = FakeGitHub(**options)
    if method == "PATCH":
        live.repository.update(delete_branch_on_merge=False)
    else:
        live.live_ruleset()["enforcement"] = "evaluate"
    return live


@pytest.mark.parametrize(("method", "attempt"), _WRITE_KINDS)
def test_a_read_after_the_write_that_is_stale_does_not_fail_apply(
    tmp_path: Path, method: str, attempt: str
) -> None:
    """One run saw the write land and the read right after it show the old state; the
    write is judged by its own response and no read decides anything."""
    live = _needing_only(method, stale_reads=True)

    messages = _apply(settings_of(), live, tmp_path / "backup.json")

    assert live.writes() == [_THE_WRITE[method]]
    assert messages[-1] == APPLY_DONE
    assert verify(settings_of(), live, OWNER_NAME) != [], "the read was not stale"
    live.settle()
    assert verify(settings_of(), live, OWNER_NAME) == []


def test_a_stale_read_neither_repeats_nor_reorders_the_writes(tmp_path: Path) -> None:
    live = _out_of_sync(stale_reads=True)

    messages = _apply(settings_of(), live, tmp_path / "backup.json")

    assert live.writes() == [
        f"PUT repos/{OWNER_NAME}/rulesets/7",
        f"PATCH repos/{OWNER_NAME}",
    ]
    assert messages[-1] == APPLY_DONE


def test_apply_reads_the_live_settings_only_before_its_first_write(
    tmp_path: Path,
) -> None:
    live = _out_of_sync()

    _apply(settings_of(), live, tmp_path / "backup.json")

    first_write = next(at for at, call in enumerate(live.calls) if "--method" in call)
    assert first_write > 0
    assert all("--method" in call for call in live.calls[first_write:])


_UNUSABLE_RESPONSES = [
    pytest.param("", "answered no body", id="empty"),
    pytest.param(" \n", "answered no body", id="blank"),
    pytest.param("not json", "is not valid JSON", id="not-json"),
    pytest.param("[1, 2]", "expected a JSON object", id="a-list"),
    pytest.param("[" * 40 + "]" * 40, "nested too deeply", id="nested-too-deeply"),
]


@pytest.mark.parametrize(("answer", "complaint"), _UNUSABLE_RESPONSES)
@pytest.mark.parametrize(("method", "attempt"), _WRITE_KINDS)
def test_a_response_that_cannot_be_read_is_an_error_naming_the_write(
    tmp_path: Path, method: str, attempt: str, answer: str, complaint: str
) -> None:
    live = _needing_only(method, write_answer=answer)

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(settings_of(), live, tmp_path / "backup.json")

    message = str(exc_info.value)
    assert complaint in message
    assert f"gh api --method {method} " in message
    assert f"(to {attempt})" in message
    assert f"attempted, outcome unknown: {attempt}" in message
    assert SEE_LIVE in message
    assert live.writes() == [_THE_WRITE[method]]
    assert "--method" in live.calls[-1], "a read was made in place of the response"


@pytest.mark.parametrize(("method", "attempt"), _WRITE_KINDS[1:])
def test_a_ruleset_response_the_comparison_cannot_read_is_refused_naming_the_write(
    tmp_path: Path, method: str, attempt: str
) -> None:
    live = _needing_only(method, write_answer=json.dumps({"rules": {}}))

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(settings_of(), live, tmp_path / "backup.json")

    message = str(exc_info.value)
    assert "answered a ruleset whose 'rules' is not a list" in message
    assert f"gh api --method {method} " in message
    assert f"attempted, outcome unknown: {attempt}" in message
    assert SEE_LIVE in message


def test_an_unusable_ruleset_response_stops_apply_before_auto_merge_is_enabled(
    tmp_path: Path,
) -> None:
    live = _out_of_sync(write_answer="not json")

    with pytest.raises(GitHubSettingsError):
        _apply(settings_of(), live, tmp_path / "backup.json")

    assert live.writes() == [f"PUT repos/{OWNER_NAME}/rulesets/7"]
    assert live.repository["allow_auto_merge"] is False


def test_a_backup_that_cannot_be_written_stops_before_any_write(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where a directory is needed", encoding="utf-8")
    live = _out_of_sync()

    with pytest.raises(GitHubSettingsError, match="cannot write the backup"):
        _apply(settings_of(), live, blocker / "backup.json")

    assert live.writes() == []


def test_a_failing_write_names_the_command_the_writes_already_made_and_the_backup(
    tmp_path: Path,
) -> None:
    backup = tmp_path / "backup.json"
    live = _out_of_sync()
    live.fail = "PATCH"

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(settings_of(), live, backup)

    message = str(exc_info.value)
    assert "exited 4: PATCH repos/owner/name refused" in message
    assert f"writes already made: updated ruleset {BRANCH_RULESET}" in message
    assert str(backup) in message
    assert live.repository["allow_auto_merge"] is False


def test_a_failure_before_any_write_says_that_no_write_was_made(tmp_path: Path) -> None:
    backup = tmp_path / "backup.json"
    live = _out_of_sync()
    live.fail = "PUT"

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(settings_of(), live, backup)

    message = str(exc_info.value)
    assert "exited 4: PUT repos/owner/name/rulesets/7 refused" in message
    assert "writes already made: none" in message
    assert str(backup) in message
    assert f"PATCH repos/{OWNER_NAME}" not in " ".join(live.writes())


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_a_backup_path_that_already_exists_is_refused_before_anything_is_written(
    tmp_path: Path, kind: str
) -> None:
    backup = tmp_path / "backup.json"
    if kind == "file":
        backup.write_text("an earlier backup", encoding="utf-8")
    else:
        backup.mkdir()
    live = _out_of_sync()

    with pytest.raises(GitHubSettingsError, match="already exists") as exc_info:
        _apply(settings_of(), live, backup)

    assert str(backup) in str(exc_info.value)
    assert "nothing was changed" in str(exc_info.value)
    assert live.writes() == []
    if kind == "file":
        assert backup.read_text(encoding="utf-8") == "an earlier backup"


def test_a_second_apply_to_the_same_backup_path_is_refused_and_keeps_the_first_backup(
    tmp_path: Path,
) -> None:
    backup = tmp_path / "backup.json"
    _apply(settings_of(), _out_of_sync(), backup)
    first = backup.read_text(encoding="utf-8")

    with pytest.raises(GitHubSettingsError, match="already exists"):
        _apply(settings_of(), _out_of_sync(), backup)

    assert backup.read_text(encoding="utf-8") == first


@pytest.mark.parametrize(
    ("fail", "ruleset_present", "attempted"),
    [
        pytest.param(
            "PATCH", True, "update repository settings", id="repository-settings"
        ),
        pytest.param(
            "PUT", True, f"{_UPDATE_RULESET}{BRANCH_RULESET}", id="ruleset-update"
        ),
        pytest.param(
            "POST", False, f"create ruleset {BRANCH_RULESET}", id="ruleset-create"
        ),
    ],
)
def test_a_write_that_failed_is_reported_as_attempted_with_an_unknown_outcome(
    tmp_path: Path, fail: str, ruleset_present: bool, attempted: str
) -> None:
    live = FakeGitHub(ruleset_present=ruleset_present, fail=fail)
    live.repository.update(allow_auto_merge=False)
    if ruleset_present:
        _check_rule(live)["required_status_checks"] = []

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(settings_of(), live, tmp_path / "backup.json")

    message = str(exc_info.value)
    assert f"attempted, outcome unknown: {attempted}" in message
    assert "make github-verify" in message
    assert str(tmp_path / "backup.json") in message


def test_the_write_in_flight_is_named_apart_from_the_writes_already_made(
    tmp_path: Path,
) -> None:
    live = _out_of_sync()
    live.fail = "PATCH"

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(settings_of(), live, tmp_path / "backup.json")

    lines = str(exc_info.value).splitlines()
    assert f"writes already made: updated ruleset {BRANCH_RULESET}" in lines
    assert "attempted, outcome unknown: update repository settings" in lines


def test_a_failure_after_a_completed_write_names_no_attempt_with_an_unknown_outcome(
    tmp_path: Path,
) -> None:
    live = _out_of_sync()
    live.ignore_repository_writes = True

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(settings_of(), live, tmp_path / "backup.json")

    assert "outcome unknown" not in str(exc_info.value)


def test_a_failure_before_any_write_names_no_attempt(tmp_path: Path) -> None:
    live = FakeGitHub(fail="GET repos/owner/name")

    with pytest.raises(CommandError) as exc_info:
        _apply(settings_of(), live, tmp_path / "backup.json")

    assert "outcome unknown" not in str(exc_info.value)


def test_a_failed_write_is_reported_on_stderr_with_the_attempt_by_the_command_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(generated_root(tmp_path))
    live = FakeGitHub(fail="PATCH")
    live.repository.update(allow_auto_merge=False)

    code = main(
        ["apply", "--config", str(config), "--backup", str(tmp_path / "b.json")],
        env={REPOSITORY_ENV_VAR: OWNER_NAME},
        runner=live,
    )

    assert code == 2
    assert (
        "attempted, outcome unknown: update repository settings"
        in capsys.readouterr().err
    )


# ---------------------------------------------------------------------------
# auto-merge is only declared behind a branch ruleset that gates it
# ---------------------------------------------------------------------------


def _without_check_rule(declaration: dict[str, Any]) -> None:
    declaration["rulesets"][0]["rules"] = [
        rule
        for rule in declaration["rulesets"][0]["rules"]
        if rule["type"] != "required_status_checks"
    ]


def _empty_checks(declaration: dict[str, Any]) -> None:
    (rule,) = [
        r
        for r in declaration["rulesets"][0]["rules"]
        if r["type"] == "required_status_checks"
    ]
    rule["parameters"]["required_status_checks"] = []


def _exclude(value: object) -> Callable[[dict[str, Any]], None]:
    return _set(("rulesets", 0, "conditions", "ref_name", "exclude"), value)


_UNGATED_RULESETS = [
    pytest.param(
        _set(("rulesets", 0, "enforcement"), "evaluate"),
        "enforcement.*active",
        id="evaluate",
    ),
    pytest.param(
        _set(("rulesets", 0, "enforcement"), "disabled"),
        "enforcement.*active",
        id="disabled",
    ),
    pytest.param(
        _set(("rulesets", 0, "conditions", "ref_name", "include"), ["refs/heads/main"]),
        "~DEFAULT_BRANCH",
        id="a-named-branch-only",
    ),
    pytest.param(
        _exclude(["~DEFAULT_BRANCH"]), "exclude", id="default-branch-excluded"
    ),
    pytest.param(
        _exclude(["refs/heads/other", "~DEFAULT_BRANCH"]),
        "exclude",
        id="default-branch-excluded-among-others",
    ),
    pytest.param(
        _exclude(["refs/heads/main"]),
        "exclude",
        id="the-default-branch-excluded-by-its-name",
    ),
    pytest.param(
        _exclude(["refs/heads/*"]), "exclude", id="every-branch-excluded-by-a-glob"
    ),
    pytest.param(
        _exclude(["refs/heads/scratch"]), "exclude", id="some-other-branch-excluded"
    ),
    pytest.param(_without_check_rule, "required_status_checks", id="no-check-rule"),
    pytest.param(_empty_checks, "at least one", id="empty-check-list"),
]


@pytest.mark.parametrize(("mutate", "message"), _UNGATED_RULESETS)
def test_auto_merge_is_refused_behind_a_ruleset_that_would_not_gate_it(
    tmp_path: Path, mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    declaration = declared()
    mutate(declaration)

    with pytest.raises(GitHubSettingsError, match=message) as exc_info:
        load_settings(write_config(generated_root(tmp_path), declaration))

    assert "allow_auto_merge" in str(exc_info.value)
    assert BRANCH_RULESET in str(exc_info.value)


@pytest.mark.parametrize(("mutate", "message"), _UNGATED_RULESETS)
def test_the_same_ruleset_loads_when_auto_merge_is_off(
    tmp_path: Path, mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    declaration = declared()
    declaration["repository"]["allow_auto_merge"] = False
    mutate(declaration)

    loaded = load_settings(write_config(generated_root(tmp_path), declaration))

    assert loaded.branch_ruleset["name"] == BRANCH_RULESET


def test_a_ruleset_that_gates_auto_merge_is_accepted(tmp_path: Path) -> None:
    assert load_settings(write_config(generated_root(tmp_path))).repository[
        "allow_auto_merge"
    ]


def test_a_ruleset_with_an_empty_exclude_list_is_accepted(tmp_path: Path) -> None:
    declaration = declared()
    _exclude([])(declaration)

    assert load_settings(
        write_config(generated_root(tmp_path), declaration)
    ).repository["allow_auto_merge"]


def test_the_refusal_names_the_exclude_and_does_not_guess_the_default_branch(
    tmp_path: Path,
) -> None:
    declaration = declared()
    _exclude(["refs/heads/main"])(declaration)

    with pytest.raises(GitHubSettingsError) as exc_info:
        load_settings(write_config(generated_root(tmp_path), declaration))

    message = str(exc_info.value)
    assert "conditions.ref_name.exclude" in message
    assert "empty" in message


def test_a_failure_to_read_the_live_settings_changes_nothing_and_writes_no_backup(
    tmp_path: Path,
) -> None:
    backup = tmp_path / "backup.json"

    with pytest.raises(CommandError, match="exited 4: GET repos/owner/name refused"):
        _apply(settings_of(), FakeGitHub(fail="GET repos/owner/name"), backup)

    assert not backup.exists()


# ---------------------------------------------------------------------------
# the command line
# ---------------------------------------------------------------------------


def test_verify_exits_zero_and_says_so_when_the_settings_match(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(generated_root(tmp_path))

    code = main(
        ["verify", "--config", str(config), "--repo", OWNER_NAME],
        env={},
        runner=FakeGitHub(),
    )

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.strip() == "the live settings match the declaration"
    assert captured.err == ""


def test_verify_exits_one_and_prints_every_difference_when_they_drift(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(generated_root(tmp_path))

    code = main(
        ["verify", "--config", str(config), "--repo", OWNER_NAME],
        env={},
        runner=_out_of_sync(),
    )

    captured = capsys.readouterr()
    assert code == 1
    assert "repository.allow_auto_merge: live false, declared true" in captured.out
    assert (
        "repository.delete_branch_on_merge: live false, declared true" in captured.out
    )
    assert "required_status_checks.test: missing live" in captured.out
    assert (
        captured.out.splitlines()[0] == "the live settings differ from the declaration:"
    )
    assert captured.err == ""


def test_verify_exits_two_with_the_cause_on_stderr_when_gh_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(generated_root(tmp_path))

    code = main(
        ["verify", "--config", str(config), "--repo", OWNER_NAME],
        env={},
        runner=FakeGitHub(fail="GET repos/owner/name"),
    )

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "exited 4: GET repos/owner/name refused" in captured.err


def test_a_bad_declaration_exits_two_before_gh_is_called(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = generated_root(tmp_path)
    broken = declared()
    del broken["rulesets"]
    config = write_config(root, broken)
    live = FakeGitHub()

    code = main(["verify", "--config", str(config)], env={}, runner=live)

    assert code == 2
    assert "must declare exactly" in capsys.readouterr().err
    assert live.calls == []


def test_the_repository_comes_from_the_flag_then_the_environment_then_gh(
    tmp_path: Path,
) -> None:
    config = write_config(generated_root(tmp_path))
    flagged, from_env, neither = FakeGitHub(), FakeGitHub(), FakeGitHub()

    main(
        ["verify", "--config", str(config), "--repo", OWNER_NAME],
        env={REPOSITORY_ENV_VAR: "x/y"},
        runner=flagged,
    )
    main(
        ["verify", "--config", str(config)],
        env={REPOSITORY_ENV_VAR: OWNER_NAME},
        runner=from_env,
    )
    main(["verify", "--config", str(config)], env={}, runner=neither)

    assert flagged.calls[0][-1] == f"repos/{OWNER_NAME}"
    assert from_env.calls[0][-1] == f"repos/{OWNER_NAME}"
    assert neither.calls[0][-1] == "repos/{owner}/{repo}"


def test_apply_writes_the_settings_and_reports_each_step(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = generated_root(tmp_path)
    config = write_config(root)
    backup = root / "backup.json"
    live = _out_of_sync()

    code = main(
        [
            "apply",
            "--config",
            str(config),
            "--repo",
            OWNER_NAME,
            "--backup",
            str(backup),
        ],
        env={},
        runner=live,
    )

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.splitlines() == [
        f"backed up the live repository settings and ruleset {BRANCH_RULESET} to "
        f"{backup}",
        f"updated ruleset {BRANCH_RULESET}",
        checked(f"ruleset {BRANCH_RULESET}"),
        "updated repository settings",
        checked("the repository settings"),
        APPLY_DONE,
    ]
    assert captured.err == ""


def _exit_code(
    argv: Sequence[str], *, env: dict[str, str] | None, runner: FakeGitHub
) -> int:
    """The status of `main`, argparse's refusal of the command line included, which
    leaves the program through SystemExit."""
    try:
        return main(argv, env=env, runner=runner)
    except SystemExit as raised:
        return int(str(raised.code))


def _backup_variable() -> str:
    return f"BACKUP_UNDER_TEST_{uuid.uuid4().hex.upper()}"


def _apply_argv(config: Path, *backup: str) -> list[str]:
    return ["apply", "--config", str(config), "--repo", OWNER_NAME, *backup]


@pytest.mark.parametrize(
    "backup",
    [[], ["--backup", "a", "--backup-env", "B"]],
    ids=["neither-option", "both-options"],
)
def test_apply_needs_exactly_one_of_the_two_ways_to_name_the_backup_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], backup: list[str]
) -> None:
    config = write_config(generated_root(tmp_path))
    live = FakeGitHub()

    code = _exit_code(_apply_argv(config, *backup), env={"B": "x"}, runner=live)

    assert code == 2
    error = capsys.readouterr().err
    assert (
        "one of the arguments --backup --backup-env is required" in error
        if not backup
        else "argument --backup-env: not allowed with argument --backup" in error
    )
    assert live.calls == []


def test_the_backup_path_can_come_from_the_variable_the_flag_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--backup-env NAME` saves the same backup `--backup <path>` does."""
    config = write_config(generated_root(tmp_path))
    by_flag, by_variable = _out_of_sync(), _out_of_sync()
    flagged, variable, name = (
        tmp_path / "flag.json",
        tmp_path / "variable.json",
        _backup_variable(),
    )

    flag_code = _exit_code(
        _apply_argv(config, "--backup", str(flagged)), env={}, runner=by_flag
    )
    flag_out = capsys.readouterr().out
    variable_code = _exit_code(
        _apply_argv(config, "--backup-env", name),
        env={name: str(variable)},
        runner=by_variable,
    )
    variable_out = capsys.readouterr().out

    assert (flag_code, variable_code) == (0, 0)
    assert variable_out.replace(str(variable), "<backup>") == flag_out.replace(
        str(flagged), "<backup>"
    )
    assert variable.read_text(encoding="utf-8") == flagged.read_text(encoding="utf-8")
    assert by_variable.writes() == by_flag.writes() != []


@pytest.mark.parametrize(
    ("value", "state"),
    [(None, "not set"), ("", "empty"), ("   ", "empty")],
    ids=["not-set", "empty", "only-spaces"],
)
def test_a_variable_that_is_not_set_or_is_empty_is_exit_two_and_nothing_is_sent(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    value: str | None,
    state: str,
) -> None:
    config = write_config(generated_root(tmp_path))
    name = _backup_variable()
    live = FakeGitHub()

    code = _exit_code(
        _apply_argv(config, "--backup-env", name),
        env={} if value is None else {name: value},
        runner=live,
    )

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err.splitlines() == [
        f"ERROR: the environment variable {name} is {state}; it holds the path of "
        f"the backup, e.g.: make github-apply {name}=<path>",
        "The live repository settings and rulesets are saved there before anything "
        "is written.",
    ]
    assert live.calls == []


def test_a_variable_holding_shell_syntax_is_one_path_for_the_backup(
    tmp_path: Path,
) -> None:
    config = write_config(generated_root(tmp_path))
    name = _backup_variable()
    backup = tmp_path / "a b; echo \"x\" $(touch y) `z` 'q'"

    code = _exit_code(
        _apply_argv(config, "--backup-env", name),
        env={name: str(backup)},
        runner=_out_of_sync(),
    )

    assert code == 0
    assert [entry.name for entry in tmp_path.iterdir() if entry.is_file()] == [
        backup.name
    ]
    assert json.loads(backup.read_text(encoding="utf-8"))["rulesets"]


def test_a_backup_that_exists_is_refused_when_its_path_comes_from_a_variable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(generated_root(tmp_path))
    name = _backup_variable()
    backup = tmp_path / "earlier.json"
    backup.write_text("an earlier backup", encoding="utf-8")
    live = _out_of_sync()

    code = _exit_code(
        _apply_argv(config, "--backup-env", name), env={name: str(backup)}, runner=live
    )

    assert code == 2
    assert "already exists and was not overwritten" in capsys.readouterr().err
    assert backup.read_text(encoding="utf-8") == "an earlier backup"
    assert live.writes() == []


def test_the_process_environment_is_read_when_none_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = write_config(generated_root(tmp_path))
    name = _backup_variable()
    backup = tmp_path / "from-the-process.json"
    monkeypatch.setenv(name, str(backup))

    code = _exit_code(
        _apply_argv(config, "--backup-env", name), env=None, runner=_out_of_sync()
    )

    assert code == 0
    assert backup.is_file()


def test_apply_reports_a_failure_on_stderr_and_exits_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = generated_root(tmp_path)
    live = _out_of_sync()
    live.ignore_writes = True

    code = main(
        [
            "apply",
            "--config",
            str(write_config(root)),
            "--backup",
            str(root / "b.json"),
        ],
        env={},
        runner=live,
    )

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out.splitlines() == [
        f"backed up the live repository settings and ruleset {BRANCH_RULESET} "
        f"to {root / 'b.json'}",
        f"updated ruleset {BRANCH_RULESET}",
    ]
    assert differs(f"ruleset {BRANCH_RULESET}") in captured.err
    assert f"writes already made: updated ruleset {BRANCH_RULESET}" in captured.err
    assert str(root / "b.json") in captured.err


def test_a_command_is_required() -> None:
    with pytest.raises(SystemExit) as raised:
        main([], env={}, runner=FakeGitHub())
    assert raised.value.code == 2


def test_the_module_runs_as_a_command() -> None:
    """`python -m gd_kit.github_settings` is what `make github-verify` runs."""
    source = Path(gd_kit.__file__).resolve().parent.parent
    done = subprocess.run(
        [sys.executable, "-m", "gd_kit.github_settings", "verify", "--help"],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(source)},
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert done.returncode == 0, done.stderr
    assert "--config" in done.stdout and "--repo" in done.stdout
