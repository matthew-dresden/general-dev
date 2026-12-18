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
from gd_kit import github_settings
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
from gd_kit.runner import CommandError
from gitfixtures import generated_root
from release_fakes import completed

ACTIONS_APP_ID = 15368
RULESET = "protect-default"
OWNER_NAME = "owner/name"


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
            if not self.ignore_writes:
                self.repository.update(json.loads(str(stdin)))
            return self.repository
        if relative == "/rulesets?per_page=100":
            return [{"id": key, "name": value["name"]} for key, value in self.rulesets.items()]
        if relative == "/rulesets" and method == "POST":
            new_id = max([0, *self.rulesets]) + 1
            if not self.ignore_writes:
                self.rulesets[new_id] = {**json.loads(str(stdin)), "id": new_id}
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
    return rule["parameters"]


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
    return rule["parameters"]["required_status_checks"]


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
        ["gh", "api", f"repos/{OWNER_NAME}/rulesets?per_page=100"],
        ["gh", "api", f"repos/{OWNER_NAME}/rulesets/7"],
    ]
    assert state.repository["allow_auto_merge"] is True
    assert state.ruleset_id == 7
    assert state.ruleset is not None and state.ruleset["name"] == RULESET


def test_without_a_repository_gh_resolves_the_placeholders_from_its_checkout() -> None:
    live = FakeGitHub()

    read_live(live, None, RULESET)

    assert live.calls[0] == ["gh", "api", "repos/{owner}/{repo}"]
    assert live.calls[1][-1] == "repos/{owner}/{repo}/rulesets?per_page=100"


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


def test_differences_compares_without_calling_gh() -> None:
    live = FakeGitHub()
    state = read_live(live, OWNER_NAME, RULESET)
    calls = len(live.calls)

    assert differences(_settings(), state) == []
    assert len(live.calls) == calls


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------


def _out_of_sync() -> FakeGitHub:
    """Live settings with auto-merge off, branches kept, and the `test` check not required."""
    live = FakeGitHub()
    live.repository.update(allow_auto_merge=False, delete_branch_on_merge=False)
    checks = _check_rule(live)["required_status_checks"]
    _check_rule(live)["required_status_checks"] = [c for c in checks if c["context"] != "test"]
    return live


def test_the_ruleset_is_changed_before_auto_merge_is_enabled(tmp_path: Path) -> None:
    live = _out_of_sync()

    apply(_settings(), live, OWNER_NAME, tmp_path / "backup.json")

    assert live.writes() == [
        f"PUT repos/{OWNER_NAME}/rulesets/7",
        f"PATCH repos/{OWNER_NAME}",
    ]


def test_auto_merge_is_disabled_before_the_ruleset_is_loosened(tmp_path: Path) -> None:
    declared = _declared()
    declared["repository"]["allow_auto_merge"] = False
    declared["ruleset"]["rules"] = [{"type": "deletion"}]
    live = FakeGitHub()

    apply(_settings(declared), live, OWNER_NAME, tmp_path / "backup.json")

    assert live.writes() == [
        f"PATCH repos/{OWNER_NAME}",
        f"PUT repos/{OWNER_NAME}/rulesets/7",
    ]


def test_the_bodies_written_are_the_declaration_and_nothing_else(tmp_path: Path) -> None:
    live = _out_of_sync()

    apply(_settings(), live, OWNER_NAME, tmp_path / "backup.json")

    ruleset_body, repository_body = live.bodies
    assert ruleset_body == _declared()["ruleset"]
    assert repository_body == _declared()["repository"]


def test_the_live_ruleset_is_backed_up_before_anything_is_written(tmp_path: Path) -> None:
    backup = tmp_path / "backup.json"
    live = _out_of_sync()
    live.backup = backup
    before = copy.deepcopy(live.live_ruleset())

    messages = apply(_settings(), live, OWNER_NAME, backup)

    assert live.backup_existed_at_first_write is True
    assert json.loads(backup.read_text(encoding="utf-8")) == before
    assert f"backed up ruleset {RULESET} to {backup}" in messages


