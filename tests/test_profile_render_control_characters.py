"""A renderer refuses a control character in text it writes into a line of a
configuration file.

`load_profile` refuses such a value, so a loaded profile never holds one. But `Profile`
is a plain frozen record that anything can build, and a renderer that trusted it would
let a newline in a name end the line it was written on and start another:
`[includeIf ...]` or a second `[profile ...]` block written by whoever built the record.
So the line-based renderers check what they interpolate, and these cases build the
records directly, with no loader in front of them.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from profile_support import FIXTURE, profile_module

_CONTROL_CHARACTERS = ["\n", "\r", "\t", "\x00", "\x1b", "\x7f", "\x85"]


def _profile() -> Any:
    return profile_module().load_profile(FIXTURE)


def _with_account(profile: Any, **changes: str) -> Any:
    github = profile.github
    accounts = tuple(
        dataclasses.replace(account, **changes)
        if account.username == "work-user"
        else account
        for account in github.accounts
    )
    return dataclasses.replace(
        profile, github=dataclasses.replace(github, accounts=accounts)
    )


@pytest.mark.parametrize("character", _CONTROL_CHARACTERS, ids=repr)
@pytest.mark.parametrize("field", ["name", "email"])
def test_an_account_name_or_email_with_a_control_character_is_not_rendered(
    character: str, field: str
) -> None:
    module = profile_module("render_git")
    profile = _with_account(
        _profile(), **{field: f"x{character}[include]\n\tpath = /etc/passwd"}
    )

    with pytest.raises(profile_module("model").RenderError, match="control character"):
        module.render_identity(profile)


@pytest.mark.parametrize("character", _CONTROL_CHARACTERS, ids=repr)
def test_an_organization_with_a_control_character_is_not_rendered(
    character: str,
) -> None:
    module = profile_module("render_git")
    profile = _profile()
    route = dataclasses.replace(
        profile.github.orgs[0], org=f"org{character}[credential]"
    )
    github = dataclasses.replace(profile.github, orgs=(route,))
    profile = dataclasses.replace(profile, github=github)

    with pytest.raises(profile_module("model").RenderError, match="control character"):
        module.render_identity(profile)
    with pytest.raises(profile_module("model").RenderError, match="control character"):
        module.render_credential_config(profile)


@pytest.mark.parametrize("character", _CONTROL_CHARACTERS, ids=repr)
def test_a_default_account_name_with_a_control_character_is_not_rendered(
    character: str,
) -> None:
    module = profile_module("render_git")
    profile = _profile()
    github = dataclasses.replace(profile.github, default=f"someone{character}[user]")
    profile = dataclasses.replace(profile, github=github)

    with pytest.raises(profile_module("model").RenderError, match="control character"):
        module.render_credential_config(profile)


@pytest.mark.parametrize("character", _CONTROL_CHARACTERS, ids=repr)
@pytest.mark.parametrize(
    "field",
    [
        "name",
        "sso_start_url",
        "sso_region",
        "account_name",
        "account_id",
        "role_name",
        "region",
    ],
)
def test_an_aws_profile_field_with_a_control_character_is_not_rendered(
    character: str, field: str
) -> None:
    module = profile_module("render_aws")
    profile = _profile()
    first = dataclasses.replace(
        profile.aws.profiles[0], **{field: f"x{character}[profile evil]"}
    )
    aws = dataclasses.replace(profile.aws, profiles=(first, *profile.aws.profiles[1:]))
    profile = dataclasses.replace(profile, aws=aws)

    with pytest.raises(profile_module("model").RenderError, match="control character"):
        module.render_aws_config(profile)


def test_the_error_names_the_field_and_does_not_repeat_the_value() -> None:
    module = profile_module("render_git")
    profile = _with_account(_profile(), name="Distinct Person\n[include]")

    with pytest.raises(profile_module("model").RenderError) as raised:
        module.render_identity(profile)

    assert "Distinct Person" not in str(raised.value)
    assert "name" in str(raised.value)


def test_text_with_no_control_character_renders_as_it_always_did() -> None:
    profile = _with_account(_profile(), name='Quote " Person; #1')

    files = profile_module("render_git").render_identity(profile)

    assert 'name = "Quote \\" Person; #1"' in "".join(files.values())
