"""`config/github-settings.json`: what this repository declares, and that its checks are
real.

The file is the declaration `make github-verify` compares the live settings against and
`make github-apply` writes. These cases pin what it must say: squash merge only, with
the pull request title as the subject and a blank body; auto-merge on and merged
branches deleted; and the `main-protection` ruleset keeping its existing rules while
requiring the checks. The `release-tags` ruleset protects the release tags: the pattern
it includes is held against what the release tooling creates, so the two cannot drift
apart. The last group ties the required checks to the workflows: a job that runs on
`pull_request` and is neither required nor needed by a required job would let a red
check merge, and a required check no job reports would block every merge forever, so a
failing correspondence names the job or the check at fault.
"""

from __future__ import annotations

import copy
import fnmatch
from pathlib import Path
from typing import Any

import pytest
from devcontainer_config import plugin_release, repo
from gd_kit.github_settings import Settings, load_settings
from release_fakes import FakeRunner
from workflow_steps import (
    WorkflowJob,
    job_names_nothing_needs,
    jobs_of,
    load_workflow,
    pull_request_job_names,
    pull_request_jobs,
    runs_on_pull_request,
    ungated_job_names,
)

SETTINGS_RELATIVE = Path("config") / "github-settings.json"

# The GitHub Actions app: the integration every required check here must be bound to, so
# a status of the same name posted by another app can never satisfy the ruleset.
ACTIONS_INTEGRATION_ID = 15368

REQUIRED_CHECKS = (
    "lint",
    "test",
    "ssh-engine-integration",
    "profile-build",
    "pr-title",
)


def _root() -> Path:
    return repo.find_root(Path(__file__).resolve().parent)


def _settings() -> Settings:
    return load_settings(_root() / SETTINGS_RELATIVE)


def _rule(settings: Settings, rule_type: str) -> dict[str, Any]:
    (rule,) = [
        rule for rule in settings.branch_ruleset["rules"] if rule["type"] == rule_type
    ]
    found: dict[str, Any] = rule
    return found


def _required_contexts(settings: Settings) -> list[str]:
    checks = _rule(settings, "required_status_checks")["parameters"][
        "required_status_checks"
    ]
    return [check["context"] for check in checks]


def test_the_declaration_loads_under_the_kits_own_validation() -> None:
    settings = _settings()

    assert settings.ruleset_names == ("main-protection", "release-tags")
    assert settings.branch_ruleset["name"] == "main-protection"


def test_only_squash_merge_is_allowed_with_the_title_as_subject_and_a_blank_body() -> (
    None
):
    repository = _settings().repository

    assert repository["allow_squash_merge"] is True
    assert repository["allow_merge_commit"] is False
    assert repository["allow_rebase_merge"] is False
    assert repository["squash_merge_commit_title"] == "PR_TITLE"
    assert repository["squash_merge_commit_message"] == "BLANK"


def test_auto_merge_is_on_and_a_merged_branch_is_deleted() -> None:
    repository = _settings().repository

    assert repository["allow_auto_merge"] is True
    assert repository["delete_branch_on_merge"] is True


def test_the_ruleset_applies_to_the_default_branch_and_is_enforced() -> None:
    ruleset = _settings().branch_ruleset

    assert ruleset["target"] == "branch"
    assert ruleset["enforcement"] == "active"
    assert ruleset["conditions"]["ref_name"]["include"] == ["~DEFAULT_BRANCH"]
    assert ruleset["bypass_actors"] == []


def test_the_branch_ruleset_declares_that_it_excludes_no_ref() -> None:
    ref_name = _settings().branch_ruleset["conditions"]["ref_name"]

    assert "exclude" in ref_name
    assert ref_name["exclude"] == []


def test_the_ruleset_keeps_the_rules_it_already_had() -> None:
    settings = _settings()

    types = [rule["type"] for rule in settings.branch_ruleset["rules"]]
    assert sorted(types) == sorted(
        ["deletion", "non_fast_forward", "pull_request", "required_status_checks"]
    )
    assert _rule(settings, "pull_request")["parameters"]["allowed_merge_methods"] == [
        "squash"
    ]


def test_the_declared_checks_are_required_each_bound_to_github_actions() -> None:
    settings = _settings()
    parameters = _rule(settings, "required_status_checks")["parameters"]

    assert sorted(_required_contexts(settings)) == sorted(REQUIRED_CHECKS)
    assert {
        check["integration_id"] for check in parameters["required_status_checks"]
    } == {ACTIONS_INTEGRATION_ID}
    assert parameters["strict_required_status_checks_policy"] is False


# ---------------------------------------------------------------------------
# the release tags cannot be moved or deleted
# ---------------------------------------------------------------------------


