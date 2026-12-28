"""`gd_kit.profile.load_profile`: schema version 1, validated completely and fail-fast.

A profile is one JSON file that names everything a container is built with and holds no
value: no secret, no token, no password. The loader returns a frozen, typed `Profile`,
or it raises one `ProfileError` that lists every problem in the file, so a person fixes
the whole file in one pass. Every field is required, no default is invented for one, and
a key the schema does not know is a problem wherever it sits. The optional keys,
`bundles`, `tool_ref`, `setup`, `extensions` and `postAttachCommand`, are the
exception: `tests/test_profile_bundles.py` holds the cases of the first two,
`tests/test_profile_setup_script.py` the third, and
`tests/test_profile_editor_declarations.py` the last two.

Every case starts from the fixture profile
(`tests/data/fixture-root/profiles/fixture/profile.json` with its account numbers
swapped in), which is valid, and changes the one thing the case is about. The cases read
the expected values from the document they changed, so no value is stated twice.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from profile_support import (
    ACCOUNT_ID_DEV,
    DELETE,
    FIXTURE,
    FIXTURE_NAME,
    changed,
    fixture_document,
    load,
    mentioning,
    problems_of,
    profile_module,
    write_profile,
)

# ---------------------------------------------------------------------------
# a valid profile
# ---------------------------------------------------------------------------


def test_the_fixture_profile_loads_as_a_typed_profile() -> None:
    module = profile_module()
    document = fixture_document()

    profile = module.load_profile(FIXTURE)

    assert isinstance(profile, module.Profile)
    assert profile.name == FIXTURE_NAME
    assert profile.schema == document["schema"]
    assert profile.engine.instance is None
    assert [account.username for account in profile.github.accounts] == list(
        document["github"]["accounts"]
    )
    default = profile.github.account(document["github"]["default"])
    assert (default.name, default.email) == (
        document["github"]["accounts"][default.username]["name"],
        document["github"]["accounts"][default.username]["email"],
    )
    assert profile.github.default == document["github"]["default"]
    assert {route.org: route.account for route in profile.github.orgs} == document[
        "github"
    ]["orgs"]
    assert profile.github.gh is document["github"]["gh"]
    assert [secret.name for secret in profile.secrets] == list(document["secrets"])
    assert profile.claude.provider == document["claude"]["provider"]
    assert profile.claude.bedrock is None


def test_the_aws_section_keeps_every_field_and_the_declared_order() -> None:
    module = profile_module()
    document = fixture_document()

    profile = module.load_profile(FIXTURE)

    assert [aws.name for aws in profile.aws.profiles] == list(
        document["aws"]["profiles"]
    )
    for loaded in profile.aws.profiles:
        declared = document["aws"]["profiles"][loaded.name]
        assert dataclasses.asdict(loaded) == {"name": loaded.name, **declared}
    assert profile.aws.output == document["aws"]["output"]
    assert list(profile.aws.export) == document["aws"]["export"]


def test_a_secret_keeps_the_labels_it_declares_and_none_it_does_not() -> None:
    module = profile_module()
    document = fixture_document()

    profile = module.load_profile(FIXTURE)

    for secret in profile.secrets:
        declared = document["secrets"][secret.name]
        assert secret.source == declared["source"]
        assert secret.service == declared.get("service")
        assert secret.account == declared.get("account")


def test_a_path_given_as_text_loads_too() -> None:
    assert profile_module().load_profile(str(FIXTURE)).name == FIXTURE_NAME


def test_the_loaded_profile_is_frozen_all_the_way_down() -> None:
    profile = profile_module().load_profile(FIXTURE)

    for target, attribute in (
        (profile, "name"),
        (profile.github, "default"),
        (profile.github.accounts[0], "email"),
        (profile.secrets[0], "source"),
        (profile.aws.profiles[0], "region"),
        (profile.claude, "provider"),
        (profile.engine, "instance"),
        (profile, "bundles"),
        (profile, "tool_ref"),
        (profile, "setup"),
        (profile, "extensions"),
        (profile, "post_attach_command"),
    ):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(target, attribute, "changed")
    for collection in (
        profile.github.accounts,
        profile.github.orgs,
        profile.secrets,
        profile.aws.profiles,
        profile.aws.export,
        profile.bundles,
    ):
        assert isinstance(collection, tuple)


def test_an_instance_engine_loads_with_its_name(tmp_path: Path) -> None:
    document = changed(fixture_document(), (("engine",), {"instance": "remote-one"}))

    assert load(tmp_path, document).engine.instance == "remote-one"


def test_the_bedrock_provider_loads_with_its_profile_and_region(tmp_path: Path) -> None:
    profile = load(tmp_path, _bedrock_document())

    assert profile.claude.provider == "bedrock"
    assert profile.claude.bedrock.aws_profile == "example-dev"
    assert profile.claude.bedrock.region == "us-east-1"


def test_empty_orgs_secrets_and_exports_are_valid_when_nothing_needs_them(
    tmp_path: Path,
) -> None:
    document = changed(
        fixture_document(),
        (("github", "orgs"), {}),
        (("secrets",), {}),
        (("aws", "export"), []),
    )

    profile = load(tmp_path, document)

    assert profile.github.orgs == ()
    assert profile.secrets == ()
    assert profile.aws.export == ()


def test_the_aws_output_is_optional_while_there_are_no_aws_profiles(
    tmp_path: Path,
) -> None:
    document = changed(
        fixture_document(),
        (("aws", "profiles"), {}),
        (("aws", "export"), []),
        (("aws", "output"), DELETE),
    )

    profile = load(tmp_path, document)

    assert profile.aws.profiles == ()
    assert profile.aws.output is None


def _bedrock_document() -> dict[str, Any]:
    return changed(
        fixture_document(),
        (
            ("claude",),
            {
                "provider": "bedrock",
                "bedrock": {"aws_profile": "example-dev", "region": "us-east-1"},
            },
        ),
    )


# ---------------------------------------------------------------------------
# the file
# ---------------------------------------------------------------------------


def test_a_file_that_does_not_exist_is_one_problem_naming_it(tmp_path: Path) -> None:
    module = profile_module()
    absent = tmp_path / "demo" / "profile.json"

    with pytest.raises(module.ProfileError) as raised:
        module.load_profile(absent)

    assert len(raised.value.problems) == 1
    assert "cannot read" in raised.value.problems[0]
    assert str(absent) in str(raised.value)


def test_a_directory_in_place_of_the_file_is_a_problem_not_a_crash(
    tmp_path: Path,
) -> None:
    module = profile_module()
    (tmp_path / "demo").mkdir()

    with pytest.raises(module.ProfileError) as raised:
        module.load_profile(tmp_path / "demo")

    assert "cannot read" in raised.value.problems[0]


def test_bytes_that_are_not_utf8_are_a_problem_not_a_crash(tmp_path: Path) -> None:
    module = profile_module()
    path = tmp_path / "demo" / "profile.json"
    path.parent.mkdir()
    path.write_bytes(b'{"schema": "\xff\xfe"}')

    with pytest.raises(module.ProfileError) as raised:
        module.load_profile(path)

    assert "cannot read" in raised.value.problems[0]


def test_text_that_is_not_json_is_one_problem_with_the_line(tmp_path: Path) -> None:
    module = profile_module()
    path = tmp_path / "demo" / "profile.json"
    path.parent.mkdir()
    path.write_text('{\n  "schema": 1,\n  nope\n}\n', encoding="utf-8")

    with pytest.raises(module.ProfileError) as raised:
        module.load_profile(path)

    (problem,) = raised.value.problems
    assert "not valid JSON" in problem
    assert "line 3" in problem


def test_json_nested_too_deeply_to_parse_is_one_problem_not_a_crash(
    tmp_path: Path,
) -> None:
    module = profile_module()
    path = tmp_path / "demo" / "profile.json"
    path.parent.mkdir()
    # Far past the depth at which the JSON parser gives up, whatever the interpreter's
    # limits.
    depth = sys.getrecursionlimit() * 100
    path.write_text("[" * depth + "]" * depth, encoding="utf-8")

    with pytest.raises(module.ProfileError) as raised:
        module.load_profile(path)

    (problem,) = raised.value.problems
    assert "nested too deeply" in problem


def test_an_integer_with_more_digits_than_python_converts_is_one_problem(
    tmp_path: Path,
) -> None:
    module = profile_module()
    path = tmp_path / "demo" / "profile.json"
    path.parent.mkdir()
    digits = sys.get_int_max_str_digits() + 1
    path.write_text('{"schema": ' + "9" * digits + "}", encoding="utf-8")

    with pytest.raises(module.ProfileError) as raised:
        module.load_profile(path)

    (problem,) = raised.value.problems
    assert "not valid JSON" in problem


@pytest.mark.parametrize("text", ["[]", '"profile"', "7", "null", "true"])
def test_a_document_that_is_not_an_object_is_refused(tmp_path: Path, text: str) -> None:
    module = profile_module()
    path = tmp_path / "demo" / "profile.json"
    path.parent.mkdir()
    path.write_text(text, encoding="utf-8")

    with pytest.raises(module.ProfileError) as raised:
        module.load_profile(path)

    assert mentioning(raised.value.problems, "must be a JSON object")


def test_a_key_written_twice_is_a_problem_in_the_object_that_holds_it(
    tmp_path: Path,
) -> None:
    module = profile_module()
    text = FIXTURE.read_text(encoding="utf-8").replace(
        '"gh": true', '"gh": true,\n    "gh": false', 1
    )
    path = tmp_path / "demo" / "profile.json"
    path.parent.mkdir()
    path.write_text(text, encoding="utf-8")

    with pytest.raises(module.ProfileError) as raised:
        module.load_profile(path)

    assert mentioning(raised.value.problems, "github", "'gh'", "more than once")


def test_a_key_written_twice_at_the_top_level_is_found_too(tmp_path: Path) -> None:
    module = profile_module()
    text = FIXTURE.read_text(encoding="utf-8").replace(
        '"schema": 1,', '"schema": 1,\n  "schema": 1,'
    )
    path = tmp_path / "demo" / "profile.json"
    path.parent.mkdir()
    path.write_text(text, encoding="utf-8")

    with pytest.raises(module.ProfileError) as raised:
        module.load_profile(path)

    assert mentioning(raised.value.problems, "profile", "'schema'", "more than once")


def test_every_problem_is_listed_in_one_error_one_line_each(tmp_path: Path) -> None:
    module = profile_module()
    document = changed(
        fixture_document(),
        (("schema",), 2),
        (("github", "default"), "nobody"),
        (("claude", "provider"), "magic"),
        (("aws", "extra"), 1),
    )
    path = write_profile(tmp_path, document)

    with pytest.raises(module.ProfileError) as raised:
        module.load_profile(path)

    error = raised.value
    assert len(error.problems) >= 4
    lines = str(error).splitlines()
    assert len(lines) == len(error.problems)
    assert all(line.startswith("ERROR: ") for line in lines)
    assert all(str(path) in line for line in lines)
    for needle in ("schema", "github.default", "claude.provider", "aws"):
        assert mentioning(error.problems, needle), needle


def test_the_error_is_a_value_error_so_a_caller_can_catch_the_family() -> None:
    assert issubclass(profile_module().ProfileError, ValueError)


# ---------------------------------------------------------------------------
# the profile's name is its folder
# ---------------------------------------------------------------------------


def test_the_name_is_the_folder_the_file_sits_in(tmp_path: Path) -> None:
    assert load(tmp_path, fixture_document(), name="client-x1").name == "client-x1"


def test_the_name_of_a_bare_relative_path_is_the_working_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_profile(tmp_path, fixture_document(), name="client-y")
    monkeypatch.chdir(tmp_path / "client-y")

    assert profile_module().load_profile(Path("profile.json")).name == "client-y"


@pytest.mark.parametrize(
    "name",
    [
        "Client",
        "client_x",
        "-client",
        "client-",
        "cli--ent",
        "cli ent",
        "cli.ent",
        "repo",
    ],
)
def test_a_folder_name_outside_the_grammar_or_reserved_is_a_problem(
    tmp_path: Path, name: str
) -> None:
    problems = problems_of(tmp_path, fixture_document(), name=name)

    assert mentioning(problems, "profile name", repr(name))


def test_the_reserved_name_is_named_as_reserved(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, fixture_document(), name="repo")

    assert mentioning(problems, "reserved")


def test_a_bad_name_is_reported_with_the_other_problems(tmp_path: Path) -> None:
    document = changed(fixture_document(), (("schema",), 9))

    problems = problems_of(tmp_path, document, name="Bad_Name")

    assert mentioning(problems, "profile name")
    assert mentioning(problems, "schema")


# ---------------------------------------------------------------------------
# unknown and missing keys
# ---------------------------------------------------------------------------

_UNKNOWN_KEY_SITES = [
    pytest.param((), "profile", id="top-level"),
    pytest.param(("engine",), "engine", id="engine-object"),
    pytest.param(("github",), "github", id="github"),
    pytest.param(
        ("github", "accounts", "work-user"),
        "github.accounts['work-user']",
        id="account",
    ),
    pytest.param(("secrets", "ZAI_API_KEY"), "secrets['ZAI_API_KEY']", id="secret"),
    pytest.param(("aws",), "aws", id="aws"),
    pytest.param(
        ("aws", "profiles", "example-dev"),
        "aws.profiles['example-dev']",
        id="aws-profile",
    ),
    pytest.param(("claude",), "claude", id="claude"),
    pytest.param(("claude", "bedrock"), "claude.bedrock", id="bedrock"),
]


@pytest.mark.parametrize(("site", "where"), _UNKNOWN_KEY_SITES)
def test_an_unknown_key_is_a_problem_wherever_it_sits(
    tmp_path: Path, site: tuple[str, ...], where: str
) -> None:
    document = _bedrock_document()
    document["engine"] = {"instance": "remote-one"}
    node: Any = document
    for key in site:
        node = node[key]
    node["surprise"] = 1

    problems = problems_of(tmp_path, document)

    assert mentioning(problems, where, "unknown key", "'surprise'")


@pytest.mark.parametrize(
    "content",
    [None, 7, "text", [], {}, {"anything": [1, {"deep": {"deeper": [2]}}]}],
    ids=[
        "null",
        "a number",
        "text",
        "an empty list",
        "an empty object",
        "a nested object",
    ],
)
def test_a_section_unknown_to_the_schema_is_one_unknown_key_problem_whatever_it_holds(
    tmp_path: Path, content: object
) -> None:
    """The top level has one message for a key the schema does not know, whatever the
    key holds."""
    document = changed(fixture_document(), (("no_such_section",), content))

    problems = problems_of(tmp_path, document)

    assert problems == (
        "profile: unknown key 'no_such_section'; the keys are schema, engine, github, "
        "secrets, aws, claude, bundles, tool_ref, setup, extensions, "
        "postAttachCommand",
    )


def test_the_validator_keeps_no_table_of_keys_the_schema_once_had() -> None:
    """A key that is not in the schema is unknown, so no key has a message of its
    own."""
    validate = profile_module("validate")

    assert [name for name in vars(validate) if "REMOVED" in name] == []
    assert "removed" not in inspect.signature(validate._Reader.record).parameters


_MISSING_KEY_SITES = [
    pytest.param(("schema",), "profile", id="schema"),
    pytest.param(("engine",), "profile", id="engine"),
    pytest.param(("github",), "profile", id="github"),
    pytest.param(("secrets",), "profile", id="secrets"),
    pytest.param(("aws",), "profile", id="aws"),
    pytest.param(("claude",), "profile", id="claude"),
    pytest.param(("github", "accounts"), "github", id="accounts"),
    pytest.param(("github", "default"), "github", id="default"),
    pytest.param(("github", "orgs"), "github", id="orgs"),
    pytest.param(("github", "gh"), "github", id="gh"),
    pytest.param(
        ("github", "accounts", "work-user", "name"),
        "github.accounts['work-user']",
        id="name",
    ),
    pytest.param(
        ("github", "accounts", "work-user", "email"),
        "github.accounts['work-user']",
        id="email",
    ),
    pytest.param(
        ("secrets", "ZAI_API_KEY", "source"), "secrets['ZAI_API_KEY']", id="source"
    ),
    pytest.param(("aws", "profiles"), "aws", id="aws-profiles"),
    pytest.param(("aws", "export"), "aws", id="aws-export"),
    pytest.param(("claude", "provider"), "claude", id="provider"),
    *[
        pytest.param(
            ("aws", "profiles", "example-dev", field),
            "aws.profiles['example-dev']",
            id=field,
        )
        for field in (
            "sso_start_url",
            "sso_region",
            "account_id",
            "account_name",
            "role_name",
            "region",
        )
    ],
]


@pytest.mark.parametrize(("path", "where"), _MISSING_KEY_SITES)
def test_a_missing_required_key_is_a_problem_naming_it(
    tmp_path: Path, path: tuple[str, ...], where: str
) -> None:
    problems = problems_of(tmp_path, changed(fixture_document(), (path, DELETE)))

    assert mentioning(problems, where, "missing", f"'{path[-1]}'")


@pytest.mark.parametrize("key", ["aws_profile", "region"])
def test_a_missing_bedrock_key_is_a_problem_naming_it(tmp_path: Path, key: str) -> None:
    document = changed(_bedrock_document(), (("claude", "bedrock", key), DELETE))

    assert mentioning(
        problems_of(tmp_path, document), "claude.bedrock", "missing", f"'{key}'"
    )


# ---------------------------------------------------------------------------
# a value of the wrong kind is a problem, never a crash
# ---------------------------------------------------------------------------

_JUNK: list[object] = [None, 0, 1.5, True, "", "x", [], {}, [1], {"a": 1}]


def _paths(
    node: object, prefix: tuple[str | int, ...] = ()
) -> Iterator[tuple[str | int, ...]]:
    """Every path to a value in `node`, objects and lists included, the root
    excluded."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield (*prefix, key)
            yield from _paths(value, (*prefix, key))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield (*prefix, index)
            yield from _paths(value, (*prefix, index))


