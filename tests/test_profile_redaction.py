"""A profile holds names only, so the error for a bad profile never repeats what the
profile holds.

A person who pastes a token into the wrong field is told which field is wrong, and the
line that tells them must not become the second place the token is written: a validation
error reaches CI logs and terminals. Two rules keep it out:

- A problem with a value names the field and the rule and does not repeat the value. The
  path in the line says where to look.
- A key a person chose, such as an account name or an unknown key, is named in the line,
  because a mapping needs its keys to be read, and is replaced by `<redacted>` when it
  looks like a credential, as the kit's own scanner decides.

And a string that looks like a credential is a problem wherever it sits, even in a field
that would otherwise accept it, since a profile has nowhere to put a secret: every
credential-bearing detector of `gd_kit.secrets_scan` is run over every string of the
document, keys included. The detectors that find data a profile legitimately holds (an
SSO portal URL, an account number) are not run.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from gd_kit import secrets_scan
from profile_support import (
    ACCOUNT_ID_DEV,
    FIXTURE,
    changed,
    fixture_document,
    load,
    mentioning,
    problems_of,
    profile_module,
)


def _token() -> str:
    """A string the GitHub token detector matches, built for this case and never
    stored."""
    prefix = secrets_scan.SAMPLE_PREFIXES["github-token"][0]
    return f"{prefix}{uuid.uuid4().hex}{uuid.uuid4().hex[:8]}"


def _marker() -> str:
    """A value no field accepts, not shaped like a credential, and unique to the
    case."""
    return f"Bad_{uuid.uuid4().hex}!\n"


def _with_key(
    document: dict[str, Any], path: tuple[str, ...], key: str, value: object
) -> Any:
    result = copy.deepcopy(document)
    node: Any = result
    for step in path:
        node = node[step]
    node[key] = value
    return result


# ---------------------------------------------------------------------------
# the redaction helper
# ---------------------------------------------------------------------------


def test_text_that_looks_like_a_credential_is_quoted_as_redacted() -> None:
    module = profile_module("redaction")
    token = _token()

    quoted = module.quoted(token)

    assert token not in quoted
    assert "redacted" in quoted


def test_ordinary_text_is_quoted_as_itself() -> None:
    assert profile_module("redaction").quoted("work-user") == "'work-user'"


def test_a_credential_is_named_by_the_detector_that_found_it() -> None:
    module = profile_module("redaction")

    assert module.credential_kind(_token()) == "GitHub token"
    assert module.credential_kind("work-user") is None


def _data_a_profile_holds() -> list[str]:
    """An SSO portal URL, an account number and an instance id, each built for this
    case.

    The repository's own secret scan refuses all three as tracked text, so none is
    written out.
    """
    unique = uuid.uuid4().hex
    return [
        f"https://d-{unique[:10]}.awsapps" + ".com/start",
        ACCOUNT_ID_DEV,
        f"i-{unique[:17]}",
        "https://example-sso.identitycenter.example.com/start",
    ]


def test_data_a_profile_legitimately_holds_is_not_a_credential() -> None:
    module = profile_module("redaction")

    for text in _data_a_profile_holds():
        assert module.credential_kind(text) is None, text


def test_the_scrub_replaces_the_quoted_value_in_a_message_and_only_that() -> None:
    module = profile_module("redaction")
    token = _token()

    scrubbed = module.scrub(f"{token!r} is not a valid name; it must match x", token)

    assert token not in scrubbed
    assert scrubbed.endswith("is not a valid name; it must match x")
    assert module.scrub("nothing to scrub", token) == "nothing to scrub"


# ---------------------------------------------------------------------------
# a value is never repeated
# ---------------------------------------------------------------------------

_ACCOUNT = ("github", "accounts", "work-user")
_AWS = ("aws", "profiles", "example-dev")

_VALUE_PATHS: list[tuple[str, ...]] = [
    ("schema",),
    ("github", "default"),
    ("github", "orgs", "example-org"),
    (*_ACCOUNT, "name"),
    (*_ACCOUNT, "email"),
    ("secrets", "EXAMPLE_API_TOKEN", "source"),
    ("secrets", "ZAI_API_KEY", "service"),
    ("secrets", "ZAI_API_KEY", "account"),
    (*_AWS, "sso_start_url"),
    (*_AWS, "sso_region"),
    (*_AWS, "account_id"),
    (*_AWS, "account_name"),
    (*_AWS, "role_name"),
    (*_AWS, "region"),
    ("aws", "output"),
    ("claude", "provider"),
]


@pytest.mark.parametrize(
    "path", _VALUE_PATHS, ids=[".".join(path) for path in _VALUE_PATHS]
)
def test_a_bad_value_is_refused_without_being_repeated(
    tmp_path: Path, path: tuple[str, ...]
) -> None:
    marker = _marker()

    problems = problems_of(tmp_path, changed(fixture_document(), (path, marker)))

    assert mentioning(problems, path[-1]), problems
    assert all(marker.strip() not in problem for problem in problems), problems


_LIST_CASES: list[tuple[str, Callable[[str], dict[str, Any]]]] = [
    (
        "aws.export",
        lambda marker: changed(fixture_document(), (("aws", "export"), [marker])),
    ),
    (
        "claude.bedrock.aws_profile",
        lambda marker: changed(
            fixture_document(),
            (
                ("claude",),
                {
                    "provider": "bedrock",
                    "bedrock": {"aws_profile": marker, "region": "us-east-1"},
                },
            ),
        ),
    ),
    (
        "engine.instance",
        lambda marker: changed(fixture_document(), (("engine",), {"instance": marker})),
    ),
]


@pytest.mark.parametrize(
    ("where", "build"), _LIST_CASES, ids=[case[0] for case in _LIST_CASES]
)
def test_a_bad_list_item_or_name_is_refused_without_being_repeated(
    tmp_path: Path, where: str, build: Callable[[str], dict[str, Any]]
) -> None:
    marker = _marker()

    problems = problems_of(tmp_path, build(marker))

    assert mentioning(problems, where), problems
    assert all(marker.strip() not in problem for problem in problems), problems


def test_a_repeated_list_item_does_not_echo_a_credential_shaped_name(
    tmp_path: Path,
) -> None:
    token = _token()
    document = changed(fixture_document(), (("aws", "export"), [token, token]))

    problems = problems_of(tmp_path, document)

    assert all(token not in problem for problem in problems), problems
    assert mentioning(problems, "aws.export", "more than once")


# ---------------------------------------------------------------------------
# credential-shaped text is a problem wherever it sits, and is never repeated
# ---------------------------------------------------------------------------

_TEXT_PATHS: list[tuple[str, ...]] = [
    (*_ACCOUNT, "name"),
    ("secrets", "ZAI_API_KEY", "service"),
    ("secrets", "ZAI_API_KEY", "account"),
    (*_AWS, "account_name"),
    (*_AWS, "role_name"),
]


@pytest.mark.parametrize(
    "path", _TEXT_PATHS, ids=[".".join(path) for path in _TEXT_PATHS]
)
def test_a_credential_in_free_text_is_a_problem_and_is_not_repeated(
    tmp_path: Path, path: tuple[str, ...]
) -> None:
    token = _token()

    problems = problems_of(tmp_path, changed(fixture_document(), (path, token)))

    assert mentioning(problems, path[-1], "looks like a credential"), problems
    assert all(token not in problem for problem in problems), problems


def test_a_credential_in_the_path_of_an_sso_url_is_a_problem(tmp_path: Path) -> None:
    token = _token()
    url = f"https://example-sso.identitycenter.example.com/start/{token}"

    problems = problems_of(
        tmp_path, changed(fixture_document(), ((*_AWS, "sso_start_url"), url))
    )

    assert mentioning(problems, "sso_start_url", "looks like a credential"), problems
    assert all(token not in problem for problem in problems), problems


def test_a_credential_in_an_email_is_a_problem(tmp_path: Path) -> None:
    token = _token()

    problems = problems_of(
        tmp_path,
        changed(fixture_document(), ((*_ACCOUNT, "email"), f"{token}@example.com")),
    )

    assert mentioning(problems, "email", "looks like a credential"), problems
    assert all(token not in problem for problem in problems), problems


def test_a_problem_names_the_kind_of_credential_and_not_its_text(
    tmp_path: Path,
) -> None:
    token = _token()

    problems = problems_of(
        tmp_path, changed(fixture_document(), ((*_ACCOUNT, "name"), token))
    )

    assert mentioning(problems, "GitHub token"), problems


_KEY_CASES: list[tuple[str, tuple[str, ...]]] = [
    ("an unknown key at the top", ()),
    ("an unknown key in a section", ("github",)),
    ("an account name", ("github", "accounts")),
    ("an organization name", ("github", "orgs")),
    ("a secret name", ("secrets",)),
    ("an AWS profile name", ("aws", "profiles")),
]


@pytest.mark.parametrize(
    ("case", "where"), _KEY_CASES, ids=[case for case, _ in _KEY_CASES]
)
def test_a_credential_used_as_a_key_is_a_problem_and_is_not_repeated(
    tmp_path: Path, case: str, where: tuple[str, ...]
) -> None:
    token = _token()
    value: object = "work-user" if where == ("github", "orgs") else {}
    document = _with_key(fixture_document(), where, token, value)

    problems = problems_of(tmp_path, document)

    assert mentioning(problems, "looks like a credential"), (case, problems)
    assert all(token not in problem for problem in problems), (case, problems)


def test_the_profile_name_that_looks_like_a_credential_is_not_repeated(
    tmp_path: Path,
) -> None:
    token = _token()
    module = profile_module()

    with pytest.raises(module.ProfileError) as raised:
        module.parse_profile(fixture_document(), name=token)

    assert token not in str(raised.value)
    assert raised.value.problems


# ---------------------------------------------------------------------------
# a profile that holds only names is unaffected
# ---------------------------------------------------------------------------


def test_the_fixture_profile_is_still_accepted() -> None:
    module = profile_module()

    assert module.load_profile(FIXTURE).name == FIXTURE.parent.name


def test_an_account_number_and_an_sso_portal_url_are_data_the_profile_holds(
    tmp_path: Path,
) -> None:
    portal = _data_a_profile_holds()[0]
    document = changed(fixture_document(), ((*_AWS, "sso_start_url"), portal))

    assert load(tmp_path, document).aws.profiles[0].sso_start_url == portal


def test_a_key_that_is_only_unknown_is_still_named_so_it_can_be_found(
    tmp_path: Path,
) -> None:
    problems = problems_of(
        tmp_path, _with_key(fixture_document(), ("github",), "surprise", 1)
    )

    assert mentioning(problems, "github", "unknown key", "'surprise'")


# ---------------------------------------------------------------------------
# the key shapes of the providers a profile names
# ---------------------------------------------------------------------------

_KEY_SHAPES = {
    "anthropic-key": "Anthropic API key",
    "openrouter-key": "OpenRouter API key",
}


def _api_key(detector_id: str) -> str:
    """A key of the shape the detector knows, built for this case and never stored."""
    prefixes = secrets_scan.SAMPLE_PREFIXES.get(detector_id)
    assert prefixes, f"{detector_id} has no prefix declared in SAMPLE_PREFIXES"
    return f"{prefixes[0]}{uuid.uuid4().hex}{uuid.uuid4().hex}"


@pytest.mark.parametrize(("detector_id", "kind"), _KEY_SHAPES.items())
def test_an_api_key_of_a_known_shape_pasted_into_a_field_is_refused_and_not_repeated(
    tmp_path: Path, detector_id: str, kind: str
) -> None:
    key = _api_key(detector_id)

    problems = problems_of(
        tmp_path, changed(fixture_document(), ((*_ACCOUNT, "name"), key))
    )

    assert mentioning(problems, "name", "looks like a credential", kind), problems
    assert all(key not in problem for problem in problems), problems


@pytest.mark.parametrize(("detector_id", "kind"), _KEY_SHAPES.items())
def test_an_api_key_of_a_known_shape_used_as_a_name_is_redacted(
    tmp_path: Path, detector_id: str, kind: str
) -> None:
    key = _api_key(detector_id)

    problems = problems_of(
        tmp_path, _with_key(fixture_document(), ("secrets",), key, {})
    )

    assert mentioning(problems, "looks like a credential", kind), problems
    assert all(key not in problem for problem in problems), problems
    assert _redacted_form(key) == "<redacted>"


def _redacted_form(text: str) -> str:
    quoted: str = profile_module("redaction").quoted(text)
    return quoted


# ---------------------------------------------------------------------------
# a key of an object a person wrote freely is not in the path of what sits below it
# ---------------------------------------------------------------------------

_FREE_OBJECTS = {
    "the document": (),
    "claude": ("claude",),
    "engine": ("engine",),
    "github": ("github",),
    "aws": ("aws",),
}


def _with_free_object(
    document: dict[str, Any], parent: tuple[str, ...], content: dict[str, Any]
) -> Any:
    """`document` with `content` added to the object at `parent`, made one if it is
    not."""
    result = copy.deepcopy(document)
    if not parent:
        result.update(content)
        return result
    node: Any = result
    for step in parent[:-1]:
        node = node[step]
    existing = node[parent[-1]]
    node[parent[-1]] = {**(existing if isinstance(existing, dict) else {}), **content}
    return result


@pytest.mark.parametrize("parent", _FREE_OBJECTS.values(), ids=_FREE_OBJECTS)
def test_a_key_that_looks_like_a_credential_is_not_written_into_the_path_below_it(
    tmp_path: Path, parent: tuple[str, ...]
) -> None:
    key, below = _token(), _token()

    problems = problems_of(
        tmp_path, _with_free_object(fixture_document(), parent, {key: below})
    )

    assert mentioning(problems, "looks like a credential"), problems
    assert all(key not in problem for problem in problems), problems
    assert all(below not in problem for problem in problems), problems


@pytest.mark.parametrize("parent", _FREE_OBJECTS.values(), ids=_FREE_OBJECTS)
def test_that_holds_for_a_key_two_objects_down(
    tmp_path: Path, parent: tuple[str, ...]
) -> None:
    key, below = _token(), _token()
    content = {"outer": {key: below}}

    problems = problems_of(
        tmp_path, _with_free_object(fixture_document(), parent, content)
    )

    assert mentioning(problems, "outer", "looks like a credential"), problems
    assert all(key not in problem for problem in problems), problems
    assert all(below not in problem for problem in problems), problems


def test_a_key_that_is_not_a_credential_is_still_named_in_the_path_below_it(
    tmp_path: Path,
) -> None:
    below = _token()

    problems = problems_of(
        tmp_path,
        _with_free_object(fixture_document(), ("claude",), {"surprise": below}),
    )

    assert mentioning(problems, "claude.surprise", "looks like a credential"), problems
