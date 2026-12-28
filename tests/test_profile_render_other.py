"""The AWS and Claude renderers, and what holds for every renderer.

`render_aws_config` is the only writer of `~/.aws/config` now that the `jq` program
postCreate ran has been removed. Its text is the same bytes that program wrote: the
golden file `tests/data/profiles/golden/aws-config` is that program's own output for the
fixture's profiles, and this suite is its only specification. The Claude renderer takes
the provider template the caller loaded and returns the managed settings, adding the
Bedrock variables from the profile when the provider is Bedrock, `AWS_PROFILE` among
them only when `aws.profiles` defines the profile.

Every renderer is pure and deterministic: nothing here imports a module that reaches the
file system or a process, and the same profile gives the same output in every
interpreter, whatever its hash seed.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from profile_support import (
    FIXTURE,
    changed,
    fixture_document,
    golden,
    profile_module,
    template,
)

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "PROFILE_RENDER_OTHER_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0


def _profile(
    *edits: tuple[tuple[str, ...], object], document: dict[str, Any] | None = None
) -> Any:
    base = fixture_document() if document is None else document
    return profile_module().parse_profile(changed(base, *edits), name="demo")


def _bedrock(region: str = "us-east-1", aws_profile: str = "example-dev") -> Any:
    return _profile(
        (
            ("claude",),
            {
                "provider": "bedrock",
                "bedrock": {"aws_profile": aws_profile, "region": region},
            },
        )
    )


# ---------------------------------------------------------------------------
# ~/.aws/config
# ---------------------------------------------------------------------------


def test_the_aws_config_is_the_golden_file_byte_for_byte() -> None:
    assert profile_module().render_aws_config(_profile()) == golden("aws-config")


def test_the_fixture_gives_each_aws_profile_an_account_name_that_is_not_its_key() -> (
    None
):
    """A renderer that read the key for the account name would pass the golden file if
    the two were equal, so the fixture keeps them apart."""
    profiles = fixture_document()["aws"]["profiles"]

    assert profiles
    for name, entry in profiles.items():
        assert entry["account_name"] != name


def test_every_profile_is_a_block_and_a_blank_line_follows_each() -> None:
    text = profile_module().render_aws_config(_profile())

    assert text.endswith("sso_auto_populated = true\n\n")
    assert text.count("[profile ") == 2
    assert text.count("\n\n") == 2


def test_the_profiles_are_written_in_the_order_the_file_declares_them() -> None:
    document = fixture_document()
    document["aws"]["profiles"] = dict(
        reversed(list(document["aws"]["profiles"].items()))
    )
    document["aws"]["export"] = []

    text = profile_module().render_aws_config(_profile(document=document))

    assert text.index("[profile example-prod]") < text.index("[profile example-dev]")


@pytest.mark.parametrize("output", ["json", "yaml", "yaml-stream", "text", "table"])
def test_the_output_line_is_the_profiles_output_in_every_block(output: str) -> None:
    text = profile_module().render_aws_config(_profile((("aws", "output"), output)))

    assert text.count(f"output = {output}\n") == 2


def test_without_aws_profiles_the_config_is_empty() -> None:
    profile = _profile(
        (("aws", "profiles"), {}), (("aws", "export"), []), (("aws", "output"), "json")
    )

    assert profile_module().render_aws_config(profile) == ""


def test_one_profile_is_one_block_ending_in_a_blank_line() -> None:
    document = fixture_document()
    del document["aws"]["profiles"]["example-prod"]

    text = profile_module().render_aws_config(_profile(document=document))

    assert text == golden("aws-config").split("\n\n")[0] + "\n\n"


def test_each_line_maps_one_profile_field_to_the_key_the_cli_reads() -> None:
    document = fixture_document()
    entry = document["aws"]["profiles"]["example-dev"]
    lines = dict(
        line.split(" = ", 1)
        for line in profile_module()
        .render_aws_config(_profile())
        .split("\n\n")[0]
        .splitlines()[1:]
    )

    assert lines == {
        "sso_start_url": entry["sso_start_url"],
        "sso_region": entry["sso_region"],
        "sso_account_name": entry["account_name"],
        "sso_account_id": entry["account_id"],
        "sso_role_name": entry["role_name"],
        "region": entry["region"],
        "output": document["aws"]["output"],
        "sso_auto_populated": "true",
    }


def test_a_profile_built_by_hand_with_aws_profiles_and_no_output_is_refused() -> None:
    module = profile_module()
    profile = _profile()
    unfinished = dataclasses.replace(
        profile, aws=dataclasses.replace(profile.aws, output=None)
    )

    with pytest.raises(module.RenderError, match="aws.output"):
        module.render_aws_config(unfinished)


# ---------------------------------------------------------------------------
# the Claude managed settings
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("provider", ["anthropic-oauth", "zai"])
def test_a_provider_without_bedrock_gets_its_template_unchanged(provider: str) -> None:
    profile = _profile((("claude",), {"provider": provider}))

    assert profile_module().render_claude_settings(
        profile, template(provider)
    ) == template(provider)


def test_the_template_is_copied_not_shared_and_is_left_as_it_was() -> None:
    module = profile_module()
    given = template("zai")
    before = copy.deepcopy(given)

    rendered = module.render_claude_settings(_profile(), given)
    rendered["env"]["INJECTED"] = "1"
    rendered["added"] = True

    assert given == before


def test_bedrock_adds_the_three_variables_from_the_profile() -> None:
    module = profile_module()
    settings = module.render_claude_settings(
        _bedrock(region="eu-west-1"), template("bedrock")
    )

    assert settings["env"] == {
        **template("bedrock")["env"],
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "AWS_PROFILE": "example-dev",
        "AWS_REGION": "eu-west-1",
    }
    assert settings["model"] == template("bedrock")["model"]


def test_bedrock_without_an_aws_profile_entry_omits_aws_profile() -> None:
    """`aws.export` alone is a valid bedrock profile, and it gives the container the
    exported session's own AWS variables and no `~/.aws/config` entry to answer
    `AWS_PROFILE` with. An `AWS_PROFILE` the container cannot resolve would have the
    SDKs defer the exported session's static credentials to the profile and then fail
    to load any credentials, so the render sets the two variables that need nothing
    from `aws.profiles` and leaves `AWS_PROFILE` out."""
    profile = _profile(
        (("aws", "profiles"), {}),
        (
            ("claude",),
            {
                "provider": "bedrock",
                "bedrock": {"aws_profile": "example-dev", "region": "eu-west-1"},
            },
        ),
    )

    assert profile_module().render_claude_settings(profile, template("bedrock"))[
        "env"
    ] == {
        **template("bedrock")["env"],
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "AWS_REGION": "eu-west-1",
    }


def test_the_bedrock_region_is_the_one_in_claude_bedrock_not_the_profiles_own() -> None:
    settings = profile_module().render_claude_settings(
        _bedrock(region="ap-southeast-2"), template("bedrock")
    )

    assert settings["env"]["AWS_REGION"] == "ap-southeast-2"


def test_bedrock_makes_the_env_block_when_the_template_has_none() -> None:
    settings = profile_module().render_claude_settings(_bedrock(), template("bare"))

    assert sorted(settings["env"]) == [
        "AWS_PROFILE",
        "AWS_REGION",
        "CLAUDE_CODE_USE_BEDROCK",
    ]


@pytest.mark.parametrize(
    "key", ["CLAUDE_CODE_USE_BEDROCK", "AWS_PROFILE", "AWS_REGION"]
)
def test_a_template_that_already_sets_a_bedrock_variable_is_refused(key: str) -> None:
    module = profile_module()
    given = {"env": {key: "from-the-template"}}

    with pytest.raises(module.RenderError) as raised:
        module.render_claude_settings(_bedrock(), given)

    assert key in str(raised.value)
    assert "profile" in str(raised.value)


@pytest.mark.parametrize("given", [[], "text", 5, None])
def test_a_template_that_is_not_an_object_is_refused(given: object) -> None:
    module = profile_module()

    with pytest.raises(module.RenderError, match="template"):
        module.render_claude_settings(_profile(), given)


@pytest.mark.parametrize("env", [[], "text", 5, None])
def test_a_template_whose_env_is_not_an_object_is_refused(env: object) -> None:
    module = profile_module()

    with pytest.raises(module.RenderError, match="env"):
        module.render_claude_settings(_bedrock(), {"env": env})


def test_a_bedrock_profile_that_lost_its_settings_is_refused_rather_than_guessed() -> (
    None
):
    module = profile_module()
    broken = dataclasses.replace(
        _bedrock(), claude=module.Claude(provider="bedrock", bedrock=None)
    )

    with pytest.raises(module.RenderError, match="bedrock"):
        module.render_claude_settings(broken, template("bedrock"))


def test_the_settings_are_the_same_every_time() -> None:
    module = profile_module()

    assert module.render_claude_settings(_bedrock(), template("bedrock")) == (
        module.render_claude_settings(_bedrock(), template("bedrock"))
    )


# ---------------------------------------------------------------------------
# no renderer touches the machine
# ---------------------------------------------------------------------------

_PURE = (
    "model",
    "fields",
    "secret_entry",
    "validate",
    "render_git",
    "render_aws",
    "render_agents",
    "state",
)
_REACHES_THE_MACHINE = {
    "os",
    "pathlib",
    "subprocess",
    "shutil",
    "tempfile",
    "io",
    "socket",
    "glob",
    "fileinput",
    "urllib",
    "http",
}


def _source(module: str) -> Path:
    return (
        find_root(Path(__file__).resolve().parent)
        / "packages"
        / "gd-kit"
        / "src"
        / "gd_kit"
        / "profile"
        / f"{module}.py"
    )


@pytest.mark.parametrize("module", _PURE)
def test_a_pure_module_imports_nothing_that_reaches_the_file_system_or_a_process(
    module: str,
) -> None:
    tree = ast.parse(_source(module).read_text(encoding="utf-8"))
    imported = {
        name.split(".")[0]
        for node in ast.walk(tree)
        for name in (
            [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
            if isinstance(node, ast.ImportFrom) and node.level == 0
            else []
        )
    }

    assert imported & _REACHES_THE_MACHINE == set()


@pytest.mark.parametrize("module", _PURE)
def test_a_pure_module_never_calls_open_print_or_input(module: str) -> None:
    tree = ast.parse(_source(module).read_text(encoding="utf-8"))
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }

    assert called & {"open", "print", "input", "exec", "eval", "__import__"} == set()


# ---------------------------------------------------------------------------
# the same input gives the same bytes
# ---------------------------------------------------------------------------

_RENDER_ALL = """
import json, sys
from gd_kit import profile as p
document = json.load(open(sys.argv[1], encoding="utf-8"))
document["github"]["orgs"] = {"zeta-org": "work-user", "alpha-org": "personal-user"}
profile = p.parse_profile(document, name="demo")
state = p.desired_state(profile)
print(json.dumps({
    "credentials": p.render_credential_config(profile),
    "identity": p.render_identity(profile),
    "aws": p.render_aws_config(profile),
    "claude": p.render_claude_settings(profile, {"env": {"A": "1"}}),
    "files": sorted(state.files),
    "secrets": sorted(state.secrets),
    "identity_map": sorted(state.identity.items()),
}, sort_keys=False))
"""


def _render_all(hash_seed: str) -> str:
    source = find_root(Path(__file__).resolve().parent) / "packages" / "gd-kit" / "src"
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(source),
        "PYTHONHASHSEED": hash_seed,
    }
    done = subprocess.run(
        [sys.executable, "-c", _RENDER_ALL, str(FIXTURE)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_every_renderer_gives_the_same_bytes_whatever_the_hash_seed() -> None:
    outputs = {_render_all(seed) for seed in ("0", "1", "2", "12345")}

    assert len(outputs) == 1
    assert json.loads(outputs.pop())["credentials"]