def _replace(document: Any, path: tuple[str | int, ...], value: object) -> Any:
    result = json.loads(json.dumps(document))
    node = result
    for step in path[:-1]:
        node = node[step]
    node[path[-1]] = value
    return result


def _junk_cases() -> Iterator[Any]:
    runtime = changed(
        fixture_document(),
        (("bundles",), ["aws", "node"]),
        (("tool_ref",), "devcontainer--v2.0.0"),
    )
    for document_id, document in (
        ("fixture", fixture_document()),
        ("bedrock", _bedrock_document()),
        ("runtime", runtime),
    ):
        for path in _paths(document):
            for junk in _JUNK:
                yield pytest.param(
                    document,
                    path,
                    junk,
                    id=f"{document_id}-{'.'.join(map(str, path))}-{junk!r}",
                )


@pytest.mark.parametrize(("document", "path", "junk"), list(_junk_cases()))
def test_a_value_of_the_wrong_kind_is_a_problem_never_a_crash(
    document: Any, path: tuple[str | int, ...], junk: object
) -> None:
    module = profile_module()
    edited = _replace(document, path, junk)

    try:
        module.parse_profile(edited, name="demo")
    except module.ProfileError as error:
        assert error.problems
        assert all(isinstance(problem, str) and problem for problem in error.problems)


