"""No profile's docker volume is another profile's volume (decision D18, issue #108).

The workspace volume of profile `a` is `general-dev-a` and its Claude volume is
`general-dev-a-claude`, so a profile named `a-claude` would have a workspace volume that
is the Claude volume of `a`: a login and its history would be a clone, and `make clean`
of one profile would remove the other's volume. The volume names stay as they are, and
the one place a profile name is checked, `gd_kit.profile.validate.name_problems`,
refuses a name that ends in `-claude`.

The profile's two VS Code volumes (issue #108) are named for it after what they hold:
`vscode-server-general-dev-<name>` and
`vscode-extensions-cache-general-dev-<name>`. No name rule is needed for them: their
families start with prefixes no other family's name can hold, and a name cannot end in
two suffixes, so no workspace or Claude volume of any profile is a VS Code volume of
another, whatever the name.

The property is tested over every name a small alphabet generates, and then through each
door a name enters by: the profile schema, `profile-resolve` and `profile-init`.
"""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from devcontainer_config import repo
from gd_kit.profile.validate import name_problems
from profile_select_support import (
    PROFILE,
    PROFILES_VARIABLE,
    git,
    profiles_repo,
    resolve,
    run_module,
    select_module,
    valid_documents,
)
from profile_support import fixture_document, mentioning, problems_of

# The pieces a name is joined from. `claude` is one of them, so the names that end in
# `-claude` and the names they would collide with are all generated, and the tails of
# the two VS Code volume families are in, so a name that would make a workspace volume
# read like a VS Code volume of another profile is generated too.
_SEGMENTS = ("a", "b", "claude", "a1", "x", "vscode-server", "vscode-extensions-cache")
_MOST_SEGMENTS = 3

# What the refusal says, so a person reads why and what to do.
_REASON = "Claude volume"
_NAME = "x-claude"


def candidate_names() -> list[str]:
    """Every name of one to three segments joined by hyphens, which all follow the name
    grammar."""
    return [
        "-".join(parts)
        for count in range(1, _MOST_SEGMENTS + 1)
        for parts in itertools.product(_SEGMENTS, repeat=count)
    ]


def valid_names() -> list[str]:
    return [name for name in candidate_names() if not name_problems(name)]


def test_the_generated_names_include_the_ones_that_would_collide() -> None:
    candidates = candidate_names()

    assert "a" in candidates
    assert "a-claude" in candidates
    assert "claude-claude" in candidates
    assert len(candidates) == sum(
        len(_SEGMENTS) ** count for count in range(1, _MOST_SEGMENTS + 1)
    )


def test_no_valid_profile_workspace_volume_is_any_profiles_claude_volume() -> None:
    names = valid_names()
    workspace = {repo.workspace_volume(name): name for name in names}
    claude = {repo.claude_volume(name): name for name in names}

    shared = sorted(workspace.keys() & claude.keys())

    assert names, "the generator produced no valid name"
    assert len(workspace) == len(names), "two valid names share a workspace volume"
    assert len(claude) == len(names), "two valid names share a Claude volume"
    assert shared == [], (
        f"a volume that is one profile's workspace and another's Claude state: {shared}"
    )


def test_the_vscode_volume_names_are_the_shared_ones_with_the_profile() -> None:
    assert repo.vscode_server_volume("a") == "vscode-server-general-dev-a"
    assert repo.vscode_extensions_volume("a") == "vscode-extensions-cache-general-dev-a"


def test_profile_volumes_lists_the_four_in_the_order_the_listing_names_them() -> None:
    assert repo.profile_volumes("a") == (
        "general-dev-a",
        "general-dev-a-claude",
        "vscode-server-general-dev-a",
        "vscode-extensions-cache-general-dev-a",
    )


