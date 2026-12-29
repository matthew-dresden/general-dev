"""A declaration that holds a branch ruleset and a tag ruleset, loaded, verified and
applied.

`config/github-settings.json` holds a list of rulesets. Exactly one targets a branch,
and the auto-merge gate reads that one only; any number may target tags, such as the one
that stops a release tag from being moved or deleted. These cases drive the command
line, the way `make github-verify` and `make github-apply` do, so they say what a person
sees: what is printed, the exit status, what is written to GitHub, and what the backup
holds. The loader's refusals are driven through `load_settings`. The `gh` runner is the
shared fake in `tests/github_fakes.py`, so nothing here touches the network.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from gd_kit.github_settings import GitHubSettingsError, load_settings, main
from gitfixtures import generated_root
from github_fakes import (
    APPLY_DONE,
    BRANCH_RULESET,
    OWNER_NAME,
    SEE_LIVE,
    TAG_PATTERN,
    TAG_RULESET,
    FakeGitHub,
    branch_ruleset,
    checked,
    declared,
    differs,
    tag_ruleset,
    write_config,
)

MATCH = "the live settings match the declaration"
DRIFT = "the live settings differ from the declaration:"


class _Result(NamedTuple):
    """What a command printed and returned, the output split into lines."""

    code: int
    out: list[str]
    err: str


def _run(
    capsys: pytest.CaptureFixture[str], argv: list[str], live: FakeGitHub
) -> _Result:
    code = main(argv, env={}, runner=live)
    captured = capsys.readouterr()
    return _Result(code, captured.out.splitlines(), captured.err)


def _verify(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    live: FakeGitHub,
    declaration: dict[str, Any],
) -> _Result:
    config = write_config(generated_root(tmp_path), declaration)
    return _run(capsys, ["verify", "--config", str(config), "--repo", OWNER_NAME], live)


def _apply(
    capsys: pytest.CaptureFixture[str],
    config: Path,
    backup: Path,
    live: FakeGitHub,
) -> _Result:
    argv = [
        "apply",
        "--config",
        str(config),
        "--repo",
        OWNER_NAME,
        "--backup",
        str(backup),
    ]
    return _run(capsys, argv, live)


def _paths(tmp_path: Path, declaration: dict[str, Any]) -> tuple[Path, Path]:
    """The declaration written to a file, and a backup path that does not exist yet."""
    root = generated_root(tmp_path)
    return write_config(root, declaration), root / "backup.json"


def _dump(value: object) -> str:
    return json.dumps(value, sort_keys=True)


# ---------------------------------------------------------------------------
# the declaration: a list of rulesets
# ---------------------------------------------------------------------------


def test_a_declaration_with_a_branch_ruleset_and_a_tag_ruleset_is_read(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)

    result = _verify(capsys, tmp_path, FakeGitHub(declaration), declaration)

    assert result == _Result(0, [MATCH], "")


def test_a_declaration_with_no_tag_ruleset_is_read(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared()

    result = _verify(capsys, tmp_path, FakeGitHub(declaration), declaration)

    assert result == _Result(0, [MATCH], "")


def test_a_declaration_with_several_tag_rulesets_is_read_and_each_is_verified(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    declaration["rulesets"].append({**tag_ruleset(), "name": "frozen-tags"})
    live = FakeGitHub(declaration)
    live.live_ruleset("frozen-tags")["enforcement"] = "disabled"

    result = _verify(capsys, tmp_path, live, declaration)

    assert result == _Result(
        1,
        [
            DRIFT,
            '  ruleset frozen-tags.enforcement: live "disabled", declared "active"',
        ],
        "",
    )


def test_the_singular_ruleset_key_is_refused_like_any_unknown_key(
    tmp_path: Path,
) -> None:
    old_shape = {"repository": declared()["repository"], "ruleset": branch_ruleset()}
    path = write_config(generated_root(tmp_path), old_shape)

    with pytest.raises(
        GitHubSettingsError, match="missing: rulesets; unexpected: ruleset"
    ) as raised:
        load_settings(path)

    assert str(path) in str(raised.value)


def _second_branch_entry(declaration: dict[str, Any]) -> None:
    declaration["rulesets"].append(
        {**tag_ruleset(), "name": "other", "target": "branch"}
    )


def _repeated_name(declaration: dict[str, Any]) -> None:
    declaration["rulesets"].append(tag_ruleset())


def _no_target(declaration: dict[str, Any]) -> None:
    del declaration["rulesets"][1]["target"]


def _target(value: object) -> Callable[[dict[str, Any]], None]:
    def mutate(declaration: dict[str, Any]) -> None:
        declaration["rulesets"][1]["target"] = value

    return mutate


def _only_a_tag_with_checks(declaration: dict[str, Any]) -> None:
    declaration["rulesets"] = [{**branch_ruleset(), "target": "tag"}]


def _only_a_tag(declaration: dict[str, Any]) -> None:
    declaration["rulesets"] = [tag_ruleset()]


def _no_rulesets(declaration: dict[str, Any]) -> None:
    declaration["rulesets"] = []


def _rulesets_not_a_list(declaration: dict[str, Any]) -> None:
    declaration["rulesets"] = branch_ruleset()


def _entry_not_an_object(declaration: dict[str, Any]) -> None:
    declaration["rulesets"][1] = "release-tags"


def _no_name(declaration: dict[str, Any]) -> None:
    del declaration["rulesets"][1]["name"]


def _blank_name(declaration: dict[str, Any]) -> None:
    declaration["rulesets"][1]["name"] = "  "


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        pytest.param(
            _second_branch_entry,
            r"rulesets\[2\] \('other'\).*targets 'branch'.*exactly one",
            id="a-second-branch-entry",
        ),
        pytest.param(
            _repeated_name,
            r"rulesets\[2\].*'release-tags'.*rulesets\[1\]",
            id="a-name-used-twice",
        ),
        pytest.param(
            _no_target,
            r"rulesets\[1\] \('release-tags'\) has no 'target'.*branch, tag",
            id="no-target",
        ),
        pytest.param(
            _target("push"),
            r"rulesets\[1\] \('release-tags'\).*target 'push'.*branch, tag",
            id="a-target-that-is-neither",
        ),
        pytest.param(
            _target(7),
            r"rulesets\[1\] \('release-tags'\).*target 7.*branch, tag",
            id="a-target-that-is-not-text",
        ),
        pytest.param(
            _only_a_tag_with_checks,
            "no ruleset that targets 'branch'",
            id="a-tag-ruleset-that-requires-checks-is-no-branch-ruleset",
        ),
        pytest.param(
            _only_a_tag, "no ruleset that targets 'branch'", id="no-branch-entry"
        ),
        pytest.param(
            _no_rulesets, "no ruleset that targets 'branch'", id="an-empty-list"
        ),
        pytest.param(
            _rulesets_not_a_list, "'rulesets' must be a list", id="not-a-list"
        ),
        pytest.param(
            _entry_not_an_object, r"rulesets\[1\] must be an object", id="not-an-object"
        ),
        pytest.param(
            _no_name, r"rulesets\[1\] must have a non-blank 'name'", id="no-name"
        ),
        pytest.param(
            _blank_name, r"rulesets\[1\] must have a non-blank 'name'", id="blank-name"
        ),
    ],
)
def test_a_list_of_rulesets_that_breaks_a_rule_is_refused_naming_the_file_and_the_entry(
    tmp_path: Path, mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    declaration = declared(tag=True)
    mutate(declaration)
    path = write_config(generated_root(tmp_path), declaration)

    with pytest.raises(GitHubSettingsError, match=message) as raised:
        load_settings(path)

    assert str(path) in str(raised.value)


def _leave_out(declaration: dict[str, Any], entry: int, path: tuple[str, ...]) -> None:
    node = declaration["rulesets"][entry]
    for step in path[:-1]:
        node = node[step]
    del node[path[-1]]


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(("enforcement",), id="enforcement"),
        pytest.param(("conditions", "ref_name", "include"), id="include"),
        pytest.param(("conditions", "ref_name", "exclude"), id="exclude"),
        pytest.param(("bypass_actors",), id="bypass-actors"),
    ],
)
def test_a_tag_entry_missing_a_key_is_refused_before_anything_is_read_or_written(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, path: tuple[str, ...]
) -> None:
    declaration = declared(tag=True)
    _leave_out(declaration, 1, path)
    config, backup = _paths(tmp_path, declaration)
    live = FakeGitHub(declared(tag=True), absent=[TAG_RULESET], backup=backup)

    result = _apply(capsys, config, backup, live)

    assert result.code == 2
    assert result.out == []
    assert str(config) in result.err
    assert f"rulesets[1] ({TAG_RULESET!r})" in result.err
    assert ".".join(path) in result.err
    assert live.calls == []
    assert not backup.exists()


def test_verify_refuses_a_tag_entry_that_declares_nothing_to_compare_and_does_not_agree(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    live = FakeGitHub(declaration)
    tag = live.live_ruleset(TAG_RULESET)
    tag["enforcement"] = "disabled"
    tag["bypass_actors"] = [{"actor_id": 5, "actor_type": "RepositoryRole"}]
    tag["conditions"]["ref_name"]["include"] = ["refs/tags/nothing"]
    for path in (("enforcement",), ("conditions",), ("bypass_actors",)):
        _leave_out(declaration, 1, path)

    result = _verify(capsys, tmp_path, live, declaration)

    assert result.code == 2
    assert result.out == []
    assert f"rulesets[1] ({TAG_RULESET!r})" in result.err
    assert live.calls == []


# ---------------------------------------------------------------------------
# the auto-merge gate reads the branch entry only
# ---------------------------------------------------------------------------


def test_a_tag_ruleset_that_requires_no_check_does_not_trip_the_auto_merge_gate(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    assert declaration["repository"]["allow_auto_merge"] is True

    result = _verify(capsys, tmp_path, FakeGitHub(declaration), declaration)

    assert result.code == 0


def test_a_tag_ruleset_that_is_not_enforced_does_not_trip_the_auto_merge_gate(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    declaration["rulesets"][1]["enforcement"] = "evaluate"

    result = _verify(capsys, tmp_path, FakeGitHub(declaration), declaration)

    assert result.code == 0


@pytest.mark.parametrize(
    "branch_first", [True, False], ids=["branch-first", "branch-last"]
)
def test_a_branch_ruleset_not_gating_auto_merge_is_refused_whatever_the_tag_entry_says(
    tmp_path: Path, branch_first: bool
) -> None:
    declaration = declared(tag=True)
    declaration["rulesets"][0]["rules"] = [{"type": "deletion"}]
    if not branch_first:
        declaration["rulesets"].reverse()
    path = write_config(generated_root(tmp_path), declaration)

    with pytest.raises(
        GitHubSettingsError, match="allow_auto_merge.*required_status_checks"
    ) as raised:
        load_settings(path)

    assert BRANCH_RULESET in str(raised.value)


# ---------------------------------------------------------------------------
# verify: every difference of every ruleset, each naming the ruleset
# ---------------------------------------------------------------------------


def test_a_tag_ruleset_that_does_not_exist_live_is_one_difference_naming_it(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    live = FakeGitHub(declaration, absent=[TAG_RULESET])

    result = _verify(capsys, tmp_path, live, declaration)

    assert result == _Result(1, [DRIFT, f"  ruleset {TAG_RULESET}: does not exist"], "")


def _drift_the_tag_ruleset(live: FakeGitHub) -> None:
    ruleset = live.live_ruleset(TAG_RULESET)
    ruleset["enforcement"] = "evaluate"
    ruleset["conditions"]["ref_name"] = {
        "exclude": ["refs/tags/v0*"],
        "include": ["refs/tags/other--v*"],
    }
    ruleset["bypass_actors"] = [{"actor_id": 5, "actor_type": "RepositoryRole"}]
    ruleset["rules"] = [{"type": "deletion"}, {"type": "creation"}]


def test_a_tag_ruleset_that_changed_live_has_every_changed_field_named(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    live = FakeGitHub(declaration)
    _drift_the_tag_ruleset(live)

    result = _verify(capsys, tmp_path, live, declaration)

    path = f"ruleset {TAG_RULESET}"
    assert result == _Result(
        1,
        [
            DRIFT,
            f'  {path}.enforcement: live "evaluate", declared "active"',
            f'  {path}.conditions.ref_name.exclude: live ["refs/tags/v0*"], declared '
            "[]",
            f"  {path}.conditions.ref_name.include: "
            f'live ["refs/tags/other--v*"], declared ["{TAG_PATTERN}"]',
            f"  {path}.bypass_actors: "
            f"live {_dump([{'actor_id': 5, 'actor_type': 'RepositoryRole'}])}, "
            "declared []",
            f"  {path}.rules.update: missing live, declared {{}}",
            f"  {path}.rules.creation: not declared, live {{}}",
        ],
        "",
    )


def test_a_differing_branch_ruleset_and_a_matching_tag_ruleset_print_only_the_branch(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    live = FakeGitHub(declaration)
    live.live_ruleset(BRANCH_RULESET)["enforcement"] = "evaluate"

    result = _verify(capsys, tmp_path, live, declaration)

    assert result == _Result(
        1,
        [
            DRIFT,
            f'  ruleset {BRANCH_RULESET}.enforcement: live "evaluate", declared '
            '"active"',
        ],
        "",
    )


def test_the_differences_of_every_ruleset_are_printed_in_the_order_of_the_file(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    declaration["rulesets"].reverse()
    live = FakeGitHub(declaration)
    live.repository.update(delete_branch_on_merge=False)
    live.live_ruleset(BRANCH_RULESET)["enforcement"] = "evaluate"
    live.live_ruleset(TAG_RULESET)["enforcement"] = "disabled"

    result = _verify(capsys, tmp_path, live, declaration)

    assert result.out == [
        DRIFT,
        "  repository.delete_branch_on_merge: live false, declared true",
        f'  ruleset {TAG_RULESET}.enforcement: live "disabled", declared "active"',
        f'  ruleset {BRANCH_RULESET}.enforcement: live "evaluate", declared "active"',
    ]


def test_a_live_ruleset_the_declaration_does_not_name_is_not_a_difference(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    live = FakeGitHub(declaration)
    live.rulesets[99] = {
        "id": 99,
        "name": "legacy",
        "source_type": "Repository",
        "rules": [],
    }

    result = _verify(capsys, tmp_path, live, declaration)

    assert result == _Result(0, [MATCH], "")
    assert f"repos/{OWNER_NAME}/rulesets/99" not in " ".join(
        " ".join(c) for c in live.calls
    )


def test_a_tag_ruleset_of_the_organization_is_not_the_one_declared(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    live = FakeGitHub(declaration, absent=[TAG_RULESET])
    live.rulesets[9] = {**tag_ruleset(), "id": 9, "source_type": "Organization"}

    result = _verify(capsys, tmp_path, live, declaration)

    assert result == _Result(1, [DRIFT, f"  ruleset {TAG_RULESET}: does not exist"], "")


def test_two_tag_rulesets_of_the_declared_name_are_refused(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    live = FakeGitHub(declaration)
    live.rulesets[9] = {**live.live_ruleset(TAG_RULESET), "id": 9}

    result = _verify(capsys, tmp_path, live, declaration)

    assert result.code == 2
    assert f"more than one ruleset named '{TAG_RULESET}'" in result.err


# ---------------------------------------------------------------------------
# apply: the backup, the order of the writes, and what is left alone
# ---------------------------------------------------------------------------


def test_apply_creates_a_missing_tag_ruleset_and_leaves_the_branch_ruleset_alone(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    config, backup = _paths(tmp_path, declaration)
    live = FakeGitHub(declaration, absent=[TAG_RULESET], backup=backup)

    result = _apply(capsys, config, backup, live)

    assert result == _Result(
        0,
        [
            f"backed up the live repository settings and ruleset {BRANCH_RULESET} to "
            f"{backup} "
            f"(no ruleset {TAG_RULESET} exists yet)",
            f"created ruleset {TAG_RULESET}",
            checked(f"ruleset {TAG_RULESET}"),
            APPLY_DONE,
        ],
        "",
    )
    assert live.writes() == [f"POST repos/{OWNER_NAME}/rulesets"]
    assert live.bodies == [tag_ruleset()]
    assert live.backup_existed_at_first_write is True


def test_apply_updates_a_tag_ruleset_that_changed_and_leaves_the_branch_ruleset_alone(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    config, backup = _paths(tmp_path, declaration)
    live = FakeGitHub(declaration, backup=backup)
    _drift_the_tag_ruleset(live)

    result = _apply(capsys, config, backup, live)

    assert result == _Result(
        0,
        [
            f"backed up the live repository settings and rulesets {BRANCH_RULESET}, "
            f"{TAG_RULESET} to {backup}",
            f"updated ruleset {TAG_RULESET}",
            checked(f"ruleset {TAG_RULESET}"),
            APPLY_DONE,
        ],
        "",
    )
    assert live.writes() == [
        f"PUT repos/{OWNER_NAME}/rulesets/{live.live_id(TAG_RULESET)}"
    ]
    assert live.bodies == [tag_ruleset()]
    assert live.live_ruleset(TAG_RULESET)["enforcement"] == "active"


def test_apply_leaves_both_rulesets_untouched_when_they_match_and_says_so(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    config, backup = _paths(tmp_path, declaration)
    live = FakeGitHub(declaration, backup=backup)

    result = _apply(capsys, config, backup, live)

    assert result == _Result(
        0,
        [
            f"backed up the live repository settings and rulesets {BRANCH_RULESET}, "
            f"{TAG_RULESET} to {backup}",
            "nothing differs, so nothing was written",
        ],
        "",
    )
    assert live.writes() == []


def _drift_everything(live: FakeGitHub) -> None:
    """Auto-merge off, and every ruleset that exists live no longer enforced."""
    live.repository.update(allow_auto_merge=False)
    for ruleset in live.rulesets.values():
        ruleset["enforcement"] = "evaluate"


def _tag_first(declaration: dict[str, Any]) -> None:
    declaration["rulesets"].reverse()


def _auto_merge_off(declaration: dict[str, Any]) -> None:
    declaration["repository"]["allow_auto_merge"] = False


@pytest.mark.parametrize(
    ("arrange", "order"),
    [
        pytest.param(
            None, ["PUT branch", "PUT tag", "PATCH repository"], id="declared-order"
        ),
        pytest.param(
            _tag_first, ["PUT tag", "PUT branch", "PATCH repository"], id="tag-first"
        ),
        pytest.param(
            _auto_merge_off,
            ["PATCH repository", "PUT branch", "PUT tag"],
            id="auto-merge-off",
        ),
    ],
)
def test_the_rulesets_are_written_in_declared_order_and_auto_merge_only_after_them(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    arrange: Callable[[dict[str, Any]], None] | None,
    order: list[str],
) -> None:
    declaration = declared(tag=True)
    if arrange is not None:
        arrange(declaration)
    config, backup = _paths(tmp_path, declaration)
    live = FakeGitHub(declaration)
    _drift_everything(live)
    live.repository.update(
        allow_auto_merge=not declaration["repository"]["allow_auto_merge"]
    )

    result = _apply(capsys, config, backup, live)

    assert result.code == 0, result.err
    named = {
        f"PUT repos/{OWNER_NAME}/rulesets/{live.live_id(BRANCH_RULESET)}": "PUT branch",
        f"PUT repos/{OWNER_NAME}/rulesets/{live.live_id(TAG_RULESET)}": "PUT tag",
        f"PATCH repos/{OWNER_NAME}": "PATCH repository",
    }
    assert [named[write] for write in live.writes()] == order


def test_the_backup_holds_the_live_state_of_both_rulesets_before_anything_is_written(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    config, backup = _paths(tmp_path, declaration)
    live = FakeGitHub(declaration, backup=backup)
    _drift_everything(live)
    branch_before = copy.deepcopy(live.live_ruleset(BRANCH_RULESET))
    tag_before = copy.deepcopy(live.live_ruleset(TAG_RULESET))

    result = _apply(capsys, config, backup, live)

    assert result.code == 0, result.err
    assert live.backup_existed_at_first_write is True
    saved = json.loads(backup.read_text(encoding="utf-8"))
    assert sorted(saved) == ["repository", "rulesets"]
    assert saved["rulesets"] == {BRANCH_RULESET: branch_before, TAG_RULESET: tag_before}
    assert saved["repository"]["allow_auto_merge"] is False


def test_the_backup_records_a_ruleset_that_does_not_exist_live_as_absent(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    config, backup = _paths(tmp_path, declaration)
    live = FakeGitHub(declaration, absent=[TAG_RULESET])
    branch_before = copy.deepcopy(live.live_ruleset(BRANCH_RULESET))

    result = _apply(capsys, config, backup, live)

    assert result.code == 0, result.err
    saved = json.loads(backup.read_text(encoding="utf-8"))
    assert saved["rulesets"] == {BRANCH_RULESET: branch_before, TAG_RULESET: None}
    assert saved["rulesets"][TAG_RULESET] != {}


def test_a_backup_that_cannot_be_written_stops_before_any_write_to_either_ruleset(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    root = generated_root(tmp_path)
    config = write_config(root, declaration)
    blocker = root / "blocker"
    blocker.write_text("a file where a directory is needed", encoding="utf-8")
    live = FakeGitHub(declaration, absent=[TAG_RULESET])
    _drift_everything(live)

    result = _apply(capsys, config, blocker / "backup.json", live)

    assert result.code == 2
    assert "cannot write the backup" in result.err
    assert "nothing was changed" in result.err
    assert live.writes() == []


def test_a_backup_path_that_exists_stops_before_any_write_to_either_ruleset(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    config, backup = _paths(tmp_path, declaration)
    backup.write_text("an earlier backup", encoding="utf-8")
    live = FakeGitHub(declaration, absent=[TAG_RULESET])
    _drift_everything(live)

    result = _apply(capsys, config, backup, live)

    assert result.code == 2
    assert "already exists" in result.err
    assert live.writes() == []
    assert backup.read_text(encoding="utf-8") == "an earlier backup"


def test_a_tag_ruleset_create_whose_response_shows_nothing_stops_apply_early(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    config, backup = _paths(tmp_path, declaration)
    live = FakeGitHub(declaration, absent=[TAG_RULESET], ignore_writes=True)
    live.repository.update(allow_auto_merge=False)

    result = _apply(capsys, config, backup, live)

    assert result.code == 2
    assert differs(f"ruleset {TAG_RULESET}") in result.err
    assert f"  ruleset {TAG_RULESET}.enforcement: missing live, declared" in result.err
    assert f"writes already made: created ruleset {TAG_RULESET}" in result.err
    assert SEE_LIVE in result.err
    assert live.writes() == [f"POST repos/{OWNER_NAME}/rulesets"]
    assert live.repository["allow_auto_merge"] is False
    assert live.reads_after_the_last_write() == []
    assert "--method" in live.calls[-1], "a read followed the response that differs"


def test_a_tag_ruleset_update_whose_response_shows_the_old_state_stops_apply(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    config, backup = _paths(tmp_path, declaration)
    live = FakeGitHub(declaration, ignore_writes=True)
    _drift_everything(live)

    result = _apply(capsys, config, backup, live)

    lines = result.err.splitlines()
    assert result.code == 2
    assert differs(f"ruleset {BRANCH_RULESET}") in lines[0]
    assert (
        f'  ruleset {BRANCH_RULESET}.enforcement: live "evaluate", declared "active"'
    ) in lines
    assert live.writes() == [
        f"PUT repos/{OWNER_NAME}/rulesets/{live.live_id(BRANCH_RULESET)}"
    ]
    assert live.reads_after_the_last_write() == []
    assert "--method" in live.calls[-1], "a read followed the response that differs"


def test_apply_exits_zero_when_a_read_after_its_writes_is_stale(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The writes landed, and a read right after them still showed the old state: the
    response to each write is what apply goes by, and a later `verify` matches."""
    declaration = declared(tag=True)
    config, backup = _paths(tmp_path, declaration)
    live = FakeGitHub(declaration, absent=[TAG_RULESET], stale_reads=True)
    live.repository.update(allow_auto_merge=False)

    result = _apply(capsys, config, backup, live)

    assert result.code == 0, result.err
    assert result.out[-1] == APPLY_DONE
    assert live.writes() == [
        f"POST repos/{OWNER_NAME}/rulesets",
        f"PATCH repos/{OWNER_NAME}",
    ]
    live.settle()
    assert _verify(capsys, tmp_path, live, declaration) == _Result(0, [MATCH], "")


# The words of the write report for a failed write, held once: what the tool prints
# before the write it attempted.
_ATTEMPTED_UNKNOWN = "attempted, outcome unknown: update ruleset "


def test_a_failed_tag_ruleset_write_is_named_beside_the_branch_write_already_made(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    declaration = declared(tag=True)
    config, backup = _paths(tmp_path, declaration)
    live = FakeGitHub(declaration)
    _drift_everything(live)
    live.fail = f"PUT repos/{OWNER_NAME}/rulesets/{live.live_id(TAG_RULESET)}"

    result = _apply(capsys, config, backup, live)

    lines = result.err.splitlines()
    assert result.code == 2
    assert f"writes already made: updated ruleset {BRANCH_RULESET}" in lines
    assert f"{_ATTEMPTED_UNKNOWN}{TAG_RULESET}" in lines
    assert str(backup) in result.err
    assert live.repository["allow_auto_merge"] is False
