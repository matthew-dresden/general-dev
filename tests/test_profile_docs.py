"""`docs/profiles.md` and the decision record behind profiles, held to the code they
describe.

The page is the one place the profile schema is written down, so what it says is checked
against what exists: the example is the fixture profile and so it validates, every key
of the schema and every value a field accepts is named, each rendered file shown is what
the renderer writes for that example, every make target named exists, and no other
document restates the schema. The record carries the sections a record needs and the
decision it exists to keep.

It reads files and renders in memory.
"""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
from conftest import _makefile_text
from devcontainer_config.repo import find_root
from gd_kit.semver import NAME_GRAMMAR
from markdown_blocks import blocks, collapse
from profile_support import (
    FIXTURE,
    GOLDEN,
    SOURCE,
    changed,
    fixture_document,
    golden,
    profile_module,
    realize,
)

_PAGE = Path("docs") / "profiles.md"
_ADR = Path("docs") / "adr" / "0003-profiles.md"
_KIT_PAGE = Path("docs") / "gd-kit.md"
_ADR_SECTIONS = ("## Status", "## Context", "## Decision", "## Consequences")
_REQUIRED_HEADINGS = (
    "## Example profile",
    "## Schema reference",
    "## Cross-field rules",
    "## What the renderers write",
    "## Desired state and difference",
    "## Checking a profile",
)


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _text(relative: Path) -> str:
    return (_root() / relative).read_text(encoding="utf-8")


def _fence_after(heading: str, page: str | None = None) -> str:
    """The body of the first fenced block after the line that starts with `heading`."""
    lines = (_text(_PAGE) if page is None else page).splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(heading))
    opening = next(i for i in range(start, len(lines)) if lines[i].startswith("```"))
    closing = next(
        i for i in range(opening + 1, len(lines)) if lines[i].startswith("```")
    )
    return "\n".join(lines[opening + 1 : closing]) + "\n"


def _schema_keys(document: dict[str, Any]) -> set[str]:
    """Every key the schema fixes, leaving out the names a profile's author chooses."""
    chosen = {
        ("github", "accounts"),
        ("github", "orgs"),
        ("secrets",),
        ("aws", "profiles"),
    }
    keys: set[str] = set()

    def walk(node: object, path: tuple[str, ...]) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if path not in chosen:
                    keys.add(key)
                walk(value, (*path, key) if path not in chosen else (*path, "*"))

    walk(document, ())
    return keys


def _documents() -> list[dict[str, Any]]:
    """The fixture, a Bedrock profile, a profile on a remote instance and one that holds
    the optional keys `bundles` and `tool_ref`: every key between them."""
    bedrock = {
        "provider": "bedrock",
        "bedrock": {"aws_profile": "example-dev", "region": "us-east-1"},
    }
    return [
        fixture_document(),
        changed(fixture_document(), (("claude",), bedrock)),
        changed(fixture_document(), (("engine",), {"instance": "remote-one"})),
        changed(
            fixture_document(),
            (("bundles",), ["aws"]),
            (("tool_ref",), "devcontainer--v2.0.0"),
        ),
    ]


def _subsection(heading: str) -> str:
    """The text of the page under `heading`, up to the next heading, with each block
    collapsed onto one line."""
    text = _text(_PAGE)
    start = text.index(f"{heading}\n")
    following = re.search(r"^#{2,3} ", text[start + len(heading) :], re.MULTILINE)
    end = len(text) if following is None else start + len(heading) + following.start()
    return "\n".join(blocks(text[start:end]))


def _in_prose(names: tuple[str, ...]) -> str:
    """`names` the way the page lists them: each in backticks, the last after an
    `and`."""
    quoted = [f"`{name}`" for name in names]
    return f"{', '.join(quoted[:-1])} and {quoted[-1]}"


# ---------------------------------------------------------------------------
# the page
# ---------------------------------------------------------------------------


def test_the_page_exists_and_says_something() -> None:
    assert _text(_PAGE).strip()


@pytest.mark.parametrize("heading", _REQUIRED_HEADINGS)
def test_the_page_has_the_section(heading: str) -> None:
    assert re.search(rf"^{re.escape(heading)}$", _text(_PAGE), re.MULTILINE), heading