@pytest.mark.parametrize("document", [None, 1, "text", [], [{}]])
def test_parse_profile_refuses_a_document_that_is_not_an_object(
    document: object,
) -> None:
    module = profile_module()

    with pytest.raises(module.ProfileError) as raised:
        module.parse_profile(document, name="demo")

    assert mentioning(raised.value.problems, "must be a JSON object")


# ---------------------------------------------------------------------------
# schema and engine
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("version", [0, -1, "1", 1.0, 2.0, True, None, [1]])
def test_only_schema_version_one_is_read(tmp_path: Path, version: object) -> None:
    problems = problems_of(
        tmp_path, changed(fixture_document(), (("schema",), version))
    )

    assert mentioning(problems, "schema", "must be the integer 1")


@pytest.mark.parametrize("version", [2, 3, 99, 10**6])
def test_a_schema_version_newer_than_the_one_this_tool_reads_says_so(
    tmp_path: Path, version: int
) -> None:
    """A newer number is a profile for a newer tool, so the remedy is a newer tool, not
    an edit."""
    problems = problems_of(
        tmp_path, changed(fixture_document(), (("schema",), version))
    )

    assert problems == (
        "schema: is newer than the 1 this tool reads; update this checkout, or pin the "
        "profile's gd-kit to a release that reads it",
    )
    assert str(version) not in problems[0]


