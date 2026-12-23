"""The functions behind `profile-override`, called directly.

`tests/test_override_config.py` runs the command and reads what it prints. These cases call the
functions it is made of, for what a command's output makes awkward to say: that the names the
override gives are the names the selection prints (one source for both), that the path Claude keeps
its state in is one value in two places (decision D17), and that a base configuration of the wrong
shape is refused at the field that is wrong.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from build_support import (
    CONFIG_DIR,
    PROJECT,
    REPO_CONFIG_DIR,
    WORKSPACES_ROOT,
    base_configuration,
    bundle_features,
    core_features,
    golden_features,
)
from devcontainer_config import containers, override_config, profile_select, repo
from gd_kit.profile.bundles import (
    BUNDLE_COMMANDS,
    BUNDLES_ENV,
    DEFAULT_BUNDLES,
    LAYOUT_ENV,
    LEGACY_BUNDLES,
    LEGACY_FEATURE_IDS,
    LEGACY_LAYOUT,
    TOOL_REF_ENV,
)

PROFILE = "demo"
REF = "profiles/demo/v1.0.0"
LOCAL = override_config.EngineEnvironment(kind="local", values={})


def override_for(
    configuration: Mapping[str, object] | None = None,
    engine: override_config.EngineEnvironment = LOCAL,
    profile: str = PROFILE,
    bundles: Sequence[str] = DEFAULT_BUNDLES,
    tool_ref: str | None = None,
    config_dir: str = CONFIG_DIR,
) -> override_config.JsonObject:
    """The override for `profile`, by default over a config folder that does not exist, which holds
    no `bundles` folder and so is one from before bundles, and the four bundles that folder has.

    A config of that layout holds the features of the four, so it has the ones of release 1.0.0
    unless the case gives its own `features`, and one that has a `bundles` folder holds the core."""
    legacy = not (Path(config_dir) / "bundles").is_dir()
    held = {"features": golden_features()} if legacy else {}
    base = (
        base_configuration(**held)["configuration"]
        if configuration is None
        else {**held, **configuration}
    )
    assert isinstance(base, dict)
    return override_config.build_override(
        {str(key): value for key, value in base.items()},
        profile=profile,
        profile_ref=REF,
        bundles=bundles,
        tool_ref=tool_ref,
        engine=engine,
        config_dir=config_dir,
        workspaces_root=WORKSPACES_ROOT,
    )


def selection(profile: str) -> profile_select.Selection:
    return profile_select.Selection(
        profile=profile,
        profile_file=Path("profile.json"),
        profile_ref=REF,
        tool_ref="",
        engine="local",
        instance="",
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
        ("features", ["not", "an", "object"], "object"),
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


# ---------------------------------------------------------------------------
# the features and the record of the selection
# ---------------------------------------------------------------------------

REAL = str(REPO_CONFIG_DIR)
EC2 = override_config.EngineEnvironment(
    kind="ec2", values={override_config.SSM_PREFIX_VARIABLE: "/devcontainer/general-dev"}
)


def test_the_bundle_an_ec2_engine_needs_is_the_one_that_puts_the_aws_cli_on_the_path() -> None:
    assert "aws" in BUNDLE_COMMANDS[override_config.AWS_BUNDLE]


def test_the_override_installs_the_core_and_the_bundles_it_is_given_and_records_them() -> None:
    override = override_for(
        bundles=("aws", "terraform"), tool_ref="devcontainer--v2.0.0", config_dir=REAL
    )

    features = override["features"]
    environment = override["containerEnv"]
    assert isinstance(features, dict) and isinstance(environment, dict)
    assert list(features) == [
        *core_features(),
        *bundle_features("aws"),
        *bundle_features("terraform"),
    ]
    assert environment[BUNDLES_ENV] == "aws,terraform"
    assert environment[TOOL_REF_ENV] == "devcontainer--v2.0.0"


def test_a_profile_that_pins_nothing_records_an_empty_tool_ref_and_not_none() -> None:
    environment = override_for(config_dir=REAL)["containerEnv"]

    assert isinstance(environment, dict)
    assert environment[TOOL_REF_ENV] == ""
    assert environment[BUNDLES_ENV] == ",".join(DEFAULT_BUNDLES)


def test_a_config_folder_before_bundles_has_the_features_of_the_base_unchanged() -> None:
    held: dict[str, object] = {
        **golden_features(),
        "ghcr.io/example/features/held:1": {"option": True},
    }

    override = override_for({"features": held}, bundles=LEGACY_BUNDLES)

    assert override["features"] == held


def _tagged(feature_id: str, tag: str) -> str:
    name, colon, _ = feature_id.rpartition(":")
    assert colon, f"{feature_id} has no version tag to replace"
    return f"{name}{tag}"


@pytest.mark.parametrize("tag", [":99", "@sha256:" + "0" * 64], ids=["other tag", "digest"])
def test_a_config_folder_before_bundles_holds_the_four_whatever_version_they_are_at(
    tag: str,
) -> None:
    """A release keeps the versions it shipped, so a bump in this checkout's bundle files does not
    make the release refuse to build."""
    held = {_tagged(feature_id, tag): options for feature_id, options in golden_features().items()}

    override = override_for({"features": held}, bundles=LEGACY_BUNDLES)

    assert override["features"] == held


def test_a_config_folder_before_bundles_that_lacks_a_feature_of_the_four_is_refused_by_name() -> (
    None
):
    (missing,) = [
        feature_id
        for feature_id in LEGACY_FEATURE_IDS
        if feature_id.endswith("kubectl-helm-minikube")
    ]
    held = {
        key: value for key, value in golden_features().items() if not key.startswith(f"{missing}:")
    }

    with pytest.raises(override_config.OverrideConfigError) as error:
        override_for({"features": held}, bundles=LEGACY_BUNDLES)

    assert f"lacks: {missing}\n" in str(error.value)
    assert "no bundles folder" in str(error.value)


def test_a_config_folder_before_bundles_refuses_the_core_only() -> None:
    with pytest.raises(override_config.OverrideConfigError, match=", ".join(LEGACY_BUNDLES)):
        override_for(bundles=())


def test_an_ec2_engine_is_refused_without_the_aws_bundle_and_built_with_it() -> None:
    with pytest.raises(override_config.OverrideConfigError, match="ec2.*aws"):
        override_for(engine=EC2, bundles=("terraform",), config_dir=REAL)

    override = override_for(engine=EC2, bundles=(override_config.AWS_BUNDLE,), config_dir=REAL)

    assert isinstance(override["features"], dict)
    assert set(bundle_features(override_config.AWS_BUNDLE)) <= set(override["features"])


def test_a_bundle_file_that_cannot_be_used_is_an_override_error_that_names_it(
    tmp_path: Path,
) -> None:
    (tmp_path / "bundles").mkdir()
    (tmp_path / "bundles" / "aws.json").write_text("not json", encoding="utf-8")

    with pytest.raises(
        override_config.OverrideConfigError, match=re.escape(str(tmp_path / "bundles" / "aws.json"))
    ):
        override_for(bundles=("aws",), config_dir=str(tmp_path))


def test_a_bundle_name_that_is_not_a_bundle_cannot_reach_the_record_of_the_bundles() -> None:
    """The names are written to the container's environment joined by commas, so a name with a
    comma in it, which a file can be called, would record two."""
    with pytest.raises(override_config.OverrideConfigError, match="is not the name of a bundle"):
        override_for(bundles=("evil,aws",), config_dir=REAL)


# The one rule left of the agent a profile used to configure (docs/adr/0005 states it). The file
# whose presence sets it off is written in two parts, so this module does not name the agent.
_LEGACY_FILE = "open" + "code" + ".json"
_LEGACY_VARIABLES = ("ZAI_ENABLED", "OPENROUTER_ENABLED")


def _environment_of(config_dir: Path) -> Mapping[str, object]:
    """The `containerEnv` of the override over a config folder from before bundles."""
    environment = override_for(bundles=LEGACY_BUNDLES, config_dir=str(config_dir))["containerEnv"]
    assert isinstance(environment, dict)
    return environment


def test_a_config_folder_from_before_bundles_records_its_layout_and_one_with_bundles_does_not(
    tmp_path: Path,
) -> None:
    """The container records the one fact about the image that the bundles it was built with do
    not say: release 1.0.0 installs gcloud and the Python tools in every container, so a check of
    what the container holds has to know the layout the image was built from."""
    legacy = _environment_of(tmp_path / "before-bundles")
    current = override_for(config_dir=str(REPO_CONFIG_DIR), bundles=("aws",))["containerEnv"]
    assert isinstance(current, dict)

    assert legacy.get(LAYOUT_ENV) == LEGACY_LAYOUT
    assert LAYOUT_ENV not in current


def test_a_config_folder_with_the_legacy_file_turns_both_provider_variables_off(
    tmp_path: Path,
) -> None:
    (tmp_path / _LEGACY_FILE).write_text("{}\n", encoding="utf-8")

    environment = _environment_of(tmp_path)

    assert {name: environment.get(name) for name in _LEGACY_VARIABLES} == {
        name: "0" for name in _LEGACY_VARIABLES
    }
    assert override_config.legacy_toggles(str(tmp_path)) == {
        name: "0" for name in _LEGACY_VARIABLES
    }


def test_a_config_folder_without_the_legacy_file_sets_neither_provider_variable(
    tmp_path: Path,
) -> None:
    environment = _environment_of(tmp_path)

    assert [name for name in _LEGACY_VARIABLES if name in environment] == []
    assert override_config.legacy_toggles(str(tmp_path)) == {}


def test_a_folder_named_as_the_legacy_file_is_not_the_legacy_file(tmp_path: Path) -> None:
    (tmp_path / _LEGACY_FILE).mkdir()

    environment = _environment_of(tmp_path)

    assert [name for name in _LEGACY_VARIABLES if name in environment] == []
