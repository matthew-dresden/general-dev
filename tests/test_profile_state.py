"""`desired_state` and `diff`: what a profile declares, and how a container differs from it.

The desired state holds names and nothing else: the names of the secrets, the AWS profiles the Mac
exports, the accounts `gh` and git are signed in as, the account each scope commits as, the Claude
provider, the bundles and the ref of the tooling the container is built with, and the paths of
the files the push manages. The `actual` side is the same type, collected
from a container by a later unit. `diff` says what the push would add, change and remove, again by
name only, so a report of a difference never holds a value. The bundles are the one section whose
actual side can be unknown: a container built before the build recorded them holds no record, and
that is a state of its own, neither none nor every bundle.
"""

from __future__ import annotations

import dataclasses
import json
import uuid
from typing import Any

import pytest
from profile_support import changed, fixture_document, golden, profile_module


def _profile(*edits: tuple[tuple[str, ...], object]) -> Any:
    return profile_module().parse_profile(changed(fixture_document(), *edits), name="demo")


def _empty_state() -> Any:
    return profile_module().State(
        secrets=frozenset(),
        aws_export=frozenset(),
        gh_accounts=frozenset(),
        git_accounts=frozenset(),
        identity={},
        provider=None,
        bundles=frozenset(),
        tool={},
        files=frozenset(),
        legacy_layout=False,
    )


def _as_json(state: Any) -> dict[str, Any]:
    return {
        "secrets": sorted(state.secrets),
        "aws_export": sorted(state.aws_export),
        "gh_accounts": sorted(state.gh_accounts),
        "git_accounts": sorted(state.git_accounts),
        "identity": dict(sorted(state.identity.items())),
        "provider": state.provider,
        "bundles": None if state.bundles is None else sorted(state.bundles),
        "tool": dict(sorted(state.tool.items())),
        "files": sorted(state.files),
    }


def _entries(found: Any) -> list[tuple[str, str]]:
    return [(entry.section, entry.name) for entry in found]


def _assign(target: object, attribute: str, value: object) -> None:
    setattr(target, attribute, value)


# ---------------------------------------------------------------------------
# the desired state
# ---------------------------------------------------------------------------


def test_the_desired_state_of_the_fixture_is_the_golden_one() -> None:
    state = profile_module().desired_state(_profile())

    assert _as_json(state) == json.loads(golden("desired-state.json"))


def test_the_state_is_made_of_names_only() -> None:
    document = fixture_document()
    state = profile_module().desired_state(_profile())
    text = repr(state)

    values = [
        document["github"]["accounts"]["personal-user"]["email"],
        document["github"]["accounts"]["work-user"]["email"],
        document["github"]["accounts"]["personal-user"]["name"],
        document["secrets"]["ZAI_API_KEY"]["service"],
        document["aws"]["profiles"]["example-dev"]["sso_start_url"],
        document["aws"]["profiles"]["example-dev"]["account_id"],
        document["aws"]["profiles"]["example-dev"]["role_name"],
    ]
    for value in values:
        assert value not in text, value


def test_a_state_holds_what_a_push_compares_and_nothing_about_the_image() -> None:
    """Every field is a set of names, or a provider or a ref, that `diff` compares. A container's
    image is no part of a state: a push cannot change it, so no field records it."""
    names = [field.name for field in dataclasses.fields(profile_module().State)]

    assert names == [
        "secrets",
        "aws_export",
        "gh_accounts",
        "git_accounts",
        "identity",
        "provider",
        "bundles",
        "tool",
        "files",
    ]


def test_the_state_is_frozen_and_needs_every_field() -> None:
    module = profile_module()
    state = module.desired_state(_profile())

    with pytest.raises(dataclasses.FrozenInstanceError):
        _assign(state, "provider", "other")
    with pytest.raises(TypeError):
        module.State()


def test_the_same_profile_gives_an_equal_state() -> None:
    module = profile_module()

    assert module.desired_state(_profile()) == module.desired_state(_profile())


def test_a_profile_without_gh_has_no_gh_account_and_no_hosts_file() -> None:
    state = profile_module().desired_state(_profile((("github", "gh"), False)))

    assert state.gh_accounts == frozenset()
    assert ".config/gh/hosts.yml" not in state.files


def test_gh_signs_in_every_account_while_git_needs_only_the_ones_a_rule_uses() -> None:
    document = fixture_document()
    document["github"]["accounts"]["spare-user"] = {"name": "Spare", "email": "spare@example.com"}

    state = profile_module().desired_state(profile_module().parse_profile(document, name="demo"))

    assert "spare-user" in state.gh_accounts
    assert "spare-user" not in state.git_accounts
    assert state.git_accounts == {"personal-user", "work-user"}