@pytest.mark.parametrize(
    "engine", ["remote", "Local", "", None, 5, [], {}, {"instance": 5}]
)
def test_an_engine_that_is_neither_local_nor_an_instance_is_refused(
    tmp_path: Path, engine: object
) -> None:
    problems = problems_of(tmp_path, changed(fixture_document(), (("engine",), engine)))

    assert mentioning(problems, "engine")


@pytest.mark.parametrize("instance", ["Bad_Name", "-x", "x-", "x--y", "x y", ""])
def test_an_instance_name_follows_the_name_grammar(
    tmp_path: Path, instance: str
) -> None:
    document = changed(fixture_document(), (("engine",), {"instance": instance}))

    problems = problems_of(tmp_path, document)

    assert mentioning(problems, "engine.instance", "[a-z0-9]+(-[a-z0-9]+)*")


# ---------------------------------------------------------------------------
# github
# ---------------------------------------------------------------------------


def _with_account(username: str) -> dict[str, Any]:
    document = fixture_document()
    document["github"]["accounts"][username] = {
        "name": "Extra User",
        "email": "extra@example.com",
    }
    return document


@pytest.mark.parametrize(
    "username",
    [
        "-user",
        "user-",
        "us--er",
        "u" * 40,
        "user name",
        "user.name",
        "us/er",
        "us@er",
        "ünder",
        "",
    ],
)
def test_a_github_username_outside_the_grammar_is_refused(
    tmp_path: Path, username: str
) -> None:
    problems = problems_of(tmp_path, _with_account(username))

    assert mentioning(problems, "github.accounts", repr(username), "username")


@pytest.mark.parametrize(
    "username", ["a", "A1", "a-b", "u" * 39, "personal_ab", "a-b_c1"]
)
def test_a_github_username_inside_the_grammar_loads(
    tmp_path: Path, username: str
) -> None:
    profile = load(tmp_path, _with_account(username))

    assert profile.github.account(username).username == username


@pytest.mark.parametrize("username", ["a_b_c", "a__b", "_ab", "ab_", "a_-b"])
def test_only_one_underscore_suffix_is_allowed_in_a_username(
    tmp_path: Path, username: str
) -> None:
    assert mentioning(problems_of(tmp_path, _with_account(username)), "username")


