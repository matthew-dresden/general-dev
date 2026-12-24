"""A display name and an AWS account name are one line of text, by one rule, wherever it
is asked.

The loader asks `single_line_problem` of both: not blank, no space at either end, and
only characters that print. A renderer re-checks what it writes because `Profile` is a
plain record that anything can build, and it must re-check with the same rule, not a
weaker one, or a record the loader refuses (a blank name, a name with a leading space)
could still be written.

Every case is run twice: through the loader, as a document, and through the renderer, as
a record built by hand. A value is accepted by both or refused by both.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from profile_support import (
    FIXTURE,
    changed,
    fixture_document,
    mentioning,
    problems_of,
    profile_module,
    write_profile,
)

_DISPLAY_NAME = ("github", "accounts", "work-user", "name")
_AWS_ACCOUNT_NAME = ("aws", "profiles", "example-dev", "account_name")

_MARKER = "Marker"

# What a person might put in a name that is not one line of printable text.
_REFUSED = {
    "newline": f"{_MARKER}\nName",
    "line separator": f"{_MARKER}\u2028Name",
    "paragraph separator": f"{_MARKER}\u2029Name",
    "nul": f"{_MARKER}\x00Name",
    "tab": f"{_MARKER}\tName",
    "escape": f"{_MARKER}\x1bName",
    "next line": f"{_MARKER}\x85Name",
    "zero-width space": f"{_MARKER}\u200bName",
    "no-break space": f"{_MARKER}\xa0Name",
    "blank": "",
    "only spaces": "   ",
    "leading space": f" {_MARKER}Name",
    "trailing space": f"{_MARKER}Name ",
}

_ACCEPTED = {
    "plain": "Jane Doe",
    "accents": "Zoë Ünï",
    "inner double space": "A  B",
    "quote": 'Jane "JD" Doe',
    "apostrophe": "O'Brien",
    "hash and semicolon": "A#B;C",
}


def load_profile(path: Path) -> Any:
    return profile_module().load_profile(path)


def _profile() -> Any:
    return load_profile(FIXTURE)


def _record_with_display_name(name: str) -> Any:
    profile = _profile()
    github = profile.github
    accounts = tuple(
        dataclasses.replace(account, name=name)
        if account.username == "work-user"
        else account
        for account in github.accounts
    )
    return dataclasses.replace(
        profile, github=dataclasses.replace(github, accounts=accounts)
    )


def _record_with_aws_account_name(name: str) -> Any:
    profile = _profile()
    first = dataclasses.replace(profile.aws.profiles[0], account_name=name)
    aws = dataclasses.replace(profile.aws, profiles=(first, *profile.aws.profiles[1:]))
    return dataclasses.replace(profile, aws=aws)


def _render_display_name(profile: Any) -> str:
    text: str = "".join(profile_module("render_git").render_identity(profile).values())
    return text


def _render_aws_account_name(profile: Any) -> str:
    text: str = profile_module("render_aws").render_aws_config(profile)
    return text


_FIELDS: dict[
    str, tuple[tuple[str, ...], Callable[[str], Any], Callable[[Any], str]]
] = {
    "the display name of an account": (
        _DISPLAY_NAME,
        _record_with_display_name,
        _render_display_name,
    ),
    "the account name of an AWS profile": (
        _AWS_ACCOUNT_NAME,
        _record_with_aws_account_name,
        _render_aws_account_name,
    ),
}


@pytest.mark.parametrize("field", _FIELDS)
@pytest.mark.parametrize("value", _REFUSED.values(), ids=_REFUSED)
def test_the_loader_refuses_a_name_that_is_not_one_line_and_does_not_repeat_it(
    tmp_path: Path, field: str, value: str
) -> None:
    path, _, _ = _FIELDS[field]

    problems = problems_of(tmp_path, changed(fixture_document(), (path, value)))

    assert mentioning(problems, path[-1]), problems
    assert all(_MARKER not in problem for problem in problems), problems


@pytest.mark.parametrize("field", _FIELDS)
@pytest.mark.parametrize("value", _REFUSED.values(), ids=_REFUSED)
def test_a_renderer_refuses_the_same_name_in_a_record_it_was_handed(
    field: str, value: str
) -> None:
    _, build, render = _FIELDS[field]

    with pytest.raises(profile_module("model").RenderError) as raised:
        render(build(value))

    assert _MARKER not in str(raised.value)


@pytest.mark.parametrize("field", _FIELDS)
@pytest.mark.parametrize("value", _ACCEPTED.values(), ids=_ACCEPTED)
def test_the_loader_and_a_renderer_both_accept_a_name_that_is_one_line(
    tmp_path: Path, field: str, value: str
) -> None:
    path, build, render = _FIELDS[field]

    load_profile(
        write_profile(tmp_path, changed(fixture_document(), (path, value)), "demo")
    )

    assert render(build(value))
