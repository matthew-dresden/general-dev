"""`gd_kit.github_settings`: declared GitHub repository settings, verified and applied.

A JSON file declares the merge options, auto-merge, branch deletion and one branch ruleset with its
rules and required checks. `verify` reads the live settings and reports every difference; `apply`
writes them, the ruleset before auto-merge is enabled, after backing up the live ruleset. The `gh`
runner is injected, so these cases drive a stateful fake that keeps a repository and its rulesets
the way the API would, records every call, and touches no network.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import gd_kit
import pytest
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
from release_fakes import completed

ACTIONS_APP_ID = 15368
RULESET = "protect-default"
OWNER_NAME = "owner/name"
# What the listing asks for: the repository own rulesets only, at the largest page.
LISTING = "/rulesets?includes_parents=false&per_page=100"


def _declared() -> dict[str, Any]:
    """A complete declaration, in the shape of `config/github-settings.json`."""
    return {
        "repository": {
            "allow_squash_merge": True,
            "allow_merge_commit": False,
            "allow_rebase_merge": False,
            "squash_merge_commit_title": "PR_TITLE",
            "squash_merge_commit_message": "BLANK",
            "allow_auto_merge": True,
            "delete_branch_on_merge": True,
        },
        "ruleset": {
            "name": RULESET,
            "target": "branch",
            "enforcement": "active",
            "conditions": {"ref_name": {"exclude": [], "include": ["~DEFAULT_BRANCH"]}},
            "bypass_actors": [],
            "rules": [
                {"type": "deletion"},
                {"type": "non_fast_forward"},
                {
                    "type": "pull_request",
                    "parameters": {
                        "required_approving_review_count": 0,
                        "required_reviewers": [],
                        "allowed_merge_methods": ["squash", "merge"],
                    },
                },
                {
                    "type": "required_status_checks",
                    "parameters": {
                        "strict_required_status_checks_policy": False,
                        "do_not_enforce_on_create": False,
                        "required_status_checks": [
                            {"context": "lint", "integration_id": ACTIONS_APP_ID},
                            {"context": "test", "integration_id": ACTIONS_APP_ID},
                        ],
                    },
                },
            ],
        },
    }


def _write_config(root: Path, declared: dict[str, Any] | None = None) -> Path:
    path = root / "github-settings.json"
    path.write_text(json.dumps(_declared() if declared is None else declared), encoding="utf-8")
    return path


def _settings(declared: dict[str, Any] | None = None) -> Settings:
    return Settings(
        repository=(declared or _declared())["repository"],
        ruleset=(declared or _declared())["ruleset"],
    )


class FakeGitHub:
    """A stateful stand-in for `gh api`: one repository and its rulesets, every call recorded."""

    def __init__(
        self,
        declared: dict[str, Any] | None = None,
        *,
        ruleset_present: bool = True,
        fail: str | None = None,
        missing: bool = False,
        ignore_writes: bool = False,
        ignore_repository_writes: bool = False,
        backup: Path | None = None,
    ) -> None:
        declared = copy.deepcopy(_declared() if declared is None else declared)
        self.repository: dict[str, Any] = {
            **declared["repository"],
            "id": 1,
            "full_name": OWNER_NAME,
            "default_branch": "main",
        }
        self.rulesets: dict[int, dict[str, Any]] = {}
        if ruleset_present:
            self.rulesets[7] = {
                **declared["ruleset"],
                "id": 7,
                "node_id": "RRS_x",
                "source": OWNER_NAME,
                "source_type": "Repository",
                "current_user_can_bypass": "never",
                "_links": {"self": {"href": "https://example.test/x"}},
            }
        self.fail = fail
        self.missing = missing
        self.ignore_writes = ignore_writes
        self.ignore_repository_writes = ignore_repository_writes
        self.backup = backup
        self.backup_existed_at_first_write: bool | None = None
        self.calls: list[list[str]] = []
        self.bodies: list[Any] = []

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        command = list(argv)
        self.calls.append(command)
        if self.missing:
            raise FileNotFoundError(command[0])
        assert command[:2] == ["gh", "api"], command
        write = "--method" in command
        method = command[command.index("--method") + 1] if write else "GET"
        path = command[command.index("--input") - 1] if write else command[-1]
        if write:
            assert command[-2:] == ["--input", "-"], command
            assert stdin is not None
            self.bodies.append(json.loads(stdin))
            if self.backup_existed_at_first_write is None and self.backup is not None:
                self.backup_existed_at_first_write = self.backup.is_file()
        if self.fail is not None and self.fail in f"{method} {path}":
            return completed(command, 4, err=f"{method} {path} refused")
        return completed(command, out=json.dumps(self._answer(method, path, stdin)))

    def _answer(self, method: str, path: str, stdin: str | None) -> Any:
        base = f"repos/{OWNER_NAME}" if f"repos/{OWNER_NAME}" in path else "repos/{owner}/{repo}"
        relative = path.removeprefix(base)
        if relative == "" and method == "GET":
            return self.repository
        if relative == "" and method == "PATCH":
            if not (self.ignore_writes or self.ignore_repository_writes):
                self.repository.update(json.loads(str(stdin)))
            return self.repository
        if relative == LISTING:
            return [
                {"id": key, "name": value["name"], "source_type": value["source_type"]}
                for key, value in self.rulesets.items()
            ]
        if relative == "/rulesets" and method == "POST":
            new_id = max([0, *self.rulesets]) + 1
            if not self.ignore_writes:
                self.rulesets[new_id] = {
                    **json.loads(str(stdin)),
                    "id": new_id,
                    "source_type": "Repository",
                }
            return {"id": new_id}
        ruleset_id = int(relative.removeprefix("/rulesets/"))
        if method == "GET":
            return self.rulesets[ruleset_id]
        assert method == "PUT", (method, path)
        if not self.ignore_writes:
            self.rulesets[ruleset_id] = {**self.rulesets[ruleset_id], **json.loads(str(stdin))}
        return self.rulesets[ruleset_id]

    def writes(self) -> list[str]:
        """`METHOD path` of every write, in order."""
        return [
            f"{call[call.index('--method') + 1]} {call[call.index('--input') - 1]}"
            for call in self.calls
            if "--method" in call
        ]

    def live_ruleset(self) -> dict[str, Any]:
        (found,) = self.rulesets.values()
        return found


def _drift(live: FakeGitHub, mutate: Callable[[FakeGitHub], None]) -> FakeGitHub:
    mutate(live)
    return live


def _check_rule(live: FakeGitHub) -> dict[str, Any]:
    (rule,) = [r for r in live.live_ruleset()["rules"] if r["type"] == "required_status_checks"]
    parameters: dict[str, Any] = rule["parameters"]
    return parameters


# ---------------------------------------------------------------------------
# the declaration
# ---------------------------------------------------------------------------


def test_a_complete_declaration_loads_as_settings(tmp_path: Path) -> None:
    loaded = load_settings(_write_config(generated_root(tmp_path)))

    assert loaded.repository == _declared()["repository"]
    assert loaded.ruleset == _declared()["ruleset"]
    assert loaded.ruleset_name == RULESET


def test_a_missing_file_is_named(tmp_path: Path) -> None:
    with pytest.raises(GitHubSettingsError, match="cannot read"):
        load_settings(generated_root(tmp_path) / "absent.json")


def test_text_that_is_not_json_is_refused(tmp_path: Path) -> None:
    path = generated_root(tmp_path) / "github-settings.json"
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(GitHubSettingsError, match="not valid JSON"):
        load_settings(path)


def _without(path: tuple[str, ...]) -> Callable[[dict[str, Any]], None]:
    def mutate(declared: dict[str, Any]) -> None:
        node = declared
        for key in path[:-1]:
            node = node[key]
        del node[path[-1]]

    return mutate


def _set(path: tuple[str, ...], value: object) -> Callable[[dict[str, Any]], None]:
    def mutate(declared: dict[str, Any]) -> None:
        node = declared
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value

    return mutate


def _check_entries(declared: dict[str, Any]) -> list[dict[str, Any]]:
    (rule,) = [r for r in declared["ruleset"]["rules"] if r["type"] == "required_status_checks"]
    entries: list[dict[str, Any]] = rule["parameters"]["required_status_checks"]
    return entries


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        pytest.param(_without(("ruleset",)), "must declare exactly", id="no-ruleset"),
        pytest.param(_set(("extra",), 1), "must declare exactly", id="unknown-top-level-key"),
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
            _set(("repository",), []), "repository. must be an object", id="repository-a-list"
        ),
        pytest.param(_set(("ruleset",), []), "ruleset. must be an object", id="ruleset-a-list"),
        pytest.param(_set(("ruleset", "name"), ""), "ruleset.*name", id="blank-ruleset-name"),
        pytest.param(_without(("ruleset", "name")), "ruleset.*name", id="no-ruleset-name"),
        pytest.param(_set(("ruleset", "rules"), {}), "rules.*list", id="rules-not-a-list"),
        pytest.param(
            _set(("ruleset", "rules"), ["deletion"]), "rule 0.*object", id="rule-not-an-object"
        ),
        pytest.param(
            _set(("ruleset", "rules"), [{"parameters": {}}]), "rule 0.*type", id="rule-without-type"
        ),
        pytest.param(
            _set(("ruleset", "rules"), [{"type": "deletion"}, {"type": "deletion"}]),
            "more than one.*deletion",
            id="duplicate-rule-type",
        ),
    ],
)
def test_a_declaration_with_a_wrong_shape_is_refused_naming_the_cause(
    tmp_path: Path, mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    declared = _declared()
    mutate(declared)
    with pytest.raises(GitHubSettingsError, match=message):
        load_settings(_write_config(generated_root(tmp_path), declared))


@pytest.mark.parametrize("not_a_list", [{}, "lint", None, 7])
def test_the_required_checks_of_the_declaration_must_be_a_list(
    tmp_path: Path, not_a_list: object
) -> None:
    declared = _declared()
    (rule,) = [r for r in declared["ruleset"]["rules"] if r["type"] == "required_status_checks"]
    rule["parameters"]["required_status_checks"] = not_a_list

    with pytest.raises(GitHubSettingsError, match="required_status_checks.*must be a list"):
        load_settings(_write_config(generated_root(tmp_path), declared))


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        pytest.param(lambda e: e[0].pop("context"), "context", id="check-without-context"),
        pytest.param(
            lambda e: e[0].pop("integration_id"), "integration_id", id="check-without-integration"
        ),
        pytest.param(
            lambda e: e[0].update(integration_id="15368"),
            "integration_id.*integer",
            id="integration-id-is-text",
        ),
        pytest.param(lambda e: e.append(dict(e[0])), "more than once.*lint", id="duplicate-check"),
    ],
)
def test_a_required_check_without_a_context_and_integration_id_is_refused(
    tmp_path: Path, mutate: Callable[[list[dict[str, Any]]], object], message: str
) -> None:
    declared = _declared()
    mutate(_check_entries(declared))
    with pytest.raises(GitHubSettingsError, match=message):
        load_settings(_write_config(generated_root(tmp_path), declared))


# ---------------------------------------------------------------------------
# reading the live settings
# ---------------------------------------------------------------------------


def test_the_live_settings_are_read_through_gh_api_for_the_repository_given() -> None:
    live = FakeGitHub()

    state = read_live(live, OWNER_NAME, RULESET)

    assert live.calls == [
        ["gh", "api", f"repos/{OWNER_NAME}"],
        ["gh", "api", f"repos/{OWNER_NAME}{LISTING}"],
        ["gh", "api", f"repos/{OWNER_NAME}/rulesets/7"],
    ]
    assert state.repository["allow_auto_merge"] is True
    assert state.ruleset_id == 7
    assert state.ruleset is not None and state.ruleset["name"] == RULESET


def test_without_a_repository_gh_resolves_the_placeholders_from_its_checkout() -> None:
    live = FakeGitHub()

    read_live(live, None, RULESET)

    assert live.calls[0] == ["gh", "api", "repos/{owner}/{repo}"]
    assert live.calls[1][-1] == f"repos/{{owner}}/{{repo}}{LISTING}"


def test_a_repository_without_the_ruleset_reads_as_having_none() -> None:
    state = read_live(FakeGitHub(ruleset_present=False), OWNER_NAME, RULESET)

    assert state.ruleset is None
    assert state.ruleset_id is None


def test_two_rulesets_of_the_same_name_are_refused() -> None:
    live = FakeGitHub()
    live.rulesets[8] = {**live.rulesets[7], "id": 8}
    with pytest.raises(GitHubSettingsError, match="more than one ruleset named"):
        read_live(live, OWNER_NAME, RULESET)


def test_a_failing_gh_call_names_the_command_and_its_stderr() -> None:
    with pytest.raises(CommandError, match="exited 4: GET repos/owner/name refused"):
        read_live(FakeGitHub(fail="GET repos/owner/name"), OWNER_NAME, RULESET)


def test_a_missing_gh_is_named_not_left_as_a_traceback() -> None:
    with pytest.raises(CommandError, match="gh is not installed"):
        read_live(FakeGitHub(missing=True), OWNER_NAME, RULESET)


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
    def runner(argv: Sequence[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        return completed(argv, out=runner_output)

    with pytest.raises(GitHubSettingsError, match=message):
        read_live(runner, OWNER_NAME, RULESET)


def test_a_ruleset_listing_that_is_not_a_list_is_refused() -> None:
    answers = iter(["{}", "{}"])

    def runner(argv: Sequence[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        return completed(argv, out=next(answers))

    with pytest.raises(GitHubSettingsError, match="expected a JSON list"):
        read_live(runner, OWNER_NAME, RULESET)


def test_only_a_ruleset_the_repository_itself_holds_is_considered() -> None:
    """An organization ruleset of the same name is another object; apply must not write to it."""
    live = FakeGitHub()
    live.rulesets[8] = {
        **live.rulesets[7],
        "id": 8,
        "source": "the-org",
        "source_type": "Organization",
        "enforcement": "evaluate",
    }

    state = read_live(live, OWNER_NAME, RULESET)

    assert state.ruleset_id == 7
    assert state.ruleset is not None and state.ruleset["enforcement"] == "active"


def test_a_name_held_only_by_an_organization_ruleset_reads_as_having_none() -> None:
    live = FakeGitHub(ruleset_present=False)
    live.rulesets[8] = {
        **FakeGitHub().rulesets[7],
        "id": 8,
        "source_type": "Organization",
    }

    state = read_live(live, OWNER_NAME, RULESET)

    assert state.ruleset_id is None and state.ruleset is None


def test_a_listing_that_fills_the_page_is_refused_because_the_ruleset_might_be_beyond_it() -> None:
    live = FakeGitHub(ruleset_present=False)
    for number in range(100):
        live.rulesets[number + 1] = {
            "name": f"other-{number}",
            "source_type": "Repository",
            "id": number + 1,
        }

    with pytest.raises(GitHubSettingsError, match="listing is full") as exc_info:
        read_live(live, OWNER_NAME, RULESET)

    assert "100" in str(exc_info.value)


def test_a_listing_one_short_of_the_page_is_read_in_full() -> None:
    live = FakeGitHub(ruleset_present=False)
    for number in range(99):
        live.rulesets[number + 1] = {
            "name": f"other-{number}",
            "source_type": "Repository",
            "id": number + 1,
        }

    assert read_live(live, OWNER_NAME, RULESET).ruleset is None


def _listing_runner(listing: object) -> Callable[..., subprocess.CompletedProcess[str]]:
    """A runner whose repository answer is an empty object and whose listing is `listing`."""
    answers = iter([json.dumps({}), json.dumps(listing)])

    def runner(argv: Sequence[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        return completed(argv, out=next(answers))

    return runner


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        pytest.param(
            {"name": RULESET, "source_type": "Repository"}, "'id'", id="listing-entry-without-id"
        ),
        pytest.param(
            {"name": RULESET, "id": "7", "source_type": "Repository"},
            "'id'.*integer",
            id="listing-entry-with-a-text-id",
        ),
        pytest.param(
            {"name": RULESET, "id": True, "source_type": "Repository"},
            "'id'.*integer",
            id="listing-entry-with-a-boolean-id",
        ),
        pytest.param(
            {"name": RULESET, "id": 7}, "'source_type'", id="listing-entry-without-source-type"
        ),
    ],
)
def test_a_listing_entry_of_the_declared_name_without_the_fields_needed_is_refused_by_name(
    entry: dict[str, Any], message: str
) -> None:
    with pytest.raises(GitHubSettingsError, match=message) as exc_info:
        read_live(_listing_runner([entry]), OWNER_NAME, RULESET)

    assert RULESET in str(exc_info.value)


@pytest.mark.parametrize("entry", ["main-protection", 7, None, ["x"]])
def test_a_listing_entry_that_is_not_an_object_is_refused(entry: object) -> None:
    with pytest.raises(GitHubSettingsError, match="not an object"):
        read_live(_listing_runner([entry]), OWNER_NAME, RULESET)


def test_a_listing_entry_of_another_name_needs_none_of_the_fields() -> None:
    state = read_live(_listing_runner([{"name": "someone-elses"}]), OWNER_NAME, RULESET)

    assert state.ruleset is None and state.ruleset_id is None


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
        pytest.param(lambda r: r.update(rules={}), "rules.*not a list", id="rules-not-a-list"),
        pytest.param(
            lambda r: r["rules"].append("deletion"), r"rules\[4\].*not an object", id="rule-text"
        ),
        pytest.param(lambda r: r["rules"][0].pop("type"), r"rules\[0\].*'type'", id="no-type"),
        pytest.param(
            lambda r: r["rules"][0].update(type=7), r"rules\[0\].*'type'", id="type-not-text"
        ),
        pytest.param(
            lambda r: _first_check(r).pop("context"), r"rules\[3\].*'context'", id="no-context"
        ),
        pytest.param(
            lambda r: _first_check(r).update(context=None),
            r"rules\[3\].*'context'",
            id="context-not-text",
        ),
        pytest.param(
            lambda r: r["rules"][3]["parameters"]["required_status_checks"].append("lint"),
            r"rules\[3\].*check 2.*not an object",
            id="check-text",
        ),
    ],
)
def test_a_live_ruleset_missing_a_field_the_comparison_needs_is_refused_naming_the_field(
    mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    with pytest.raises(GitHubSettingsError, match=message) as exc_info:
        read_live(_live_with(mutate), OWNER_NAME, RULESET)

    assert "rulesets/7" in str(exc_info.value)


# ---------------------------------------------------------------------------
# verify: every difference is reported
# ---------------------------------------------------------------------------


def test_settings_that_match_report_no_difference_even_with_fields_the_api_adds() -> None:
    assert verify(_settings(), FakeGitHub(), OWNER_NAME) == []


def test_a_repository_setting_that_differs_is_reported_with_both_values() -> None:
    live = _drift(FakeGitHub(), lambda g: g.repository.update(allow_auto_merge=False))

    assert verify(_settings(), live, OWNER_NAME) == [
        "repository.allow_auto_merge: live false, declared true"
    ]


def test_every_difference_is_reported_not_only_the_first() -> None:
    def drift(live: FakeGitHub) -> None:
        live.repository.update(
            allow_merge_commit=True, squash_merge_commit_title="COMMIT_OR_PR_TITLE"
        )
        live.live_ruleset()["enforcement"] = "evaluate"

    found = verify(_settings(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found == [
        "repository.allow_merge_commit: live true, declared false",
        'repository.squash_merge_commit_title: live "COMMIT_OR_PR_TITLE", declared "PR_TITLE"',
        f'ruleset {RULESET}.enforcement: live "evaluate", declared "active"',
    ]


def test_a_ruleset_that_does_not_exist_is_reported() -> None:
    assert verify(_settings(), FakeGitHub(ruleset_present=False), OWNER_NAME) == [
        f"ruleset {RULESET}: does not exist"
    ]


def test_a_required_check_that_is_not_yet_required_is_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        checks = _check_rule(live)["required_status_checks"]
        _check_rule(live)["required_status_checks"] = [c for c in checks if c["context"] != "test"]

    found = verify(_settings(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found == [
        f"ruleset {RULESET}.rules.required_status_checks.parameters.required_status_checks.test: "
        f"missing live, declared "
        + json.dumps({"context": "test", "integration_id": ACTIONS_APP_ID}, sort_keys=True)
    ]


def test_a_required_check_the_declaration_does_not_name_is_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        _check_rule(live)["required_status_checks"].append(
            {"context": "extra", "integration_id": ACTIONS_APP_ID}
        )

    (found,) = verify(_settings(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found.startswith(
        f"ruleset {RULESET}.rules.required_status_checks.parameters.required_status_checks.extra: "
        "not declared, live "
    )


def test_a_required_check_bound_to_another_integration_is_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        _check_rule(live)["required_status_checks"][0]["integration_id"] = 1

    (found,) = verify(_settings(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found == (
        f"ruleset {RULESET}.rules.required_status_checks.parameters.required_status_checks.lint"
        f".integration_id: live 1, declared {ACTIONS_APP_ID}"
    )


def test_the_strict_policy_is_compared_like_any_other_parameter() -> None:
    def drift(live: FakeGitHub) -> None:
        _check_rule(live)["strict_required_status_checks_policy"] = True

    (found,) = verify(_settings(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found.endswith(
        "parameters.strict_required_status_checks_policy: live true, declared false"
    )


def test_a_rule_the_live_ruleset_lacks_and_one_the_declaration_lacks_are_both_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        rules = live.live_ruleset()["rules"]
        live.live_ruleset()["rules"] = [r for r in rules if r["type"] != "deletion"] + [
            {"type": "creation"}
        ]

    found = verify(_settings(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found == [
        f"ruleset {RULESET}.rules.deletion: missing live, declared {{}}",
        f"ruleset {RULESET}.rules.creation: not declared, live {{}}",
    ]


def test_the_order_of_rules_checks_and_merge_methods_is_not_a_difference() -> None:
    def drift(live: FakeGitHub) -> None:
        live.live_ruleset()["rules"].reverse()
        _check_rule(live)["required_status_checks"].reverse()
        (pull_request,) = [r for r in live.live_ruleset()["rules"] if r["type"] == "pull_request"]
        pull_request["parameters"]["allowed_merge_methods"].reverse()

    assert verify(_settings(), _drift(FakeGitHub(), drift), OWNER_NAME) == []


def test_a_merge_method_that_is_allowed_live_and_not_declared_is_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        (pull_request,) = [r for r in live.live_ruleset()["rules"] if r["type"] == "pull_request"]
        pull_request["parameters"]["allowed_merge_methods"] = ["squash", "merge", "rebase"]

    (found,) = verify(_settings(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert "allowed_merge_methods: live " in found and "declared " in found


def test_a_bypass_actor_that_is_not_declared_is_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        live.live_ruleset()["bypass_actors"] = [{"actor_id": 5, "actor_type": "RepositoryRole"}]

    (found,) = verify(_settings(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found.startswith(f"ruleset {RULESET}.bypass_actors: live ")


def test_a_declared_field_the_live_ruleset_lacks_is_reported() -> None:
    def drift(live: FakeGitHub) -> None:
        del live.live_ruleset()["conditions"]["ref_name"]["include"]

    (found,) = verify(_settings(), _drift(FakeGitHub(), drift), OWNER_NAME)

    assert found == (
        f'ruleset {RULESET}.conditions.ref_name.include: missing live, declared ["~DEFAULT_BRANCH"]'
    )


def test_a_live_value_that_is_not_an_object_where_one_is_declared_is_reported() -> None:
    live = FakeGitHub()
    live.live_ruleset()["conditions"] = "everything"
    state = read_live(live, OWNER_NAME, RULESET)

    declared_conditions = json.dumps(_declared()["ruleset"]["conditions"], sort_keys=True)
    assert differences(_settings(), state) == [
        f'ruleset {RULESET}.conditions: live "everything", declared {declared_conditions}'
    ]


def test_differences_compares_without_calling_gh() -> None:
    live = FakeGitHub()
    state = read_live(live, OWNER_NAME, RULESET)
    calls = len(live.calls)

    assert differences(_settings(), state) == []
    assert len(live.calls) == calls


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------


def _apply(settings: Settings, live: FakeGitHub, backup: Path) -> list[str]:
    """Apply against `live` and return each step as apply reported it, in order."""
    messages: list[str] = []
    apply(settings, live, OWNER_NAME, backup, report=messages.append)
    return messages


def _out_of_sync() -> FakeGitHub:
    """Live settings with auto-merge off, branches kept, and the `test` check not required."""
    live = FakeGitHub()
    live.repository.update(allow_auto_merge=False, delete_branch_on_merge=False)
    checks = _check_rule(live)["required_status_checks"]
    _check_rule(live)["required_status_checks"] = [c for c in checks if c["context"] != "test"]
    return live


def test_the_ruleset_is_changed_before_auto_merge_is_enabled(tmp_path: Path) -> None:
    live = _out_of_sync()

    _apply(_settings(), live, tmp_path / "backup.json")

    assert live.writes() == [
        f"PUT repos/{OWNER_NAME}/rulesets/7",
        f"PATCH repos/{OWNER_NAME}",
    ]


def test_auto_merge_is_disabled_before_the_ruleset_is_loosened(tmp_path: Path) -> None:
    declared = _declared()
    declared["repository"]["allow_auto_merge"] = False
    declared["ruleset"]["rules"] = [{"type": "deletion"}]
    live = FakeGitHub()

    _apply(_settings(declared), live, tmp_path / "backup.json")

    assert live.writes() == [
        f"PATCH repos/{OWNER_NAME}",
        f"PUT repos/{OWNER_NAME}/rulesets/7",
    ]


def test_the_bodies_written_are_the_declaration_and_nothing_else(tmp_path: Path) -> None:
    live = _out_of_sync()

    _apply(_settings(), live, tmp_path / "backup.json")

    ruleset_body, repository_body = live.bodies
    assert ruleset_body == _declared()["ruleset"]
    assert repository_body == _declared()["repository"]


def _declared_repository_keys() -> list[str]:
    return sorted(_declared()["repository"])


def test_the_live_settings_are_backed_up_before_anything_is_written(tmp_path: Path) -> None:
    backup = tmp_path / "backup.json"
    live = _out_of_sync()
    live.backup = backup
    ruleset_before = copy.deepcopy(live.live_ruleset())
    repository_before = {key: live.repository[key] for key in _declared_repository_keys()}

    messages = _apply(_settings(), live, backup)

    assert live.backup_existed_at_first_write is True
    saved = json.loads(backup.read_text(encoding="utf-8"))
    assert saved == {"repository": repository_before, "ruleset": ruleset_before}
    assert (
        messages[0] == f"backed up the live repository settings and ruleset {RULESET} to {backup}"
    )


def test_the_backup_holds_the_live_value_of_every_declared_repository_key(tmp_path: Path) -> None:
    backup = tmp_path / "backup.json"
    live = _out_of_sync()

    _apply(_settings(), live, backup)

    saved = json.loads(backup.read_text(encoding="utf-8"))["repository"]
    assert sorted(saved) == _declared_repository_keys()
    assert saved["allow_auto_merge"] is False
    assert saved["delete_branch_on_merge"] is False
    assert "id" not in saved and "full_name" not in saved


def test_the_backup_directory_is_created_when_it_is_missing(tmp_path: Path) -> None:
    backup = tmp_path / "nested" / "dir" / "backup.json"

    _apply(_settings(), _out_of_sync(), backup)

    assert backup.is_file()


def test_apply_reports_each_step_and_that_the_result_was_verified(tmp_path: Path) -> None:
    backup = tmp_path / "backup.json"

    messages = _apply(_settings(), _out_of_sync(), backup)

    assert messages == [
        f"backed up the live repository settings and ruleset {RULESET} to {backup}",
        f"updated ruleset {RULESET}",
        f"read ruleset {RULESET} back: it matches the declaration",
        "updated repository settings",
        "verified: the live settings match the declaration",
    ]


def test_each_step_is_reported_as_it_completes_not_all_at_the_end(tmp_path: Path) -> None:
    events: list[str] = []
    live = _out_of_sync()

    def recording(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        if "--method" in argv:
            events.append(f"write {argv[argv.index('--method') + 1]}")
        return live(argv, stdin)

    apply(
        _settings(),
        recording,
        OWNER_NAME,
        tmp_path / "backup.json",
        report=lambda message: events.append(f"report {message.split(' ')[0]}"),
    )

    assert events == [
        "report backed",
        "write PUT",
        "report updated",
        "report read",
        "write PATCH",
        "report updated",
        "report verified:",
    ]


def test_settings_already_in_sync_are_not_written(tmp_path: Path) -> None:
    live = FakeGitHub()

    messages = _apply(_settings(), live, tmp_path / "backup.json")

    assert live.writes() == []
    assert messages[-1] == "verified: the live settings match the declaration"
    assert f"updated ruleset {RULESET}" not in messages


def test_only_the_repository_settings_are_written_when_only_they_differ(tmp_path: Path) -> None:
    live = FakeGitHub()
    live.repository.update(delete_branch_on_merge=False)

    _apply(_settings(), live, tmp_path / "backup.json")

    assert live.writes() == [f"PATCH repos/{OWNER_NAME}"]


def test_only_the_ruleset_is_written_when_only_it_differs(tmp_path: Path) -> None:
    live = FakeGitHub()
    live.live_ruleset()["enforcement"] = "evaluate"

    _apply(_settings(), live, tmp_path / "backup.json")

    assert live.writes() == [f"PUT repos/{OWNER_NAME}/rulesets/7"]
    assert live.live_ruleset()["enforcement"] == "active"


def test_a_missing_ruleset_is_created_and_the_backup_still_holds_the_repository_values(
    tmp_path: Path,
) -> None:
    live = FakeGitHub(ruleset_present=False)
    live.repository.update(allow_auto_merge=False)
    backup = tmp_path / "backup.json"
    live.backup = backup

    messages = _apply(_settings(), live, backup)

    assert live.writes() == [f"POST repos/{OWNER_NAME}/rulesets", f"PATCH repos/{OWNER_NAME}"]
    assert live.backup_existed_at_first_write is True
    saved = json.loads(backup.read_text(encoding="utf-8"))
    assert saved["ruleset"] is None
    assert saved["repository"]["allow_auto_merge"] is False
    assert sorted(saved["repository"]) == _declared_repository_keys()
    assert (
        f"backed up the live repository settings to {backup} (no ruleset {RULESET} exists yet)"
        in messages
    )
    assert f"created ruleset {RULESET}" in messages


def test_the_ruleset_is_read_back_and_checked_before_auto_merge_is_enabled(
    tmp_path: Path,
) -> None:
    """A ruleset write that took no effect must stop apply while auto-merge is still off."""
    live = _out_of_sync()
    live.ignore_writes = True

    with pytest.raises(GitHubSettingsError, match=f"ruleset {RULESET} still differs") as exc_info:
        _apply(_settings(), live, tmp_path / "backup.json")

    assert live.writes() == [f"PUT repos/{OWNER_NAME}/rulesets/7"]
    assert live.repository["allow_auto_merge"] is False
    assert "required_status_checks.test: missing live" in str(exc_info.value)


def test_a_repository_write_that_has_no_effect_is_an_error_not_a_success(tmp_path: Path) -> None:
    live = _out_of_sync()
    live.ignore_repository_writes = True

    with pytest.raises(GitHubSettingsError, match="still differ after apply") as exc_info:
        _apply(_settings(), live, tmp_path / "backup.json")

    assert "repository.allow_auto_merge" in str(exc_info.value)


def test_a_backup_that_cannot_be_written_stops_before_any_write(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where a directory is needed", encoding="utf-8")
    live = _out_of_sync()

    with pytest.raises(GitHubSettingsError, match="cannot write the backup"):
        _apply(_settings(), live, blocker / "backup.json")

    assert live.writes() == []


def test_a_failing_write_names_the_command_the_writes_already_made_and_the_backup(
    tmp_path: Path,
) -> None:
    backup = tmp_path / "backup.json"
    live = _out_of_sync()
    live.fail = "PATCH"

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(_settings(), live, backup)

    message = str(exc_info.value)
    assert "exited 4: PATCH repos/owner/name refused" in message
    assert f"writes already made: updated ruleset {RULESET}" in message
    assert str(backup) in message
    assert live.repository["allow_auto_merge"] is False


def test_a_failure_before_any_write_says_that_no_write_was_made(tmp_path: Path) -> None:
    backup = tmp_path / "backup.json"
    live = _out_of_sync()
    live.fail = "PUT"

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(_settings(), live, backup)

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
        _apply(_settings(), live, backup)

    assert str(backup) in str(exc_info.value)
    assert "nothing was changed" in str(exc_info.value)
    assert live.writes() == []
    if kind == "file":
        assert backup.read_text(encoding="utf-8") == "an earlier backup"


def test_a_second_apply_to_the_same_backup_path_is_refused_and_keeps_the_first_backup(
    tmp_path: Path,
) -> None:
    backup = tmp_path / "backup.json"
    _apply(_settings(), _out_of_sync(), backup)
    first = backup.read_text(encoding="utf-8")

    with pytest.raises(GitHubSettingsError, match="already exists"):
        _apply(_settings(), _out_of_sync(), backup)

    assert backup.read_text(encoding="utf-8") == first


@pytest.mark.parametrize(
    ("fail", "ruleset_present", "attempted"),
    [
        pytest.param("PATCH", True, "update repository settings", id="repository-settings"),
        pytest.param("PUT", True, f"update ruleset {RULESET}", id="ruleset-update"),
        pytest.param("POST", False, f"create ruleset {RULESET}", id="ruleset-create"),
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
        _apply(_settings(), live, tmp_path / "backup.json")

    message = str(exc_info.value)
    assert f"attempted, outcome unknown: {attempted}" in message
    assert "make github-verify" in message
    assert str(tmp_path / "backup.json") in message


def test_the_write_in_flight_is_named_apart_from_the_writes_already_made(tmp_path: Path) -> None:
    live = _out_of_sync()
    live.fail = "PATCH"

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(_settings(), live, tmp_path / "backup.json")

    lines = str(exc_info.value).splitlines()
    assert f"writes already made: updated ruleset {RULESET}" in lines
    assert "attempted, outcome unknown: update repository settings" in lines


def test_a_failure_after_a_completed_write_names_no_attempt_with_an_unknown_outcome(
    tmp_path: Path,
) -> None:
    live = _out_of_sync()
    live.ignore_repository_writes = True

    with pytest.raises(GitHubSettingsError) as exc_info:
        _apply(_settings(), live, tmp_path / "backup.json")

    assert "outcome unknown" not in str(exc_info.value)


def test_a_failure_before_any_write_names_no_attempt(tmp_path: Path) -> None:
    live = FakeGitHub(fail="GET repos/owner/name")

    with pytest.raises(CommandError) as exc_info:
        _apply(_settings(), live, tmp_path / "backup.json")

    assert "outcome unknown" not in str(exc_info.value)


def test_a_failed_write_is_reported_on_stderr_with_the_attempt_by_the_command_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(generated_root(tmp_path))
    live = FakeGitHub(fail="PATCH")
    live.repository.update(allow_auto_merge=False)

    code = main(
        ["apply", "--config", str(config), "--backup", str(tmp_path / "b.json")],
        env={REPOSITORY_ENV_VAR: OWNER_NAME},
        runner=live,
    )

    assert code == 2
    assert "attempted, outcome unknown: update repository settings" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# auto-merge is only declared behind a ruleset that gates it
# ---------------------------------------------------------------------------


def _without_check_rule(declared: dict[str, Any]) -> None:
    declared["ruleset"]["rules"] = [
        rule for rule in declared["ruleset"]["rules"] if rule["type"] != "required_status_checks"
    ]


def _empty_checks(declared: dict[str, Any]) -> None:
    (rule,) = [r for r in declared["ruleset"]["rules"] if r["type"] == "required_status_checks"]
    rule["parameters"]["required_status_checks"] = []


_UNGATED_RULESETS = [
    pytest.param(
        _set(("ruleset", "enforcement"), "evaluate"), "enforcement.*active", id="evaluate"
    ),
    pytest.param(
        _set(("ruleset", "enforcement"), "disabled"), "enforcement.*active", id="disabled"
    ),
    pytest.param(_without(("ruleset", "enforcement")), "enforcement.*active", id="no-enforcement"),
    pytest.param(
        _set(("ruleset", "conditions", "ref_name", "include"), ["refs/heads/main"]),
        "~DEFAULT_BRANCH",
        id="a-named-branch-only",
    ),
    pytest.param(
        _set(("ruleset", "conditions", "ref_name", "include"), []),
        "~DEFAULT_BRANCH",
        id="no-branch-included",
    ),
    pytest.param(_without(("ruleset", "conditions")), "~DEFAULT_BRANCH", id="no-conditions"),
    pytest.param(
        _set(("ruleset", "conditions", "ref_name"), []), "~DEFAULT_BRANCH", id="ref-name-a-list"
    ),
    pytest.param(_set(("ruleset", "target"), "tag"), "target.*branch", id="a-tag-ruleset"),
    pytest.param(_set(("ruleset", "target"), "push"), "target.*branch", id="a-push-ruleset"),
    pytest.param(_without(("ruleset", "target")), "target.*branch", id="no-target"),
    pytest.param(
        _set(("ruleset", "conditions", "ref_name", "exclude"), ["~DEFAULT_BRANCH"]),
        "exclude",
        id="default-branch-excluded",
    ),
    pytest.param(
        _set(
            ("ruleset", "conditions", "ref_name", "exclude"),
            ["refs/heads/other", "~DEFAULT_BRANCH"],
        ),
        "exclude",
        id="default-branch-excluded-among-others",
    ),
    pytest.param(
        _set(("ruleset", "conditions", "ref_name", "exclude"), ["refs/heads/main"]),
        "exclude",
        id="the-default-branch-excluded-by-its-name",
    ),
    pytest.param(
        _set(("ruleset", "conditions", "ref_name", "exclude"), ["refs/heads/*"]),
        "exclude",
        id="every-branch-excluded-by-a-glob",
    ),
    pytest.param(
        _set(("ruleset", "conditions", "ref_name", "exclude"), ["refs/heads/scratch"]),
        "exclude",
        id="some-other-branch-excluded",
    ),
    pytest.param(
        _set(("ruleset", "conditions", "ref_name", "exclude"), "refs/heads/main"),
        "exclude",
        id="exclude-a-string",
    ),
    pytest.param(
        _set(("ruleset", "conditions", "ref_name", "exclude"), {"refs/heads/main": True}),
        "exclude",
        id="exclude-a-dict",
    ),
    pytest.param(
        _set(("ruleset", "conditions", "ref_name", "exclude"), None),
        "exclude",
        id="exclude-null",
    ),
    pytest.param(_without_check_rule, "required_status_checks", id="no-check-rule"),
    pytest.param(_empty_checks, "at least one", id="empty-check-list"),
]


@pytest.mark.parametrize(("mutate", "message"), _UNGATED_RULESETS)
def test_auto_merge_is_refused_behind_a_ruleset_that_would_not_gate_it(
    tmp_path: Path, mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    declared = _declared()
    mutate(declared)

    with pytest.raises(GitHubSettingsError, match=message) as exc_info:
        load_settings(_write_config(generated_root(tmp_path), declared))

    assert "allow_auto_merge" in str(exc_info.value)


@pytest.mark.parametrize(("mutate", "message"), _UNGATED_RULESETS)
def test_the_same_ruleset_loads_when_auto_merge_is_off(
    tmp_path: Path, mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    declared = _declared()
    declared["repository"]["allow_auto_merge"] = False
    mutate(declared)

    assert load_settings(_write_config(generated_root(tmp_path), declared)).ruleset_name == RULESET


def test_a_ruleset_that_gates_auto_merge_is_accepted(tmp_path: Path) -> None:
    assert load_settings(_write_config(generated_root(tmp_path))).repository["allow_auto_merge"]


def test_a_ruleset_with_an_empty_exclude_list_is_accepted(tmp_path: Path) -> None:
    declared = _declared()
    _set(("ruleset", "conditions", "ref_name", "exclude"), [])(declared)

    assert load_settings(_write_config(generated_root(tmp_path), declared)).repository[
        "allow_auto_merge"
    ]


def test_a_ruleset_that_names_no_exclude_is_accepted(tmp_path: Path) -> None:
    declared = _declared()
    _without(("ruleset", "conditions", "ref_name", "exclude"))(declared)

    assert load_settings(_write_config(generated_root(tmp_path), declared)).repository[
        "allow_auto_merge"
    ]


def test_the_refusal_names_the_exclude_and_does_not_guess_the_default_branch(
    tmp_path: Path,
) -> None:
    declared = _declared()
    _set(("ruleset", "conditions", "ref_name", "exclude"), ["refs/heads/main"])(declared)

    with pytest.raises(GitHubSettingsError) as exc_info:
        load_settings(_write_config(generated_root(tmp_path), declared))

    message = str(exc_info.value)
    assert "conditions.ref_name.exclude" in message
    assert "empty" in message


def test_a_failure_to_read_the_live_settings_changes_nothing_and_writes_no_backup(
    tmp_path: Path,
) -> None:
    backup = tmp_path / "backup.json"

    with pytest.raises(CommandError, match="exited 4: GET repos/owner/name refused"):
        _apply(_settings(), FakeGitHub(fail="GET repos/owner/name"), backup)

    assert not backup.exists()


# ---------------------------------------------------------------------------
# the command line
# ---------------------------------------------------------------------------


def test_verify_exits_zero_and_says_so_when_the_settings_match(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(generated_root(tmp_path))

    code = main(
        ["verify", "--config", str(config), "--repo", OWNER_NAME], env={}, runner=FakeGitHub()
    )

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.strip() == "the live settings match the declaration"
    assert captured.err == ""


def test_verify_exits_one_and_prints_every_difference_when_they_drift(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(generated_root(tmp_path))

    code = main(
        ["verify", "--config", str(config), "--repo", OWNER_NAME], env={}, runner=_out_of_sync()
    )

    captured = capsys.readouterr()
    assert code == 1
    assert "repository.allow_auto_merge: live false, declared true" in captured.out
    assert "repository.delete_branch_on_merge: live false, declared true" in captured.out
    assert "required_status_checks.test: missing live" in captured.out
    assert captured.out.splitlines()[0] == "the live settings differ from the declaration:"
    assert captured.err == ""


def test_verify_exits_two_with_the_cause_on_stderr_when_gh_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(generated_root(tmp_path))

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
    broken = _declared()
    del broken["ruleset"]
    config = _write_config(root, broken)
    live = FakeGitHub()

    code = main(["verify", "--config", str(config)], env={}, runner=live)

    assert code == 2
    assert "must declare exactly" in capsys.readouterr().err
    assert live.calls == []


def test_the_repository_comes_from_the_flag_then_the_environment_then_gh(
    tmp_path: Path,
) -> None:
    config = _write_config(generated_root(tmp_path))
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
    config = _write_config(root)
    backup = root / "backup.json"
    live = _out_of_sync()

    code = main(
        ["apply", "--config", str(config), "--repo", OWNER_NAME, "--backup", str(backup)],
        env={},
        runner=live,
    )

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.splitlines() == [
        f"backed up the live repository settings and ruleset {RULESET} to {backup}",
        f"updated ruleset {RULESET}",
        f"read ruleset {RULESET} back: it matches the declaration",
        "updated repository settings",
        "verified: the live settings match the declaration",
    ]
    assert captured.err == ""


def test_apply_requires_a_backup_path(tmp_path: Path) -> None:
    config = _write_config(generated_root(tmp_path))
    with pytest.raises(SystemExit) as raised:
        main(["apply", "--config", str(config)], env={}, runner=FakeGitHub())
    assert raised.value.code == 2


def test_apply_reports_a_failure_on_stderr_and_exits_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = generated_root(tmp_path)
    live = _out_of_sync()
    live.ignore_writes = True

    code = main(
        ["apply", "--config", str(_write_config(root)), "--backup", str(root / "b.json")],
        env={},
        runner=live,
    )

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out.splitlines() == [
        f"backed up the live repository settings and ruleset {RULESET} to {root / 'b.json'}",
        f"updated ruleset {RULESET}",
    ]
    assert f"ruleset {RULESET} still differs" in captured.err
    assert f"writes already made: updated ruleset {RULESET}" in captured.err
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
    )
    assert done.returncode == 0, done.stderr
    assert "--config" in done.stdout and "--repo" in done.stdout