def test_an_unknown_account_name_lookup_is_an_error() -> None:
    profile = profile_module().load_profile(FIXTURE)

    with pytest.raises(KeyError):
        profile.github.account("nobody")


def test_at_least_one_account_is_required(tmp_path: Path) -> None:
    document = changed(
        fixture_document(),
        (("github", "accounts"), {}),
        (("github", "orgs"), {}),
    )

    problems = problems_of(tmp_path, document)

    assert mentioning(problems, "github.accounts", "at least one account")


@pytest.mark.parametrize(
    "email",
    [
        "plain",
        "a@b",
        "@example.com",
        "a b@example.com",
        "a@@example.com",
        "a@example..com",
        "a@-example.com",
        "a@example.c",
        "a@example.com\n",
        "",
        5,
        None,
    ],
)
def test_an_email_that_is_not_plausible_is_refused(
    tmp_path: Path, email: object
) -> None:
    document = changed(
        fixture_document(), (("github", "accounts", "work-user", "email"), email)
    )

    problems = problems_of(tmp_path, document)

    assert mentioning(problems, "github.accounts['work-user'].email")


@pytest.mark.parametrize(
    "email",
    [
        "a.b+c@sub.example.co.uk",
        "12345+user@users.noreply.example.com",
        "x_y%z@e-x.org",
    ],
)
def test_a_plausible_email_loads(tmp_path: Path, email: str) -> None:
    document = changed(
        fixture_document(), (("github", "accounts", "work-user", "email"), email)
    )

    assert load(tmp_path, document).github.account("work-user").email == email


@pytest.mark.parametrize(
    "name",
    ["", "   ", "Line\nBreak", " Leading", "Trailing ", "Tab\tName", "\x00", 5, None],
)
def test_a_display_name_that_is_blank_or_not_one_line_is_refused(
    tmp_path: Path, name: object
) -> None:
    document = changed(
        fixture_document(), (("github", "accounts", "work-user", "name"), name)
    )

    assert mentioning(
        problems_of(tmp_path, document), "github.accounts['work-user'].name"
    )


@pytest.mark.parametrize(
    "name", ['Jane "JD" Doe', "O'Brien", "A#B", "C;D", "back\\slash", "Zoë Ünï", "A  B"]
)
def test_a_display_name_with_punctuation_loads_unchanged(
    tmp_path: Path, name: str
) -> None:
    document = changed(
        fixture_document(), (("github", "accounts", "work-user", "name"), name)
    )

    assert load(tmp_path, document).github.account("work-user").name == name


@pytest.mark.parametrize("default", ["nobody", "", None, 5, ["work-user"]])
def test_the_default_account_must_be_one_of_the_accounts(
    tmp_path: Path, default: object
) -> None:
    problems = problems_of(
        tmp_path, changed(fixture_document(), (("github", "default"), default))
    )

    assert mentioning(problems, "github.default")


def test_the_default_is_not_checked_against_accounts_that_are_missing(
    tmp_path: Path,
) -> None:
    document = changed(fixture_document(), (("github", "accounts"), DELETE))

    problems = problems_of(tmp_path, document)

    assert mentioning(problems, "github", "missing", "'accounts'")
    assert not mentioning(problems, "github.default")


@pytest.mark.parametrize("account", ["nobody", "", None, 5])
def test_an_org_must_route_to_one_of_the_accounts(
    tmp_path: Path, account: object
) -> None:
    document = changed(fixture_document(), (("github", "orgs", "example-org"), account))

    assert mentioning(problems_of(tmp_path, document), "github.orgs['example-org']")


@pytest.mark.parametrize(
    "org",
    ["example_org", "-org", "org-", "o--rg", "o" * 40, "org.name", "org name", ""],
)
def test_an_org_name_outside_the_grammar_is_refused(tmp_path: Path, org: str) -> None:
    document = changed(fixture_document(), (("github", "orgs"), {org: "work-user"}))

    assert mentioning(
        problems_of(tmp_path, document), "github.orgs", repr(org), "organization"
    )


@pytest.mark.parametrize("org", ["o", "o" * 39, "example-org2", "A-B"])
def test_an_org_name_inside_the_grammar_loads(tmp_path: Path, org: str) -> None:
    document = changed(fixture_document(), (("github", "orgs"), {org: "work-user"}))

    assert {route.org for route in load(tmp_path, document).github.orgs} == {org}


def test_accounts_that_differ_only_by_case_are_one_account_to_github(
    tmp_path: Path,
) -> None:
    document = _with_account("Work-User")

    assert mentioning(
        problems_of(tmp_path, document), "github.accounts", "only by case"
    )


def test_orgs_that_differ_only_by_case_are_one_org_to_github(tmp_path: Path) -> None:
    document = changed(
        fixture_document(),
        (
            ("github", "orgs"),
            {"example-org": "work-user", "Example-Org": "personal-user"},
        ),
    )

    assert mentioning(problems_of(tmp_path, document), "github.orgs", "only by case")


@pytest.mark.parametrize("gh", ["yes", "true", 1, 0, None, [], {}])
def test_gh_must_be_a_boolean(tmp_path: Path, gh: object) -> None:
    problems = problems_of(
        tmp_path, changed(fixture_document(), (("github", "gh"), gh))
    )

    assert mentioning(problems, "github.gh", "must be a boolean")


@pytest.mark.parametrize("section", ["accounts", "orgs"])
@pytest.mark.parametrize("value", ["x", [], 5, None, True])
def test_accounts_and_orgs_must_be_objects(
    tmp_path: Path, section: str, value: object
) -> None:
    problems = problems_of(
        tmp_path, changed(fixture_document(), (("github", section), value))
    )

    assert mentioning(problems, f"github.{section}", "must be an object")


@pytest.mark.parametrize("entry", ["x", [], 5, None])
def test_an_account_entry_must_be_an_object(tmp_path: Path, entry: object) -> None:
    document = changed(fixture_document(), (("github", "accounts", "work-user"), entry))

    assert mentioning(
        problems_of(tmp_path, document), "github.accounts['work-user']", "an object"
    )