def _ruleset_for(target: str) -> dict[str, Any]:
    found = [ruleset for ruleset in _settings().rulesets if ruleset["target"] == target]
    assert len(found) == 1, (
        f"{SETTINGS_RELATIVE} declares {len(found)} rulesets for {target}"
    )
    return found[0]


def _release_run() -> FakeRunner:
    """What the release tooling asks git and gh to do for this repository, on a fake
    runner.

    The tooling reads the series from the root manifest and lists its tags by a glob,
    and the tag it creates follows from the same prefix, so what the ruleset must
    protect is read from what the tooling does and not written out a second time.
    """
    runner = FakeRunner(tags=[], subjects=["feat: the first release"])
    plugin_release.publish(_root(), remote="origin", runner=runner)
    return runner


def _tag_pattern() -> str:
    (pattern,) = _ruleset_for("tag")["conditions"]["ref_name"]["include"]
    assert isinstance(pattern, str)
    return pattern


def test_the_declaration_holds_one_branch_ruleset_and_it_gates_auto_merge() -> None:
    branch = _ruleset_for("branch")

    assert branch["name"] == "main-protection"
    assert branch["enforcement"] == "active"


def test_the_declaration_holds_one_tag_ruleset_named_for_the_release_tags() -> None:
    assert _ruleset_for("tag")["name"] == "release-tags"


def test_the_tag_ruleset_is_enforced_with_no_bypass_actor() -> None:
    ruleset = _ruleset_for("tag")

    assert ruleset["enforcement"] == "active"
    assert ruleset["bypass_actors"] == []


def test_the_tag_ruleset_forbids_moving_and_deleting_tags_and_allows_creation() -> None:
    types = [rule["type"] for rule in _ruleset_for("tag")["rules"]]

    assert sorted(types) == ["deletion", "update"]


def test_the_tag_ruleset_includes_the_release_tags_and_excludes_nothing() -> None:
    ref_name = _ruleset_for("tag")["conditions"]["ref_name"]

    assert ref_name["include"] == [f"refs/tags/{_release_run().call('tag --list')[-1]}"]
    assert ref_name["exclude"] == []


def test_the_pattern_matches_the_tag_the_release_tooling_creates() -> None:
    created = _release_run().call("tag -a")[-3]

    assert fnmatch.fnmatchcase(f"refs/tags/{created}", _tag_pattern())


@pytest.mark.parametrize(
    "ref",
    [
        pytest.param("refs/heads/{created}", id="a-branch-named-like-a-release-tag"),
        pytest.param("refs/tags/other-{created}", id="a-tag-of-another-series"),
        pytest.param("refs/tags/v1.0.0", id="a-tag-with-no-series-at-all"),
        pytest.param("refs/tags/{series}-1.0.0", id="a-tag-without-the-version-marker"),
    ],
)
def test_the_pattern_matches_neither_a_branch_nor_a_tag_of_another_series(
    ref: str,
) -> None:
    created = _release_run().call("tag -a")[-3]
    series = plugin_release.read_name(_root() / plugin_release.MANIFEST_RELATIVE)

    assert not fnmatch.fnmatchcase(
        ref.format(created=created, series=series), _tag_pattern()
    )


# ---------------------------------------------------------------------------
# the workflows and the required checks agree
# ---------------------------------------------------------------------------


def test_every_pull_request_job_is_a_required_check_or_needed_by_one() -> None:
    ungated = ungated_job_names(pull_request_jobs(), _required_contexts(_settings()))

    assert ungated == [], (
        "these jobs run on pull_request and are neither in the required checks of "
        "config/github-settings.json nor needed, directly or through other jobs, by a "
        f"job that is, so a red one could merge: {ungated}"
    )


def _ci_with(**added: dict[str, Any]) -> list[WorkflowJob]:
    """The jobs of ci.yml with the jobs in `added` (by id) put into it."""
    ci = copy.deepcopy(load_workflow("ci.yml"))
    ci["jobs"].update(added)
    return jobs_of("ci.yml", ci)


_EXTRA_JOB: dict[str, Any] = {
    "runs-on": "ubuntu-latest",
    "steps": [{"run": "make lint", "shell": "bash"}],
}


def _needing(ci: dict[str, Any], job_id: str, *names: str) -> dict[str, Any]:
    """`ci` with the job `job_id` also needing the jobs `names`."""
    needs = ci["jobs"][job_id].get("needs", [])
    ci["jobs"][job_id]["needs"] = [
        *([needs] if isinstance(needs, str) else needs),
        *names,
    ]
    return ci