def test_the_example_is_the_fixture_profile_and_validates() -> None:
    module = profile_module()
    example = json.loads(realize(_fence_after("## Example profile")))

    assert example == fixture_document()
    assert (
        module.parse_profile(example, name="example").claude.provider
        == "anthropic-oauth"
    )


def test_every_json_example_on_the_page_that_is_a_profile_validates() -> None:
    module = profile_module()
    blocks = re.findall(r"```json\n(.*?)```", _text(_PAGE), re.DOTALL)
    profiles = [json.loads(realize(block)) for block in blocks if '"schema"' in block]

    assert len(profiles) >= 2, (
        "the page shows the fixture and a Bedrock profile at least"
    )
    for document in profiles:
        assert module.parse_profile(document, name="example")


def test_a_bedrock_example_is_shown() -> None:
    blocks = re.findall(r"```json\n(.*?)```", _text(_PAGE), re.DOTALL)

    assert any(
        json.loads(realize(block)).get("claude", {}).get("provider") == "bedrock"
        for block in blocks
        if '"schema"' in block
    )


def test_every_key_of_the_schema_is_named() -> None:
    page = _text(_PAGE)
    keys = set().union(*(_schema_keys(document) for document in _documents()))

    missing = sorted(key for key in keys if f"`{key}`" not in page)

    assert missing == []
    assert {
        "instance",
        "bedrock",
        "aws_profile",
        "sso_start_url",
        "bundles",
        "tool_ref",
    } <= keys


def test_every_value_a_field_accepts_from_a_fixed_list_is_named() -> None:
    page = _text(_PAGE)
    model = profile_module("model")
    secret_entry = profile_module("secret_entry")
    fixed = [
        *model.CLAUDE_PROVIDERS,
        *model.AWS_OUTPUTS,
        *secret_entry.GITHUB_TOKEN_NAMES,
        *model.PROVIDER_SECRETS.values(),
        secret_entry.SOURCE_KEYCHAIN,
        profile_module().DEFAULT_IDENTITY_SCOPE,
        *profile_module("bundles").BUNDLES,
        *profile_module("bundles").CORE,
    ]

    missing = sorted(value for value in fixed if f"`{value}`" not in page)

    assert missing == []


def test_the_page_says_the_optional_keys_and_the_schema_stays_one() -> None:
    text = _squashed(_PAGE)

    assert "`bundles`: Optional." in text
    assert "`tool_ref`: Optional." in text
    assert "`setup`: Optional." in text
    assert "`extensions`: Optional." in text
    assert "`postAttachCommand`: Optional." in text
    assert "The five optional keys are additive" in text
    assert "so the schema version stays `1`" in text
    assert "refuses a profile that holds any of them, as an unknown key" in text
    assert (
        "no key has a default except that a profile without `bundles` gets the default"
        in text
    )


def test_the_page_names_each_bundle_with_the_commands_it_holds() -> None:
    section = _subsection("### `bundles`")
    vocabulary = profile_module("bundles")

    for name, commands in vocabulary.BUNDLE_COMMANDS.items():
        (item,) = [
            block for block in blocks(section) if block.startswith(f"- `{name}`:")
        ]
        said = item.split(":", 1)[1]
        assert [command for command in commands if f"`{command}`" not in said] == [], (
            name
        )


def test_the_page_lists_the_core_in_the_order_the_code_does() -> None:
    section = _subsection("### `bundles`")
    core = _in_prose(profile_module("bundles").CORE)

    assert f"the features {core}" in section


def test_the_page_says_what_an_absent_list_and_an_empty_list_mean() -> None:
    section = _subsection("### `bundles`")
    vocabulary = profile_module("bundles")
    default = _in_prose(vocabulary.DEFAULT_BUNDLES)
    later = _in_prose(
        tuple(
            name
            for name in vocabulary.BUNDLES
            if name not in vocabulary.DEFAULT_BUNDLES
        )
    )

    assert f"A profile that leaves `bundles` out gets {default}" in section
    assert '`"bundles": []` is the core only' in section
    assert f"{later} are installed only when the profile lists them" in collapse(
        section
    )
    assert "never read as the default" in section