# ---------------------------------------------------------------------------
# secrets
# ---------------------------------------------------------------------------


def _with_secret(name: str, entry: object) -> dict[str, Any]:
    document = fixture_document()
    document["secrets"][name] = entry
    return document


@pytest.mark.parametrize(
    "name", ["lower", "1ABC", "A-B", "A B", "A/B", "", "a_B", "ÄB"]
)
def test_a_secret_name_outside_the_grammar_is_refused(
    tmp_path: Path, name: str
) -> None:
    problems = problems_of(tmp_path, _with_secret(name, {"source": "keychain"}))

    assert mentioning(problems, "secrets", repr(name), "[A-Z][A-Z0-9_]*")


@pytest.mark.parametrize(
    "name",
    [
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "PATH",
        "LD_PRELOAD",
        "DYLD_INSERT_LIBRARIES",
    ],
)
def test_a_secret_that_would_override_another_mechanism_is_refused(
    tmp_path: Path, name: str
) -> None:
    problems = problems_of(tmp_path, _with_secret(name, {"source": "keychain"}))

    assert mentioning(problems, f"secrets['{name}']", "reserved")


@pytest.mark.parametrize("source", ["git", "aws-export", "Keychain", "", None, 5])
def test_a_secret_source_must_be_keychain(tmp_path: Path, source: object) -> None:
    problems = problems_of(tmp_path, _with_secret("OTHER_KEY", {"source": source}))

    assert mentioning(problems, "secrets['OTHER_KEY'].source", '"keychain"')


@pytest.mark.parametrize("label", ["service", "account"])
@pytest.mark.parametrize(
    "value", ["", 5, None, "has\nnewline", "has'quote", 'has"quote', "has\rreturn"]
)
def test_a_label_that_is_empty_or_unsafe_is_refused(
    tmp_path: Path, label: str, value: object
) -> None:
    problems = problems_of(
        tmp_path, _with_secret("OTHER_KEY", {"source": "keychain", label: value})
    )

    assert mentioning(problems, f"secrets['OTHER_KEY'].{label}")


@pytest.mark.parametrize("label", ["service", "account"])
@pytest.mark.parametrize(
    "character",
    ["\x00", "\t", "\x1b", "\x85", "\u2028", "\u2029", "\u200b", "\xa0"],
    ids=repr,
)
def test_a_label_with_a_character_that_does_not_print_is_refused(
    tmp_path: Path, label: str, character: str
) -> None:
    value = f"a{character}b"
    problems = problems_of(
        tmp_path, _with_secret("OTHER_KEY", {"source": "keychain", label: value})
    )

    assert mentioning(problems, f"secrets['OTHER_KEY'].{label}")
    assert all(value not in problem for problem in problems)


@pytest.mark.parametrize("entry", ["keychain", [], 5, None])
def test_a_secret_entry_must_be_an_object(tmp_path: Path, entry: object) -> None:
    problems = problems_of(tmp_path, _with_secret("OTHER_KEY", entry))

    assert mentioning(problems, "secrets['OTHER_KEY']", "an object")


def test_secrets_must_be_an_object(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, changed(fixture_document(), (("secrets",), ["A"])))

    assert mentioning(problems, "secrets", "must be an object")


# ---------------------------------------------------------------------------
# aws
# ---------------------------------------------------------------------------

_AWS = ("aws", "profiles", "example-dev")


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("sso_start_url", "http://example.com/start"),
        ("sso_start_url", "example.com/start"),
        ("sso_start_url", "https://"),
        ("sso_start_url", "https://exa mple.com/start"),
        ("sso_start_url", "https://example.com/start\nregion = x"),
        ("sso_start_url", "ftp://example.com"),
        ("sso_start_url", ""),
        ("sso_start_url", 5),
        ("sso_region", "US-EAST-1"),
        ("sso_region", "us-east"),
        ("sso_region", "useast1"),
        ("sso_region", "us-east-1 "),
        ("sso_region", ""),
        ("sso_region", None),
        ("region", "us-east-1\n"),
        ("region", "east-1"),
        ("region", 1),
        ("account_id", "12345678901"),
        ("account_id", "1234567890123"),
        ("account_id", "12345678901a"),
        # An account number generated for this process: an explicit id keeps the test id
        # the same in every pytest-xdist worker, which collects the same tests only when
        # the ids agree.
        pytest.param(
            "account_id",
            f" {ACCOUNT_ID_DEV}",
            id="account_id-generated-with-a-leading-space",
        ),
        pytest.param(
            "account_id", int(ACCOUNT_ID_DEV), id="account_id-generated-as-an-integer"
        ),
        ("account_id", ""),
        ("account_name", ""),
        ("account_name", "   "),
        ("account_name", "a\nb"),
        ("account_name", " lead"),
        ("account_name", "trail "),
        ("account_name", 5),
        ("role_name", ""),
        ("role_name", "a b"),
        ("role_name", "x" * 65),
        ("role_name", "role/name"),
        ("role_name", "role\n"),
        ("role_name", 5),
    ],
)
def test_an_aws_profile_field_that_fails_its_format_is_refused(
    tmp_path: Path, field: str, bad: object
) -> None:
    problems = problems_of(tmp_path, changed(fixture_document(), ((*_AWS, field), bad)))

    assert mentioning(problems, f"aws.profiles['example-dev'].{field}")


