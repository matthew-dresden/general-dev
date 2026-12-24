"""The shipped Claude provider templates, and what a push does with one.

`.devcontainer/claude-providers/<provider>.json` is the template of each provider
`gd_kit.profile.model` lists, five files and no other. The profile adds to a template
and never rewrites it, so each has to render through `render_claude_settings` for a
profile that uses its provider, and the `bedrock` template must not set the three
variables the profile owns. A push reads the template of the profile's own provider and
fails, naming the path, when it is missing, is not JSON, is nested too deeply or is not
a JSON object, and `docs/profiles.md` says so.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from deep_json import (
    deep_text,
    names_the_file_and_nothing_in_it,
    over_deep_documents,
    refusal,
)
from devcontainer_config.repo import find_root
from gd_kit.nesting import MAX_NESTING_DEPTH
from gd_kit.profile import Profile
from markdown_blocks import blocks, collapse
from profile_push_support import (
    a_container,
    a_mac,
    module,
    profile_of,
    push_profile,
    verify_profile,
)
from profile_support import profile_module

_PROVIDERS = profile_module("model").CLAUDE_PROVIDERS
_OWNED_BY_THE_PROFILE = ("CLAUDE_CODE_USE_BEDROCK", "AWS_PROFILE", "AWS_REGION")
_SETTINGS = "/etc/claude-code/managed-settings.json"


def _shipped() -> Path:
    directory = (
        find_root(Path(__file__).resolve().parent)
        / ".devcontainer"
        / "claude-providers"
    )
    assert directory.is_dir(), f"{directory} does not exist"
    return directory


def _template(provider: str) -> dict[str, object]:
    path = _shipped() / f"{provider}.json"
    assert path.is_file(), f"{path} does not exist"
    template = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(template, dict)
    return template


def _profile_using(provider: str) -> Profile:
    """A valid profile whose Claude provider is `provider`, with the secret it needs."""
    needed = profile_module("model").PROVIDER_SECRETS.get(provider)
    claude: dict[str, object] = {"provider": provider}
    if provider == "bedrock":
        claude["bedrock"] = {"aws_profile": "example-dev", "region": "us-east-1"}
    return profile_of(
        (("claude",), claude),
        (("secrets",), {} if needed is None else {needed: {"source": "keychain"}}),
    )


def test_there_is_one_template_for_each_provider_and_no_other_file() -> None:
    shipped = sorted(path.name for path in _shipped().iterdir())

    assert shipped == sorted(f"{provider}.json" for provider in _PROVIDERS)


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_each_provider_template_renders_into_managed_settings(
    provider: str, tmp_path: Path
) -> None:
    push = module("profile_push")
    profile = _profile_using(provider)
    template = _template(provider)
    rendered = profile_module().render_claude_settings(profile, template)
    mac, values = a_mac(with_any_service="the-value-of-a-secret")
    container = a_container(tmp_path, values)

    push_profile(profile, container, mac, templates_dir=_shipped())

    assert json.loads(container.read(_SETTINGS)) == rendered
    assert container.read(_SETTINGS) == push.managed_settings_text(profile, template)
    assert verify_profile(profile, container, templates_dir=_shipped()).ok


def test_a_push_reads_the_templates_from_the_shipped_folder() -> None:
    root = find_root(Path(__file__).resolve().parent)

    assert module("profile_push").provider_templates_dir(root) == _shipped()


def test_the_bedrock_template_sets_none_of_the_three_variables_the_profile_owns() -> (
    None
):
    env = _template("bedrock").get("env", {})
    assert isinstance(env, dict)
    assert not [name for name in _OWNED_BY_THE_PROFILE if name in env]


@pytest.mark.parametrize("provider", [name for name in _PROVIDERS if name != "bedrock"])
def test_a_template_that_is_not_bedrock_is_never_given_the_bedrock_variables(
    provider: str,
) -> None:
    profile = _profile_using(provider)
    rendered = profile_module().render_claude_settings(profile, _template(provider))

    assert not [
        name for name in _OWNED_BY_THE_PROFILE if name in rendered.get("env", {})
    ]


def test_a_missing_provider_template_fails_naming_the_path(tmp_path: Path) -> None:
    push = module("profile_push")
    mac, values = a_mac()
    container = a_container(tmp_path / "container", values)
    empty = tmp_path / "templates"
    empty.mkdir()

    with pytest.raises(push.PushError) as raised:
        push_profile(profile_of(), container, mac, templates_dir=empty)

    assert str(empty / "anthropic-oauth.json") in str(raised.value)
    assert container.calls == [] and mac.calls == [], (
        "nothing is touched before the template"
    )


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("{not json", "is not valid JSON"),
        ("[]", "must be a JSON object"),
        ('"text"', "must be a JSON object"),
    ],
)
def test_a_template_that_is_not_a_json_object_fails_naming_the_path(
    tmp_path: Path, text: str, problem: str
) -> None:
    push = module("profile_push")
    (tmp_path / "anthropic-oauth.json").write_text(text, encoding="utf-8")

    with pytest.raises(push.PushError) as raised:
        push.load_provider_template(tmp_path, "anthropic-oauth")

    assert str(tmp_path / "anthropic-oauth.json") in str(raised.value)
    assert problem in str(raised.value)


@over_deep_documents
def test_a_template_nested_too_deeply_fails_naming_the_path(
    tmp_path: Path, shape: str, depth: int
) -> None:
    push = module("profile_push")
    marker = uuid.uuid4().hex
    path = tmp_path / "anthropic-oauth.json"
    path.write_text(deep_text(shape, depth, json.dumps(marker)), encoding="utf-8")

    message = refusal(
        lambda: push.load_provider_template(tmp_path, "anthropic-oauth"), push.PushError
    )

    names_the_file_and_nothing_in_it(message, path, marker)


def test_the_profile_reference_lists_every_refusal_of_a_template() -> None:
    """The page says when a push stops for the template, and that is every case the
    loader refuses: missing, not JSON, nested too deeply, not an object. The limit is
    stated once, in the schema reference, and this sentence links to it."""
    page = find_root(Path(__file__).resolve().parent) / "docs" / "profiles.md"
    found = [
        flat
        for flat in map(collapse, blocks(page.read_text(encoding="utf-8")))
        if "A push stops, naming the path," in flat
    ]

    assert len(found) == 1, f"{page} has {len(found)} blocks that say when a push stops"
    for refusal_of_the_loader in ("is missing", "is not JSON", "is not a JSON object"):
        assert refusal_of_the_loader in found[0], found[0]
    assert "is nested too deeply" in found[0], found[0]
    assert "(#schema-reference)" in found[0], "the limit is linked and not repeated"
    assert str(MAX_NESTING_DEPTH) not in found[0], found[0]


def test_a_template_the_profile_cannot_render_fails_naming_the_provider(
    tmp_path: Path,
) -> None:
    push = module("profile_push")
    clashing = {"env": {"AWS_PROFILE": "from-the-template"}}
    (tmp_path / "bedrock.json").write_text(json.dumps(clashing), encoding="utf-8")
    profile = _profile_using("bedrock")

    with pytest.raises(push.PushError, match="bedrock"):
        push.managed_settings_text(
            profile, push.load_provider_template(tmp_path, "bedrock")
        )