def test_the_page_states_the_floor_and_the_shape_a_tool_ref_must_match() -> None:
    section = _subsection("### `tool_ref`")
    model = profile_module("model")
    limit = profile_module("fields").TOOL_REF_MAX_LENGTH

    assert f"`{model.TOOL_REF_FLOOR[model.SCHEMA_VERSION]}`" in section
    assert f"at most {limit} characters" in section
    assert "40 or 64 lower-case hexadecimal digits" in section
    assert "the shape of the text and nothing else" in section


def test_the_runtime_keys_example_is_valid_in_the_fixture_profile() -> None:
    fenced = re.findall(r"```json\n(.*?)```", _text(_PAGE), re.DOTALL)
    (example,) = [
        json.loads(block)
        for block in fenced
        if '"bundles"' in block and '"schema"' not in block
    ]

    profile = profile_module().parse_profile(
        {**fixture_document(), **example}, name="example"
    )

    assert profile.bundles == tuple(sorted(example["bundles"]))
    assert profile.tool_ref == example["tool_ref"]


def test_the_cross_field_rules_say_the_standalone_keys_stand_alone() -> None:
    section = _subsection("## Cross-field rules")

    assert (
        "`bundles`, `tool_ref`, `setup`, `extensions` and `postAttachCommand` are "
        "each checked on their own" in section
    )


def test_every_reserved_name_the_page_does_not_list_is_listed_where_it_links() -> None:
    """The page names the two a profile adds and links the rest, so the rest are on that
    page."""
    manifest = _text(Path("docs") / "environment-files.md")
    secret_entry = profile_module("secret_entry")

    missing = sorted(
        name
        for name in secret_entry.RESERVED_SECRET_NAMES
        if f"`{name}`" not in manifest
    )

    assert missing == []
    assert set(secret_entry.PROFILE_RESERVED_SECRET_NAMES) == {
        *secret_entry.RESERVED_SECRET_NAMES,
        *secret_entry.GITHUB_TOKEN_NAMES,
    }


def test_the_grammars_the_code_enforces_are_stated() -> None:
    page = _text(_PAGE)

    assert NAME_GRAMMAR in page
    assert "`repo`" in page


# A hard tab in a markdown file is a lint finding, so the page shows the tab git config
# files are indented with as four spaces, and says so.
_TAB_SHOWN_AS = " " * 4


@pytest.mark.parametrize(
    ("heading", "name"),
    [
        ("### `~/.config/git/config`", "git-credential-config"),
        ("### `~/.config/git/profile-identity`", "git-profile-identity"),
        ("### `~/.config/git/identity-<account>`", "git-identity-work-user"),
        ("### The include stanza in `~/.gitconfig`", "git-include-stanza"),
        ("### `~/.aws/config`", "aws-config"),
    ],
)
def test_each_rendered_file_shown_is_what_the_renderer_writes_for_the_example(
    heading: str, name: str
) -> None:
    assert realize(_fence_after(heading)) == golden(name).replace("\t", _TAB_SHOWN_AS)


def test_the_page_says_a_tab_is_shown_as_four_spaces() -> None:
    page = _text(_PAGE)

    assert "tab" in page
    assert "four spaces" in page
    assert "\t" not in page


def test_the_claude_section_names_what_it_writes() -> None:
    page = _text(_PAGE)

    for name in (
        "/etc/claude-code/managed-settings.json",
        "CLAUDE_CODE_USE_BEDROCK",
        "AWS_PROFILE",
        "AWS_REGION",
    ):
        assert f"`{name}`" in page, name


def test_the_page_names_the_functions_a_later_unit_calls() -> None:
    page = _text(_PAGE)

    for name in (
        "load_profile",
        "parse_profile",
        "render_credential_config",
        "render_identity",
        "ensure_identity_include",
        "render_aws_config",
        "render_claude_settings",
        "desired_state",
        "diff",
    ):
        assert f"`{name}" in page, name


def test_every_make_target_the_page_names_exists() -> None:
    defined = set(
        re.findall(r"^([A-Za-z0-9_.-]+):(?!=)", _makefile_text(), re.MULTILINE)
    )
    named = set(re.findall(r"`make ([a-z][a-z0-9-]*)", _text(_PAGE)))

    assert "profile-check" in named
    assert named <= defined, sorted(named - defined)


def test_the_page_gives_the_command_the_profiles_repository_runs() -> None:
    assert "python3 -m gd_kit.profile validate" in _text(_PAGE)