def test_no_profile_workspace_or_claude_volume_is_any_profiles_vscode_volume() -> None:
    """The workspace and Claude volumes are named `general-dev-<name>` and the VS Code
    ones are named for what they hold before the project, so a name that is one
    profile's workspace or Claude state is never another profile's VS Code volume,
    whatever either profile is called."""
    names = valid_names()
    workspace_claude = {
        volume
        for name in names
        for volume in (repo.workspace_volume(name), repo.claude_volume(name))
    }
    vscode = {
        volume
        for name in names
        for volume in (
            repo.vscode_server_volume(name),
            repo.vscode_extensions_volume(name),
        )
    }

    shared = sorted(workspace_claude & vscode)

    assert names, "the generator produced no valid name"
    assert len(vscode) == 2 * len(names), "two valid names share a VS Code volume"
    assert shared == [], (
        f"a volume that is one profile's state and another's editor cache: {shared}"
    )


def test_no_volume_is_both_profiles_server_and_extensions_cache() -> None:
    """The two VS Code families hold different things, so one name is never both: their
    prefixes differ, and every name of either carries the profile whole."""
    names = candidate_names()
    servers = {repo.vscode_server_volume(name) for name in names}
    extensions = {repo.vscode_extensions_volume(name) for name in names}

    assert names, "the generator produced no name"
    assert len(servers) == len(names), "two names share a server volume"
    assert len(extensions) == len(names), "two names share an extensions volume"
    assert sorted(servers & extensions) == []


def test_every_name_whose_workspace_volume_is_a_claude_volume_is_refused() -> None:
    """The rule is exactly the collision, not a list of names: a name is refused when
    its workspace volume is the Claude volume of a profile the grammar allows."""
    claude_volumes = {repo.claude_volume(name) for name in candidate_names()}

    colliding = [
        name
        for name in candidate_names()
        if repo.workspace_volume(name) in claude_volumes
    ]
    accepted = [name for name in colliding if not name_problems(name)]

    assert colliding, "no generated name collides, so the case proves nothing"
    assert accepted == []


def test_a_name_that_ends_in_claude_says_why_and_what_to_do() -> None:
    problems = name_problems(_NAME)

    assert len(problems) == 1, problems
    (problem,) = problems
    assert _NAME in problem
    assert "'-claude'" in problem
    assert _REASON in problem
    assert "'x'" in problem, "the profile whose volume it would take is named"
    assert "does not end in" in problem, "the fix is stated"


@pytest.mark.parametrize(
    "name", ["claude", "claude-x", "x-claude-y", "xclaude", "claude1"]
)
def test_a_name_that_only_contains_claude_is_a_valid_name(name: str) -> None:
    assert name_problems(name) == []


def test_the_schema_refuses_a_profile_whose_folder_ends_in_claude(
    tmp_path: Path,
) -> None:
    problems = problems_of(tmp_path, fixture_document(), name=_NAME)

    assert mentioning(problems, "profile name", _REASON)


def test_profile_resolve_refuses_a_name_that_ends_in_claude_before_a_path_is_built(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents(_NAME))

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=_NAME, ALLOW_UNSAVED="1")

    assert done.returncode == 1, done.stdout
    assert done.stdout == ""
    assert "PROFILE is not usable" in done.stderr
    assert _REASON in done.stderr


def test_profile_init_refuses_a_name_that_ends_in_claude_and_creates_nothing(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    before = git(root, "status", "--porcelain")

    done = run_module(
        ["profile-init"],
        {PROFILES_VARIABLE: str(root), "PROFILE": _NAME, "FROM": PROFILE},
    )

    assert done.returncode == 1, done.stdout
    assert done.stdout == ""
    assert "PROFILE is not usable" in done.stderr
    assert _REASON in done.stderr
    assert not (root / "profiles" / _NAME).exists()
    assert git(root, "status", "--porcelain") == before


def test_a_folder_that_ends_in_claude_is_not_listed_as_a_profile(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE, _NAME))

    assert select_module().known_profiles(str(root)) == (PROFILE,)