def test_the_backup_directory_is_created_when_it_is_missing(tmp_path: Path) -> None:
    backup = tmp_path / "nested" / "dir" / "backup.json"

    apply(_settings(), _out_of_sync(), OWNER_NAME, backup)

    assert backup.is_file()


def test_apply_reports_what_it_did_and_that_the_result_was_verified(tmp_path: Path) -> None:
    messages = apply(_settings(), _out_of_sync(), OWNER_NAME, tmp_path / "backup.json")

    assert messages == [
        f"backed up ruleset {RULESET} to {tmp_path / 'backup.json'}",
        f"updated ruleset {RULESET}",
        "updated repository settings",
        "verified: the live settings match the declaration",
    ]


def test_settings_already_in_sync_are_not_written(tmp_path: Path) -> None:
    live = FakeGitHub()

    messages = apply(_settings(), live, OWNER_NAME, tmp_path / "backup.json")

    assert live.writes() == []
    assert messages[-1] == "verified: the live settings match the declaration"
    assert f"updated ruleset {RULESET}" not in messages


def test_only_the_repository_settings_are_written_when_only_they_differ(tmp_path: Path) -> None:
    live = FakeGitHub()
    live.repository.update(delete_branch_on_merge=False)

    apply(_settings(), live, OWNER_NAME, tmp_path / "backup.json")

    assert live.writes() == [f"PATCH repos/{OWNER_NAME}"]


def test_only_the_ruleset_is_written_when_only_it_differs(tmp_path: Path) -> None:
    live = FakeGitHub()
    live.live_ruleset()["enforcement"] = "evaluate"

    apply(_settings(), live, OWNER_NAME, tmp_path / "backup.json")

    assert live.writes() == [f"PUT repos/{OWNER_NAME}/rulesets/7"]
    assert live.live_ruleset()["enforcement"] == "active"


def test_a_missing_ruleset_is_created_and_there_is_nothing_to_back_up(tmp_path: Path) -> None:
    live = FakeGitHub(ruleset_present=False)
    backup = tmp_path / "backup.json"

    messages = apply(_settings(), live, OWNER_NAME, backup)

    assert live.writes() == [f"POST repos/{OWNER_NAME}/rulesets"]
    assert not backup.exists()
    assert f"no ruleset {RULESET} exists, so there is nothing to back up" in messages
    assert f"created ruleset {RULESET}" in messages


def test_a_write_that_has_no_effect_is_an_error_not_a_success(tmp_path: Path) -> None:
    live = _out_of_sync()
    live.ignore_writes = True

    with pytest.raises(GitHubSettingsError, match="still differ after apply") as exc_info:
        apply(_settings(), live, OWNER_NAME, tmp_path / "backup.json")

    assert "repository.allow_auto_merge" in str(exc_info.value)


def test_a_backup_that_cannot_be_written_stops_before_any_write(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where a directory is needed", encoding="utf-8")
    live = _out_of_sync()

    with pytest.raises(GitHubSettingsError, match="cannot write the backup"):
        apply(_settings(), live, OWNER_NAME, blocker / "backup.json")

    assert live.writes() == []


def test_a_failing_write_stops_the_apply_and_names_the_command(tmp_path: Path) -> None:
    live = _out_of_sync()
    live.fail = "PUT"

    with pytest.raises(CommandError, match="exited 4: PUT repos/owner/name/rulesets/7 refused"):
        apply(_settings(), live, OWNER_NAME, tmp_path / "backup.json")

    assert f"PATCH repos/{OWNER_NAME}" not in " ".join(live.writes())
    assert live.repository["allow_auto_merge"] is False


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
        env={github_settings.REPOSITORY_ENV_VAR: "x/y"},
        runner=flagged,
    )
    main(
        ["verify", "--config", str(config)],
        env={github_settings.REPOSITORY_ENV_VAR: OWNER_NAME},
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
        f"backed up ruleset {RULESET} to {backup}",
        f"updated ruleset {RULESET}",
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
    assert captured.out == ""
    assert "still differ after apply" in captured.err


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
