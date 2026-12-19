"""The functions behind `profile-override`, called directly.

`tests/test_override_config.py` runs the command and reads what it prints. These cases call the
functions it is made of, for what a command's output makes awkward to say: that the names the
override gives are the names the selection prints (one source for both), that the path Claude keeps
its state in is one value in two places (decision D17), and that a base configuration of the wrong
shape is refused at the field that is wrong.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
from build_support import CONFIG_DIR, PROJECT, WORKSPACES_ROOT, base_configuration
from devcontainer_config import containers, override_config, profile_select, repo

PROFILE = "demo"
REF = "profiles/demo/v1.0.0"
LOCAL = override_config.EngineEnvironment(kind="local", values={})


def override_for(
    configuration: Mapping[str, object] | None = None,
    engine: override_config.EngineEnvironment = LOCAL,
    profile: str = PROFILE,
) -> override_config.JsonObject:
    base = base_configuration()["configuration"] if configuration is None else configuration
    assert isinstance(base, dict)
    return override_config.build_override(
        {str(key): value for key, value in base.items()},
        profile=profile,
        profile_ref=REF,
        toggles={"ZAI_ENABLED": "1", "OPENROUTER_ENABLED": "0"},
        engine=engine,
        config_dir=CONFIG_DIR,
        workspaces_root=WORKSPACES_ROOT,
    )


def selection(profile: str) -> profile_select.Selection:
    return profile_select.Selection(
        profile=profile,
        profile_file=Path("profile.json"),
        profile_ref=REF,
        engine="local",
        instance="",
        opencode_toggles={},
    )


def test_the_names_of_the_override_are_the_names_the_selection_prints() -> None:
    chosen = selection(PROFILE)
    override = override_for()

    mounts = override["mounts"]
    assert isinstance(mounts, list)
    sources = [mount["source"] for mount in mounts if isinstance(mount, dict)]
    assert chosen.workspace_volume == f"{PROJECT}-{PROFILE}"
    assert override["workspaceMount"] == (
        f"source={chosen.workspace_volume},target={WORKSPACES_ROOT},type=volume"
    )
    assert chosen.claude_volume in sources
    run_args = override["runArgs"]
    assert isinstance(run_args, list)
    assert chosen.container_name in run_args


def test_claude_state_is_one_path_for_the_mount_and_the_environment() -> None:
    override = override_for()

    environment = override["containerEnv"]
    mounts = override["mounts"]
    assert isinstance(environment, dict) and isinstance(mounts, list)
    claude = [
        m for m in mounts if isinstance(m, dict) and m["source"] == repo.claude_volume(PROFILE)
    ]
    assert [mount["target"] for mount in claude] == [repo.CLAUDE_STATE_DIR]
    assert environment[override_config.CLAUDE_CONFIG_DIR_VARIABLE] == repo.CLAUDE_STATE_DIR
    assert repo.CLAUDE_STATE_DIR == "/home/vscode/.claude-state"


def test_the_labels_the_build_owns_are_the_labels_the_listing_reads() -> None:
    assert containers.PROJECT_LABEL == "devcontainer.project"
    assert containers.PROFILE_LABEL == "devcontainer.profile"
    assert containers.PROFILE_REF_LABEL == "devcontainer.profile.ref"


def test_a_base_without_a_build_section_is_carried_through_without_one() -> None:
    configuration = {"image": "an-image", "remoteUser": "vscode"}

    override = override_for(configuration)

    assert "build" not in override
    assert override["image"] == "an-image"


@pytest.mark.parametrize(
    ("key", "value", "shape"),
    [
        ("containerEnv", ["not", "an", "object"], "object"),
        ("build", "Dockerfile", "object"),
        ("runArgs", {"not": "an array"}, "array"),
        ("mounts", "source=a,target=b", "array"),
    ],
)
def test_a_field_of_the_wrong_shape_is_refused_by_name(key: str, value: object, shape: str) -> None:
    with pytest.raises(override_config.OverrideConfigError, match=f"`{key}`.*{shape}"):
        override_for({key: value})


@pytest.mark.parametrize("last", ["--name", "--label", "-l"])
def test_run_args_that_end_before_the_value_of_an_option_are_refused(last: str) -> None:
    with pytest.raises(override_config.OverrideConfigError, match=f"ends with {last}"):
        override_for({"runArgs": ["--init", last]})


def test_every_problem_with_the_arguments_is_in_the_one_failure() -> None:
    with pytest.raises(override_config.OverrideConfigError) as raised:
        override_config.parse_settings(["PROFILE_REF=", "nonsense", "ENGINE_KIND=moon"])

    message = str(raised.value)
    for fragment in ("PROFILE_REF is empty", "'nonsense' is not KEY=VALUE", "moon", "PROFILE_FILE"):
        assert fragment in message, message


def test_an_engine_that_names_no_kind_is_refused_by_the_patch_itself() -> None:
    with pytest.raises(override_config.OverrideConfigError, match="not a kind"):
        override_config.engine_patch(override_config.EngineEnvironment(kind="moon", values={}))


def test_what_the_container_is_told_has_no_value_in_it() -> None:
    environment = override_config.engine_patch(
        override_config.EngineEnvironment(
            kind="azure", values={override_config.VAULT_NAME_VARIABLE: "a-vault"}
        )
    )

    assert environment == {
        "DEVCONTAINER_ENGINE_KIND": "azure",
        "DEVCONTAINER_VAULT_NAME": "a-vault",
    }