@pytest.mark.parametrize(
    ("field", "good"),
    [
        ("sso_start_url", "https://sso.example.com:8443/start"),
        ("sso_start_url", "https://example-sso.identitycenter.example.com/start#/"),
        ("sso_region", "us-gov-west-1"),
        ("region", "ap-southeast-2"),
        ("region", "cn-north-1"),
        ("account_name", "Example Account (dev)"),
        ("role_name", "Admin_Access-1.x+=,@"),
        ("role_name", "x" * 64),
    ],
)
def test_an_aws_profile_field_inside_its_format_loads(
    tmp_path: Path, field: str, good: str
) -> None:
    profile = load(tmp_path, changed(fixture_document(), ((*_AWS, field), good)))

    assert getattr(profile.aws.profiles[0], field) == good


@pytest.mark.parametrize("name", ["-x", "a b", "a]b", "a\nb", "", ".x", "a/b"])
def test_an_aws_profile_name_outside_its_grammar_is_refused(
    tmp_path: Path, name: str
) -> None:
    entry = fixture_document()["aws"]["profiles"]["example-dev"]
    document = changed(
        fixture_document(),
        (("aws", "profiles"), {name: entry}),
        (("aws", "export"), []),
    )

    assert mentioning(problems_of(tmp_path, document), "aws.profiles", repr(name))


@pytest.mark.parametrize(
    "name",
    [
        # Generated for this process, so it carries an explicit id (see the account_id
        # rows above).
        pytest.param(
            f"AdministratorAccess-{ACCOUNT_ID_DEV}", id="AdministratorAccess-generated"
        ),
        "a.b_c",
        "X",
    ],
)
def test_an_aws_profile_name_inside_its_grammar_loads(
    tmp_path: Path, name: str
) -> None:
    entry = fixture_document()["aws"]["profiles"]["example-dev"]
    document = changed(
        fixture_document(),
        (("aws", "profiles"), {name: entry}),
        (("aws", "export"), []),
    )

    assert load(tmp_path, document).aws.profiles[0].name == name


@pytest.mark.parametrize("entry", ["x", [], 5, None])
def test_an_aws_profile_must_be_an_object(tmp_path: Path, entry: object) -> None:
    document = changed(fixture_document(), (_AWS, entry))

    assert mentioning(
        problems_of(tmp_path, document), "aws.profiles['example-dev']", "an object"
    )


def test_the_aws_output_is_required_when_there_are_profiles(tmp_path: Path) -> None:
    problems = problems_of(
        tmp_path, changed(fixture_document(), (("aws", "output"), DELETE))
    )

    assert mentioning(problems, "aws.output", "required", "aws.profiles")


@pytest.mark.parametrize("output", ["xml", "JSON", "", None, 5, []])
def test_the_aws_output_must_be_a_format_the_cli_knows(
    tmp_path: Path, output: object
) -> None:
    problems = problems_of(
        tmp_path, changed(fixture_document(), (("aws", "output"), output))
    )

    assert mentioning(problems, "aws.output", "json")


@pytest.mark.parametrize("output", ["json", "yaml", "yaml-stream", "text", "table"])
def test_every_output_format_the_cli_knows_loads(tmp_path: Path, output: str) -> None:
    assert (
        load(
            tmp_path, changed(fixture_document(), (("aws", "output"), output))
        ).aws.output
        == output
    )


def test_a_bad_aws_output_is_refused_even_when_there_are_no_profiles(
    tmp_path: Path,
) -> None:
    document = changed(
        fixture_document(),
        (("aws", "profiles"), {}),
        (("aws", "export"), []),
        (("aws", "output"), "xml"),
    )

    assert mentioning(problems_of(tmp_path, document), "aws.output")


@pytest.mark.parametrize("section", ["profiles", "export"])
@pytest.mark.parametrize("value", ["x", 5, None, True])
def test_aws_profiles_and_export_must_be_the_right_kind(
    tmp_path: Path, section: str, value: object
) -> None:
    kind = "an object" if section == "profiles" else "a list"

    problems = problems_of(
        tmp_path, changed(fixture_document(), (("aws", section), value))
    )

    assert mentioning(problems, f"aws.{section}", f"must be {kind}")


@pytest.mark.parametrize("item", ["-x", "a b", "", 5, None, ["x"]])
def test_an_exported_aws_profile_name_must_be_a_name(
    tmp_path: Path, item: object
) -> None:
    document = changed(fixture_document(), (("aws", "export"), [item]))

    assert mentioning(problems_of(tmp_path, document), "aws.export[0]")


def test_an_aws_profile_cannot_be_exported_twice(tmp_path: Path) -> None:
    document = changed(
        fixture_document(), (("aws", "export"), ["example-dev", "example-dev"])
    )

    assert mentioning(
        problems_of(tmp_path, document), "aws.export", "example-dev", "more than once"
    )


def test_more_than_one_exported_profile_is_refused_since_sessions_share_variable_names(
    tmp_path: Path,
) -> None:
    """Every exported session sets AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY and
    AWS_SESSION_TOKEN, so the one sourced last would replace the others and no profile
    would say which."""
    document = changed(
        fixture_document(), (("aws", "export"), ["example-dev", "example-prod"])
    )

    problems = problems_of(tmp_path, document)

    assert mentioning(problems, "aws.export", "AWS_ACCESS_KEY_ID", "one profile"), (
        problems
    )


@pytest.mark.parametrize("exported", [[], ["example-dev"]])
def test_none_or_one_exported_profile_is_accepted(
    tmp_path: Path, exported: list[str]
) -> None:
    document = changed(fixture_document(), (("aws", "export"), exported))

    assert list(load(tmp_path, document).aws.export) == exported


def test_an_exported_profile_need_not_be_one_the_container_defines(
    tmp_path: Path,
) -> None:
    """`export` names profiles on the Mac; `profiles` names those written in the
    container."""
    document = changed(fixture_document(), (("aws", "export"), ["a-mac-only-profile"]))

    assert list(load(tmp_path, document).aws.export) == ["a-mac-only-profile"]


# ---------------------------------------------------------------------------
# claude
# ---------------------------------------------------------------------------