def test_the_page_says_where_a_profile_lives_and_the_code_says_the_same() -> None:
    layout = "profiles/<name>/profile.json"
    page = collapse(_text(_PAGE))

    assert layout in page
    assert "`GD_PROFILES_DIR`" in page
    for module in (profile_module("loader"), profile_module()):
        assert layout in collapse(module.__doc__ or ""), module.__name__


def test_the_page_names_every_key_profile_resolve_prints() -> None:
    page = _text(_PAGE)
    select = importlib.import_module("devcontainer_config.profile_select")
    selection = select.Selection(
        profile="demo",
        profile_file=Path("profile.json"),
        profile_ref="ref",
        tool_ref="tool",
        engine="local",
        instance="",
    )

    printed = [key for key, _ in selection.keys()]

    assert len(printed) == len(set(printed)) == 10
    assert [key for key in printed if f"`{key}`" not in page] == []


def test_every_command_the_page_runs_through_the_cli_exists() -> None:
    cli = importlib.import_module("devcontainer_config.cli")
    named = set(re.findall(r"devcontainer_config\.cli ([a-z][a-z-]*)", _text(_PAGE)))

    assert {"profile-resolve", "profile-list"} <= named
    for command in sorted(named):
        with pytest.raises(SystemExit) as raised:
            cli.main([command, "--help"])
        assert raised.value.code == 0, command


def test_the_page_says_no_value_belongs_in_a_profile() -> None:
    page = _text(_PAGE).lower()

    assert "names only" in page
    assert "never a value" in page or "no value" in page


# ---------------------------------------------------------------------------
# reachable, and stated once
# ---------------------------------------------------------------------------


def test_the_readme_links_the_page_and_lists_it_in_the_layout() -> None:
    readme = _text(Path("README.md"))

    assert "(docs/profiles.md)" in readme
    layout = readme.split("## Layout", 1)[1]
    assert "`docs/profiles.md`" in layout
    assert "0003-profiles.md" in layout


def test_kit_page_lists_the_profile_module_and_links_its_page_not_the_schema() -> None:
    kit = _text(_KIT_PAGE)
    (entry,) = [item for item in blocks(kit) if item.startswith("- `profile`:")]

    assert "profiles.md" in entry
    assert "sso_start_url" not in kit
    assert "anthropic-api-key" not in kit


def test_no_document_other_than_the_page_restates_the_schema() -> None:
    schema_only = ("sso_start_url", "tool_ref", "aws_profile")
    holders = [
        str(relative)
        for relative in (
            Path("README.md"),
            *sorted(
                path.relative_to(_root()) for path in (_root() / "docs").glob("*.md")
            ),
        )
        if all(token in _text(relative) for token in schema_only)
    ]

    assert holders == [str(_PAGE)]


@pytest.mark.parametrize("relative", [_PAGE, _ADR])
def test_every_relative_link_in_the_document_resolves(relative: Path) -> None:
    text = _text(relative)
    broken = [
        target
        for target in re.findall(r"\]\((?!https?://|#|mailto:)([^)\s#]+)", text)
        if not ((_root() / relative).parent / target).resolve().exists()
    ]

    assert broken == []


# ---------------------------------------------------------------------------
# the decision record
# ---------------------------------------------------------------------------


def test_the_record_has_the_sections_a_record_needs() -> None:
    text = _text(_ADR)

    assert text.startswith("# ")
    for section in _ADR_SECTIONS:
        assert section in text, section


def test_the_record_keeps_the_decisions_it_exists_to_keep() -> None:
    text = _text(_ADR).lower()

    for fact in (
        "private profiles repository",
        "one profile per container",
        "names only",
        "never a value",
        "declarative",
        "anthropic-oauth",
        "default",
    ):
        assert fact in text, fact


def test_the_record_links_the_schema_instead_of_repeating_it() -> None:
    text = _text(_ADR)

    assert "profiles.md" in text
    assert "sso_start_url" not in text


def test_the_page_links_the_record_and_the_record_links_the_page() -> None:
    assert "adr/0003-profiles.md" in _text(_PAGE)
    assert "../profiles.md" in _text(_ADR)


def test_the_fixture_the_page_shows_is_the_one_on_disk() -> None:
    shown = json.loads(realize(_fence_after("## Example profile")))

    assert FIXTURE.is_file()
    assert json.loads(realize(SOURCE.read_text(encoding="utf-8"))) == shown