def test_the_default_account_is_a_git_account_even_when_no_org_routes_to_it() -> None:
    state = profile_module().desired_state(_profile((("github", "orgs"), {})))

    assert state.git_accounts == {"personal-user"}
    assert state.identity == {"(default)": "personal-user"}


def test_each_org_has_an_identity_and_the_default_one_is_its_own_scope() -> None:
    orgs = {"alpha-org": "work-user", "beta-org": "personal-user"}

    state = profile_module().desired_state(_profile((("github", "orgs"), orgs)))

    assert dict(state.identity) == {"(default)": "personal-user", **orgs}


def test_the_default_scope_cannot_be_the_name_of_an_org() -> None:
    """The scope key is not a name GitHub allows, so no org can collide with it."""
    module = profile_module()

    assert module.DEFAULT_IDENTITY_SCOPE == "(default)"
    with pytest.raises(module.ProfileError):
        module.parse_profile(
            changed(fixture_document(), (("github", "orgs"), {"(default)": "work-user"})),
            name="demo",
        )


def test_the_managed_files_follow_what_the_profile_declares() -> None:
    state = profile_module().desired_state(
        _profile(
            (("aws", "profiles"), {}),
            (("aws", "export"), []),
            (("github", "orgs"), {}),
            (("github", "gh"), False),
        )
    )

    assert state.files == {
        "/etc/claude-code/managed-settings.json",
        ".config/git/config",
        ".config/git/profile-identity",
        ".git-credentials",
    }


def test_the_managed_files_include_one_identity_file_per_routed_account() -> None:
    orgs = {"alpha-org": "work-user", "beta-org": "work-user", "gamma-org": "personal-user"}

    state = profile_module().desired_state(_profile((("github", "orgs"), orgs)))

    assert {file for file in state.files if "identity-" in file} == {
        ".config/git/identity-work-user",
        ".config/git/identity-personal-user",
    }


def test_the_provider_is_the_profiles() -> None:
    module = profile_module()
    document = fixture_document()
    document["secrets"]["OPENROUTER_API_KEY"] = {"source": "keychain"}
    document["claude"]["provider"] = "openrouter"
    profile = module.parse_profile(document, name="demo")

    state = module.desired_state(profile)

    assert state.provider == profile.claude.provider == "openrouter"


@pytest.mark.parametrize(
    ("edits", "expected"),
    [
        pytest.param((), frozenset(profile_module("bundles").DEFAULT_BUNDLES), id="the default"),
        pytest.param(
            ((("bundles",), ["terraform", "aws"]),),
            frozenset({"aws", "terraform"}),
            id="a list, whatever its order",
        ),
        pytest.param(((("bundles",), []),), frozenset(), id="none: the core only"),
        pytest.param(((("bundles",), ["node"]),), frozenset({"node"}), id="an opt-in one"),
    ],
)
def test_the_bundles_of_the_desired_state_are_the_ones_the_profile_resolves_to(
    edits: tuple[tuple[tuple[str, ...], object], ...], expected: frozenset[str]
) -> None:
    profile = _profile(*edits)

    state = profile_module().desired_state(profile)

    assert state.bundles == expected
    assert state.bundles == frozenset(profile.bundles)


def test_a_profile_that_selects_no_bundle_wants_the_empty_set_and_not_an_unrecorded_one() -> None:
    state = profile_module().desired_state(_profile((("bundles",), [])))

    assert state.bundles is not None
    assert state.bundles == frozenset()


def test_the_tool_is_empty_without_a_ref_and_names_the_ref_with_one() -> None:
    module = profile_module()

    assert dict(module.desired_state(_profile()).tool) == {}
    assert dict(module.desired_state(_profile((("tool_ref",), "devcontainer--v2.0.0"))).tool) == {
        "ref": "devcontainer--v2.0.0"
    }


def test_the_secrets_and_exports_are_the_names_the_profile_lists() -> None:
    state = profile_module().desired_state(_profile())
    document = fixture_document()

    assert state.secrets == set(document["secrets"])
    assert state.aws_export == set(document["aws"]["export"])


def test_every_managed_file_path_is_home_relative_or_absolute_and_never_blank() -> None:
    state = profile_module().desired_state(_profile())

    assert all(path.strip() and "\n" not in path for path in state.files)
    absolute = {path for path in state.files if path.startswith("/")}
    assert absolute == {"/etc/claude-code/managed-settings.json"}


# ---------------------------------------------------------------------------
# the difference
# ---------------------------------------------------------------------------


def test_a_container_that_matches_has_no_difference() -> None:
    module = profile_module()
    state = module.desired_state(_profile())

    found = module.diff(state, state)

    assert found.is_empty
    assert (found.added, found.changed, found.removed) == ((), (), ())