def test_the_workflows_as_they_are_have_no_job_that_nothing_gates() -> None:
    """Guards the rules below against passing because they find nothing to apply to."""
    assert {"lint", "test"} <= {job.job_id for job in _ci_with()}
    assert ungated_job_names(_ci_with(), REQUIRED_CHECKS) == []


def test_a_job_that_is_neither_required_nor_needed_by_a_required_job_is_reported() -> (
    None
):
    jobs = _ci_with(extra=_EXTRA_JOB)

    assert ungated_job_names(jobs, REQUIRED_CHECKS) == ["extra"]


def test_a_job_with_a_name_of_its_own_is_reported_by_that_name() -> None:
    jobs = _ci_with(extra={**_EXTRA_JOB, "name": "an extra check"})

    assert ungated_job_names(jobs, REQUIRED_CHECKS) == ["an extra check"]


def test_a_job_a_required_job_needs_is_gated_by_it() -> None:
    ci = copy.deepcopy(load_workflow("ci.yml"))
    ci["jobs"]["extra"] = _EXTRA_JOB
    _needing(ci, "test", "extra")

    assert ungated_job_names(jobs_of("ci.yml", ci), REQUIRED_CHECKS) == []


def test_a_job_a_required_job_needs_through_another_job_is_gated_by_it() -> None:
    ci = copy.deepcopy(load_workflow("ci.yml"))
    ci["jobs"]["setup"] = dict(_EXTRA_JOB)
    ci["jobs"]["build"] = dict(_EXTRA_JOB)
    _needing(ci, "build", "setup")
    _needing(ci, "test", "build")

    assert ungated_job_names(jobs_of("ci.yml", ci), REQUIRED_CHECKS) == []


def test_a_job_only_a_job_that_nothing_gates_needs_is_reported_with_it() -> None:
    jobs = _ci_with(first=_EXTRA_JOB, second={**_EXTRA_JOB, "needs": ["first"]})

    assert ungated_job_names(jobs, REQUIRED_CHECKS) == ["first", "second"]


def test_a_job_that_needs_a_required_job_is_not_gated_by_that() -> None:
    """`needs` gates the job needed, not the job that needs: a job that runs after a
    required one can still fail with the merge allowed."""
    jobs = _ci_with(after={**_EXTRA_JOB, "needs": ["lint"]})

    assert ungated_job_names(jobs, REQUIRED_CHECKS) == ["after"]


def test_every_required_check_is_reported_by_a_job_that_runs_on_a_pull_request() -> (
    None
):
    unreported = sorted(
        set(_required_contexts(_settings())) - set(pull_request_job_names())
    )

    assert unreported == [], (
        "these required checks are reported by no job that runs on pull_request, so no "
        "pull "
        f"request could ever merge: {unreported}"
    )


def test_the_checks_nothing_needs_are_the_ones_the_declaration_requires() -> None:
    """Guards the comparisons above against passing because both sides came up empty:
    the jobs no other job needs are the required checks, and every other job is one a
    required check needs."""
    assert job_names_nothing_needs(pull_request_jobs()) == sorted(REQUIRED_CHECKS)


# ---------------------------------------------------------------------------
# the trigger reader the correspondence rests on
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("workflow", "expected"),
    [
        pytest.param(
            {True: {"pull_request": {"branches": ["main"]}}}, True, id="mapping"
        ),
        pytest.param(
            {"on": {"pull_request": None, "push": None}}, True, id="string-key-on"
        ),
        pytest.param({True: ["push", "pull_request"]}, True, id="list"),
        pytest.param({True: "pull_request"}, True, id="single-event"),
        pytest.param({True: {"push": {"branches": ["main"]}}}, False, id="push-only"),
        pytest.param({True: "push"}, False, id="single-other-event"),
        pytest.param(
            {True: ["push", "workflow_dispatch"]}, False, id="list-without-it"
        ),
        pytest.param(
            {True: {"pull_request_target": None}}, False, id="a-different-event"
        ),
    ],
)
def test_a_workflow_runs_on_pull_request_only_when_it_names_that_event(
    workflow: dict[Any, Any], expected: bool
) -> None:
    assert runs_on_pull_request(workflow) is expected


def test_a_workflow_with_no_trigger_is_an_error() -> None:
    with pytest.raises(AssertionError, match="no `on` trigger"):
        runs_on_pull_request({"jobs": {}})


def test_each_workflow_the_job_names_are_read_from_runs_on_pull_request() -> None:
    ci = load_workflow("ci.yml")
    release = load_workflow("release.yml")

    assert runs_on_pull_request(ci) is True
    assert runs_on_pull_request(release) is False
    assert {job["name"] for job in ci["jobs"].values()} <= set(pull_request_job_names())
    assert release["jobs"]["release"]["name"] not in pull_request_job_names()