_KEY_FOR = {
    "anthropic-api-key": "ANTHROPIC_API_KEY",
    "zai": "ZAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}


@pytest.mark.parametrize(
    "provider",
    [
        "magic",
        "Bedrock",
        "anthropic",
        "",
        None,
        5,
        ["zai"],
        "azure-foundry",
        "foundry",
        "azure",
    ],
)
def test_the_provider_must_be_one_of_the_five(tmp_path: Path, provider: object) -> None:
    problems = problems_of(
        tmp_path, changed(fixture_document(), (("claude", "provider"), provider))
    )

    assert mentioning(problems, "claude.provider", "anthropic-oauth")


@pytest.mark.parametrize(
    "provider", ["anthropic-oauth", "anthropic-api-key", "zai", "openrouter"]
)
def test_a_provider_without_cross_field_needs_or_with_them_met_loads(
    tmp_path: Path, provider: str
) -> None:
    document = fixture_document()
    document["claude"] = {"provider": provider}
    if provider in _KEY_FOR:
        document["secrets"][_KEY_FOR[provider]] = {"source": "keychain"}

    assert load(tmp_path, document).claude.provider == provider


@pytest.mark.parametrize(("provider", "secret"), sorted(_KEY_FOR.items()))
def test_a_provider_that_needs_a_key_refuses_a_profile_without_that_secret(
    tmp_path: Path, provider: str, secret: str
) -> None:
    document = changed(fixture_document(), (("claude",), {"provider": provider}))
    document["secrets"].pop(secret, None)

    problems = problems_of(tmp_path, document)

    assert mentioning(problems, "claude.provider", provider, f"secrets.{secret}")


def test_the_oauth_provider_needs_no_secret(tmp_path: Path) -> None:
    document = changed(fixture_document(), (("secrets",), {}))

    assert load(tmp_path, document).claude.provider == "anthropic-oauth"


def test_bedrock_needs_its_settings(tmp_path: Path) -> None:
    document = changed(fixture_document(), (("claude",), {"provider": "bedrock"}))

    assert mentioning(
        problems_of(tmp_path, document), "claude.bedrock", "required", "bedrock"
    )


def test_bedrock_must_name_a_profile_the_mac_exports(tmp_path: Path) -> None:
    document = changed(
        _bedrock_document(), (("claude", "bedrock", "aws_profile"), "example-prod")
    )

    problems = problems_of(tmp_path, document)

    assert mentioning(
        problems, "claude.bedrock.aws_profile", "is not one of aws.export"
    )
    assert all("example-prod" not in problem for problem in problems), problems


def test_bedrock_is_not_checked_against_an_export_list_that_is_itself_broken(
    tmp_path: Path,
) -> None:
    document = changed(_bedrock_document(), (("aws", "export"), "not a list"))

    problems = problems_of(tmp_path, document)

    assert mentioning(problems, "aws.export", "must be a list")
    assert not mentioning(problems, "claude.bedrock.aws_profile")


@pytest.mark.parametrize("region", ["US-EAST-1", "us-east", "", None, 5, "us-east-1\n"])
def test_bedrock_needs_a_real_region(tmp_path: Path, region: object) -> None:
    document = changed(_bedrock_document(), (("claude", "bedrock", "region"), region))

    assert mentioning(problems_of(tmp_path, document), "claude.bedrock.region")


@pytest.mark.parametrize("value", ["x", [], 5, None])
def test_the_bedrock_settings_must_be_an_object(tmp_path: Path, value: object) -> None:
    document = changed(_bedrock_document(), (("claude", "bedrock"), value))

    assert mentioning(problems_of(tmp_path, document), "claude.bedrock", "an object")


@pytest.mark.parametrize(
    "provider", ["anthropic-oauth", "anthropic-api-key", "zai", "openrouter"]
)
def test_bedrock_settings_are_refused_for_every_other_provider(
    tmp_path: Path, provider: str
) -> None:
    document = _bedrock_document()
    document["claude"]["provider"] = provider
    if provider in _KEY_FOR:
        document["secrets"][_KEY_FOR[provider]] = {"source": "keychain"}

    problems = problems_of(tmp_path, document)

    assert mentioning(problems, "claude.bedrock", "only for", "bedrock")


def test_a_broken_bedrock_block_is_still_checked_under_another_provider(
    tmp_path: Path,
) -> None:
    document = changed(
        fixture_document(),
        (("claude",), {"provider": "anthropic-oauth", "bedrock": {"region": 5}}),
    )

    problems = problems_of(tmp_path, document)

    assert mentioning(problems, "claude.bedrock", "only for")
    assert mentioning(problems, "claude.bedrock", "missing", "'aws_profile'")


def test_the_provider_needs_are_not_checked_against_secrets_that_are_not_an_object(
    tmp_path: Path,
) -> None:
    document = changed(
        fixture_document(),
        (("secrets",), "not an object"),
        (("claude",), {"provider": "zai"}),
    )

    problems = problems_of(tmp_path, document)

    assert mentioning(problems, "secrets", "must be an object")
    assert not mentioning(problems, "claude.provider")


# ---------------------------------------------------------------------------
# every section is checked even when another is wrong
# ---------------------------------------------------------------------------


def test_a_profile_with_a_problem_in_every_section_reports_a_problem_in_each(
    tmp_path: Path,
) -> None:
    document = changed(
        fixture_document(),
        (("schema",), 2),
        (("engine",), "remote"),
        (("github", "gh"), "yes"),
        (("secrets", "ZAI_API_KEY", "source"), "git"),
        (("aws", "output"), "xml"),
        (("claude", "provider"), "magic"),
    )

    problems = problems_of(tmp_path, document)

    for where in (
        "schema",
        "engine",
        "github.gh",
        "secrets['ZAI_API_KEY'].source",
        "aws.output",
        "claude.provider",
    ):
        assert mentioning(problems, where), where