def test_a_fresh_container_is_missing_everything_the_profile_declares() -> None:
    module = profile_module()
    desired = module.desired_state(_profile())

    found = module.diff(desired, _empty_state())

    assert found.changed == ()
    assert found.removed == ()
    assert _entries(found.added) == sorted(
        [
            *(("secrets", name) for name in desired.secrets),
            *(("aws.export", name) for name in desired.aws_export),
            *(("gh.accounts", name) for name in desired.gh_accounts),
            *(("git.accounts", name) for name in desired.git_accounts),
            *(("identity", scope) for scope in desired.identity),
            ("claude", "provider"),
            *(("bundles", name) for name in desired.bundles),
            *(("tool", name) for name in desired.tool),
            *(("files", path) for path in desired.files),
        ]
    )


def test_what_the_container_holds_and_the_profile_dropped_is_removed() -> None:
    module = profile_module()
    desired = module.desired_state(_profile())
    stale = dataclasses.replace(
        desired,
        secrets=desired.secrets | {"OLD_TOKEN"},
        aws_export=desired.aws_export | {"old-profile"},
        gh_accounts=desired.gh_accounts | {"old-user"},
        git_accounts=desired.git_accounts | {"old-user"},
        identity={**desired.identity, "old-org": "old-user"},
        bundles=desired.bundles | {"node"},
        tool={"ref": "devcontainer--v1.0.0"},
        files=desired.files | {".config/old", "/etc/old.json"},
    )

    found = module.diff(desired, stale)

    assert found.added == () and found.changed == ()
    assert _entries(found.removed) == sorted(
        [
            ("secrets", "OLD_TOKEN"),
            ("aws.export", "old-profile"),
            ("gh.accounts", "old-user"),
            ("git.accounts", "old-user"),
            ("identity", "old-org"),
            ("bundles", "node"),
            ("tool", "ref"),
            ("files", ".config/old"),
            ("files", "/etc/old.json"),
        ]
    )


def test_a_scope_that_commits_as_another_account_is_changed_not_added() -> None:
    module = profile_module()
    desired = module.desired_state(_profile())
    drifted = dataclasses.replace(
        desired, identity={**desired.identity, "example-org": "personal-user"}
    )

    found = module.diff(desired, drifted)

    assert _entries(found.changed) == [("identity", "example-org")]
    assert found.added == () and found.removed == ()


def test_a_different_provider_and_a_different_ref_are_changes() -> None:
    module = profile_module()
    desired = module.desired_state(_profile((("tool_ref",), "devcontainer--v2.0.0")))
    drifted = dataclasses.replace(
        desired,
        provider="zai",
        tool={"ref": "devcontainer--v1.0.0"},
    )

    found = module.diff(desired, drifted)

    assert _entries(found.changed) == [("claude", "provider"), ("tool", "ref")]
    assert found.added == () and found.removed == ()


def test_a_container_with_no_provider_is_missing_it_rather_than_changed() -> None:
    module = profile_module()
    desired = module.desired_state(_profile())

    found = module.diff(desired, dataclasses.replace(desired, provider=None))

    assert _entries(found.added) == [("claude", "provider")]
    assert found.changed == ()


def test_a_different_set_of_bundles_is_added_and_removed_by_name() -> None:
    module = profile_module()
    desired = module.desired_state(_profile((("bundles",), ["aws", "terraform"])))
    actual = dataclasses.replace(desired, bundles=frozenset({"aws", "azure"}))

    found = module.diff(desired, actual)

    assert _entries(found.added) == [("bundles", "terraform")]
    assert _entries(found.removed) == [("bundles", "azure")]
    assert found.changed == ()


def test_a_container_that_holds_the_bundles_the_profile_selects_has_no_difference_in_them() -> None:
    module = profile_module()
    desired = module.desired_state(_profile((("bundles",), ["aws", "terraform"])))

    found = module.diff(
        desired, dataclasses.replace(desired, bundles=frozenset(["terraform", "aws"]))
    )

    assert found.is_empty


def test_a_container_built_with_no_bundle_is_missing_each_one_the_profile_selects() -> None:
    module = profile_module()
    desired = module.desired_state(_profile((("bundles",), ["aws", "terraform"])))

    found = module.diff(desired, dataclasses.replace(desired, bundles=frozenset()))

    assert _entries(found.added) == [("bundles", "aws"), ("bundles", "terraform")]
    assert found.removed == () and found.changed == ()


def test_bundles_that_were_never_recorded_are_one_change_and_not_each_bundle_added() -> None:
    """None is not an empty set: the container may hold every bundle the profile selects, and the
    state has no way to say so. One entry, under a name that is no bundle, says it."""
    module = profile_module()
    desired = module.desired_state(_profile())

    found = module.diff(desired, dataclasses.replace(desired, bundles=None))

    assert module.state.NOT_RECORDED == "(not recorded)"
    assert _entries(found.changed) == [("bundles", "(not recorded)")]
    assert found.added == () and found.removed == ()


