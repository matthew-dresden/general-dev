"""A renderer re-checks every identifier it writes with the rules the loader checks it
by.

`Profile` is a plain frozen record that anything can build, so a renderer cannot take
for granted that the loader ran. A newline is not the only way to write something that
is not a name: an organization called `x"] helper = !echo INJECTED #` closes the
`[credential "..."]` header it is put in and adds a line of its own, and an account
called `x/../../../.bashrc` is written into a path. So each renderer asks the loader's
own format rules (`gd_kit.profile.fields`) about each name before it writes it, and
refuses one that fails with `RenderError`, naming the field and never the value. Free
text, which the loader accepts as one printable line, is refused when it holds any
character that does not print, a control character or a line separator or a space that
is not a space.

Every case builds the record directly, with no loader in front of the renderer.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from profile_support import FIXTURE, profile_module

_INJECTED = "INJECTED"


def _profile() -> Any:
    return profile_module().load_profile(FIXTURE)


def _error() -> type[Exception]:
    error: type[Exception] = profile_module("model").RenderError
    return error


def _with_orgs(profile: Any, org: str, account: str | None = None) -> Any:
    route = dataclasses.replace(
        profile.github.orgs[0],
        org=org,
        account=profile.github.orgs[0].account if account is None else account,
    )
    return dataclasses.replace(
        profile, github=dataclasses.replace(profile.github, orgs=(route,))
    )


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


def _with_aws(profile: Any, **changes: str) -> Any:
    first = dataclasses.replace(profile.aws.profiles[0], **changes)
    aws = dataclasses.replace(profile.aws, profiles=(first, *profile.aws.profiles[1:]))
    return dataclasses.replace(profile, aws=aws)


_BAD_ORGANIZATIONS = [
    'x"] helper = !echo INJECTED #',
    "a/../b",
    "a b",
    "-leading",
    "trailing-",
    "a--b",
    "a_b",
    "x" * 40,
    "",
]


@pytest.mark.parametrize("org", _BAD_ORGANIZATIONS, ids=repr)
def test_an_organization_that_is_not_an_organization_name_is_not_rendered(
    org: str,
) -> None:
    git = profile_module("render_git")
    profile = _with_orgs(_profile(), org)

    for render in (git.render_credential_config, git.render_identity):
        with pytest.raises(_error()) as raised:
            render(profile)
        assert "organization" in str(raised.value)
        assert _INJECTED not in str(raised.value)


_BAD_ACCOUNTS = [
    "x/../../../.bashrc",
    'x"; echo INJECTED; "',
    "a b",
    "../x",
    "x\nname",
    "-x",
    "x" * 40,
    "",
]


@pytest.mark.parametrize("account", _BAD_ACCOUNTS, ids=repr)
def test_an_account_that_is_not_a_user_name_is_not_rendered_as_a_route_or_a_path(
    account: str,
) -> None:
    git = profile_module("render_git")
    profile = _with_orgs(_profile(), "example-org", account)

    for render in (git.render_credential_config, git.render_identity):
        with pytest.raises(_error()) as raised:
            render(profile)
        assert _INJECTED not in str(raised.value)
        assert "../" not in str(raised.value)


@pytest.mark.parametrize("account", _BAD_ACCOUNTS, ids=repr)
def test_a_default_that_is_not_a_user_name_is_not_rendered(account: str) -> None:
    profile = _profile()
    profile = dataclasses.replace(
        profile, github=dataclasses.replace(profile.github, default=account)
    )

    with pytest.raises(_error()) as raised:
        profile_module("render_git").render_credential_config(profile)

    assert "default account" in str(raised.value)
    assert _INJECTED not in str(raised.value)


def test_an_account_whose_name_is_a_path_is_not_written_into_one() -> None:
    profile = _with_account(_profile(), username="x/../../../.bashrc")
    github = profile.github
    route = dataclasses.replace(github.orgs[0], account="x/../../../.bashrc")
    profile = dataclasses.replace(
        profile, github=dataclasses.replace(github, orgs=(route,))
    )

    with pytest.raises(_error()):
        profile_module("render_git").render_identity(profile)


@pytest.mark.parametrize("account", _BAD_ACCOUNTS, ids=repr)
def test_the_path_of_an_identity_file_is_not_made_for_a_name_that_is_not_a_user_name(
    account: str,
) -> None:
    with pytest.raises(_error()) as raised:
        profile_module("render_git").account_identity_path(account)

    assert _INJECTED not in str(raised.value)
    assert "../" not in str(raised.value)


def test_the_paths_a_profile_renders_are_not_listed_for_a_route_to_a_bad_account() -> (
    None
):
    profile = _with_orgs(_profile(), "example-org", "x/../../../.bashrc")

    with pytest.raises(_error()):
        profile_module("render_git").identity_paths(profile)


_UNPRINTABLE = {
    "line separator": "\u2028",
    "paragraph separator": "\u2029",
    "no-break space": "\xa0",
    "zero-width space": "\u200b",
    "tab": "\t",
    "escape": "\x1b",
}


@pytest.mark.parametrize("character", _UNPRINTABLE.values(), ids=_UNPRINTABLE.keys())
def test_a_display_name_with_any_character_that_does_not_print_is_not_rendered(
    character: str,
) -> None:
    profile = _with_account(_profile(), name=f"Some{character}Person")

    with pytest.raises(_error(), match="control character") as raised:
        profile_module("render_git").render_identity(profile)

    assert "Some" not in str(raised.value)


@pytest.mark.parametrize(
    "email", ["not an address", "a@b", "x\n@example.com", "", "a@@example.com"]
)
def test_an_email_that_is_not_an_address_is_not_rendered(email: str) -> None:
    profile = _with_account(_profile(), email=email)

    with pytest.raises(_error()) as raised:
        profile_module("render_git").render_identity(profile)

    assert "email" in str(raised.value)


_BAD_AWS_FIELDS = [
    ("name", "x] [profile evil"),
    ("name", "a b"),
    ("name", "-x"),
    ("name", ""),
    ("sso_start_url", "ftp://example.com"),
    ("sso_start_url", "http://example.com/start"),
    ("sso_start_url", "https://exa mple.com"),
    ("sso_region", "US-EAST-1"),
    ("region", "eu-west"),
    ("account_id", "12345"),
    ("account_id", "1234567890ab"),
    ("role_name", "bad role"),
    ("role_name", "x" * 65),
]


@pytest.mark.parametrize(
    ("field", "value"), _BAD_AWS_FIELDS, ids=lambda item: repr(item)
)
def test_an_aws_field_that_fails_the_loaders_format_is_not_rendered(
    field: str, value: str
) -> None:
    profile = _with_aws(_profile(), **{field: value})

    with pytest.raises(_error()) as raised:
        profile_module("render_aws").render_aws_config(profile)

    assert field in str(raised.value)
    assert value.strip() == "" or value not in str(raised.value)


@pytest.mark.parametrize("character", _UNPRINTABLE.values(), ids=_UNPRINTABLE.keys())
def test_an_aws_account_name_with_any_character_that_does_not_print_is_not_rendered(
    character: str,
) -> None:
    profile = _with_aws(_profile(), account_name=f"Some{character}Account")

    with pytest.raises(_error(), match="control character"):
        profile_module("render_aws").render_aws_config(profile)


@pytest.mark.parametrize("output", ["xml", "JSON", "", "json\nregion = evil"])
def test_an_output_format_that_is_not_one_of_the_formats_is_not_rendered(
    output: str,
) -> None:
    profile = _profile()
    profile = dataclasses.replace(
        profile, aws=dataclasses.replace(profile.aws, output=output)
    )

    with pytest.raises(_error()) as raised:
        profile_module("render_aws").render_aws_config(profile)

    assert "aws.output" in str(raised.value)


@pytest.mark.parametrize(
    "name",
    ["x] [profile evil", "INJECTED\n[default]", "a" * 200, "\x1b[31mred", ""],
    ids=["bracket", "newline", "long", "escape", "empty"],
)
def test_an_aws_profile_with_no_output_format_is_refused_without_repeating_its_name(
    name: str,
) -> None:
    profile = _with_aws(_profile(), name=name)
    profile = dataclasses.replace(
        profile, aws=dataclasses.replace(profile.aws, output=None)
    )

    with pytest.raises(_error(), match="aws.output") as raised:
        profile_module("render_aws").render_aws_config(profile)

    message = str(raised.value)
    assert name.strip() == "" or name not in message
    assert "INJECTED" not in message
    assert repr(name) not in message


def test_a_profile_with_no_aws_profile_needs_no_output_format() -> None:
    profile = _profile()
    profile = dataclasses.replace(
        profile, aws=dataclasses.replace(profile.aws, profiles=(), output=None)
    )

    assert profile_module("render_aws").render_aws_config(profile) == ""


def test_a_profile_the_loader_accepts_still_renders_everywhere() -> None:
    profile = _profile()

    assert profile_module("render_git").render_credential_config(profile)
    assert profile_module("render_git").render_identity(profile)
    assert profile_module("render_aws").render_aws_config(profile)