def test_tracked_files_use_placeholders_where_the_secret_scan_refuses_numbers() -> None:
    tracked = [
        SOURCE,
        *sorted(GOLDEN.iterdir()),
        _root() / _PAGE,
    ]

    for path in tracked:
        assert re.search(r"\b\d{12}\b", path.read_text(encoding="utf-8")) is None, path


# ---------------------------------------------------------------------------
# what each sentence says is what the code does
# ---------------------------------------------------------------------------


def _squashed(relative: Path) -> str:
    return collapse(_text(relative))


_ADR = Path("docs") / "adr" / "0003-profiles.md"


def test_the_example_is_said_to_be_valid_once_its_placeholders_are_replaced() -> None:
    text = _squashed(_PAGE)

    assert "valid once each placeholder is replaced with twelve digits" in text
    assert "This is a complete, valid profile." not in text


def test_the_page_states_the_bound_on_a_user_name_and_not_a_short_code() -> None:
    text = _squashed(_PAGE)

    assert "the whole name, code included, is at most 39 characters" in text
    assert "short code" not in text


def test_the_page_links_the_reserved_names_and_names_only_the_two_a_profile_adds() -> (
    None
):
    text = _squashed(_PAGE)

    secret_entry = profile_module("secret_entry")

    assert "(environment-files.md#credential-names-and-keychain-items)" in text
    assert "`GH_TOKEN` and `GITHUB_TOKEN`" in text
    named = sorted(
        name for name in secret_entry.RESERVED_SECRET_NAMES if f"`{name}`" in text
    )
    assert named == []


def test_the_page_links_the_name_grammar_instead_of_restating_it() -> None:
    text = _squashed(_PAGE)
    grammar = profile_module("secret_entry").ENTRY_NAME_GRAMMAR
    credentials = _squashed(Path("docs") / "environment-files.md")

    assert grammar not in text
    assert f"`{grammar}`" in credentials
    assert "(environment-files.md#credential-names-and-keychain-items)" in text


def test_the_credential_rules_the_page_links_to_hold_the_reserved_names() -> None:
    page = _squashed(Path("docs") / "environment-files.md")

    assert "#### Credential names and keychain items" in _text(
        Path("docs") / "environment-files.md"
    )
    assert (
        "Reserved names are refused however well-formed: `PATH`, `LD_PRELOAD`" in page
    )


def test_the_page_says_what_the_problems_of_the_error_hold() -> None:
    text = _squashed(_PAGE)

    assert "without the `ERROR: <file>:` prefix" in text
    assert "with the same lines in its `problems`" not in text


def test_the_page_says_an_unreadable_file_exits_two_and_an_invalid_one_exits_one() -> (
    None
):
    section = _squashed(_PAGE).split("## Checking a profile")[1]

    assert "cannot be read, or the path is not supplied, exits 2" in section
    assert "a profile that is read and is not valid exits 1" in section
    assert "PROFILE_FILE" in section
    assert "in the environment" in section


def test_exit_codes_belong_to_the_module_command_and_the_make_rule_is_linked() -> None:
    section = _squashed(_PAGE).split("## Checking a profile")[1]
    command = (
        "`python3 -m gd_kit.profile validate` prints `approved: <name>` and exits 0"
    )

    assert command in section
    assert section.index(command) < section.index("exits 1") < section.index("exits 2")
    assert "is the same command as" not in section
    assert "(gd-kit.md#commands)" in section


def test_the_decision_record_does_not_call_a_provider_the_default() -> None:
    text = _squashed(_ADR)

    assert "The default Claude provider" not in text
    assert "`anthropic-oauth` is the provider that needs no secret" in text


def test_the_decision_record_links_the_placeholder_reason_instead_of_restating_it() -> (
    None
):
    text = _squashed(_ADR)

    assert "twelve-digit" not in text
    assert "(../profiles.md#example-profile)" in text
    assert "## Example profile" in _text(_PAGE)


def test_the_page_states_the_label_rule_the_code_applies() -> None:
    text = _squashed(_PAGE)

    assert (
        "A label is a non-empty string of printable characters with no quote." in text
    )
    assert "carriage return" not in text