def test_not_recorded_is_one_change_whichever_side_holds_it() -> None:
    module = profile_module()
    desired = module.desired_state(_profile())
    unrecorded = dataclasses.replace(desired, bundles=None)

    assert _entries(module.diff(unrecorded, desired).changed) == [("bundles", "(not recorded)")]
    assert module.diff(unrecorded, unrecorded).is_empty


def test_a_different_ref_is_a_change_named_ref_and_the_ref_is_in_no_entry() -> None:
    module = profile_module()
    wanted = f"devcontainer--v{uuid.uuid4().hex[:6]}"
    held = f"devcontainer--v{uuid.uuid4().hex[:6]}"
    desired = module.desired_state(_profile((("tool_ref",), wanted)))

    found = module.diff(desired, dataclasses.replace(desired, tool={"ref": held}))

    assert _entries(found.changed) == [("tool", "ref")]
    assert found.added == () and found.removed == ()
    assert wanted not in repr(found) and held not in repr(found)


def test_a_ref_only_the_profile_holds_is_added_and_one_only_the_container_holds_is_removed() -> (
    None
):
    module = profile_module()
    pinned = module.desired_state(_profile((("tool_ref",), "devcontainer--v2.0.0")))
    unpinned = module.desired_state(_profile())

    assert _entries(module.diff(pinned, unpinned).added) == [("tool", "ref")]
    assert _entries(module.diff(unpinned, pinned).removed) == [("tool", "ref")]
    assert module.diff(pinned, pinned).is_empty


def test_the_difference_names_what_differs_and_never_a_value() -> None:
    module = profile_module()
    desired = module.desired_state(_profile())
    other_account = f"account-{uuid.uuid4().hex}"
    other_provider = f"provider-{uuid.uuid4().hex}"
    actual = dataclasses.replace(
        desired,
        identity={**desired.identity, "example-org": other_account},
        provider=other_provider,
        secrets=desired.secrets | {"NAME_ONLY"},
    )

    found = module.diff(desired, actual)

    text = repr(found)
    for value in (other_account, other_provider, "work-user", "anthropic-oauth"):
        assert value not in text, value
    assert {field.name for field in dataclasses.fields(module.Entry)} == {"section", "name"}


def test_the_entries_come_back_in_one_order_whatever_order_the_input_was_built_in() -> None:
    module = profile_module()
    desired = module.desired_state(_profile())
    names = [f"SECRET_{index}" for index in range(8)]
    forward = dataclasses.replace(_empty_state(), secrets=frozenset(names))
    backward = dataclasses.replace(_empty_state(), secrets=frozenset(reversed(names)))

    first = module.diff(forward, desired)
    second = module.diff(backward, desired)

    assert first == second
    assert _entries(first.added) == sorted(_entries(first.added))
    assert _entries(first.removed) == sorted(_entries(first.removed))


def test_the_difference_in_one_direction_is_the_other_directions_opposite() -> None:
    module = profile_module()
    desired = module.desired_state(_profile())
    actual = dataclasses.replace(
        desired,
        secrets=desired.secrets | {"EXTRA"},
        identity={**desired.identity, "example-org": "personal-user"},
        files=desired.files - {".aws/config"},
    )

    forward = module.diff(desired, actual)
    backward = module.diff(actual, desired)

    assert forward.added == backward.removed
    assert forward.removed == backward.added
    assert forward.changed == backward.changed


def test_the_layout_from_before_bundles_is_a_fact_of_the_image_and_no_difference() -> None:
    """Only a container can be of that layout, so a profile never declares it: the desired state
    holds `False`, and `diff` does not compare the flag in either direction, since a push cannot
    change an image."""
    module = profile_module()
    desired = module.desired_state(_profile())
    legacy = dataclasses.replace(desired, legacy_layout=True)

    assert desired.legacy_layout is False
    assert module.diff(desired, legacy).is_empty
    assert module.diff(legacy, desired).is_empty


def test_every_entry_belongs_to_a_known_section() -> None:
    module = profile_module()
    desired = module.desired_state(_profile())

    found = module.diff(desired, _empty_state())

    sections = {entry.section for entry in (*found.added, *found.changed, *found.removed)}
    assert sections <= set(module.SECTIONS)
    assert set(module.SECTIONS) == {
        "secrets",
        "aws.export",
        "gh.accounts",
        "git.accounts",
        "identity",
        "claude",
        "bundles",
        "tool",
        "files",
    }


def test_the_difference_is_a_frozen_value() -> None:
    module = profile_module()
    found = module.diff(module.desired_state(_profile()), _empty_state())

    with pytest.raises(dataclasses.FrozenInstanceError):
        _assign(found, "added", ())
    with pytest.raises(dataclasses.FrozenInstanceError):
        _assign(found.added[0], "name", "x")
    assert not found.is_empty
