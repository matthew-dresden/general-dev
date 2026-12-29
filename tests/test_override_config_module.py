"""The functions behind `profile-override`, called directly.

`tests/test_override_config.py` runs the command and reads what it prints. These cases
call the functions it is made of, for what a command's output makes awkward to say: that
the names the override gives are the names the selection prints (one source for both),
that the path Claude keeps its state in is one value in two places (decision D17), that
a base configuration of the wrong shape is refused at the field that is wrong, and that
what `read-configuration` printed, which echoes the operator's `devcontainer.json`, is
refused in one error when it nests past the limit of a file.
"""

from __future__ import annotations

import errno
import json
import os
import re
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from build_support import (
    CHECKOUT,
    PROJECT,
    REPO_CONFIG_DIR,
    WORKSPACES_ROOT,
    base_configuration,
    bundle_features,
    core_features,
)
from deep_json import (
    deep_text,
    names_the_file_and_nothing_in_it,
    over_deep_documents,
    refusal,
)
from devcontainer_config import containers, override_config, profile_select, repo
from gd_kit.nesting import MAX_NESTING_DEPTH
from gd_kit.profile.bundles import (
    BUNDLES_ENV,
    DEFAULT_BUNDLES,
    TOOL_REF_ENV,
)
from gd_kit.profile.model import SCHEMA_VERSION, TOOL_REF_FLOOR
from refusal_support import name_too_long, raised_error

PROFILE = "demo"
REF = "profiles/demo/v1.0.0"
LOCAL = override_config.EngineEnvironment(kind="local", values={})


def override_for(
    configuration: Mapping[str, object] | None = None,
    engine: override_config.EngineEnvironment = LOCAL,
    profile: str = PROFILE,
    bundles: Sequence[str] = DEFAULT_BUNDLES,
    tool_ref: str | None = None,
    config_dir: str = str(REPO_CONFIG_DIR),
    extensions: Sequence[str] = (),
    post_attach_command: str | None = None,
) -> override_config.JsonObject:
    """The override for `profile`, by default over this repository's own config folder,
    which holds the core in its `devcontainer.json` and the files of the bundles in its
    `bundles` folder, and the four default bundles. `extensions` and
    `post_attach_command` are what the profile declared for the editor, none by
    default.

    The base is what `read-configuration` prints for that folder unless the case gives
    its own keys, which are added to the features of the core."""
    base = (
        base_configuration()["configuration"]
        if configuration is None
        else {"features": core_features(), **configuration}
    )
    assert isinstance(base, Mapping)
    return override_config.build_override(
        {str(key): value for key, value in base.items()},
        profile=profile,
        profile_ref=REF,
        bundles=bundles,
        tool_ref=tool_ref,
        engine=engine,
        config_dir=config_dir,
        workspaces_root=WORKSPACES_ROOT,
        extensions=extensions,
        post_attach_command=post_attach_command,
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
        m
        for m in mounts
        if isinstance(m, dict) and m["source"] == repo.claude_volume(PROFILE)
    ]
    assert [mount["target"] for mount in claude] == [repo.CLAUDE_STATE_DIR]
    assert (
        environment[override_config.CLAUDE_CONFIG_DIR_VARIABLE] == repo.CLAUDE_STATE_DIR
    )
    assert repo.CLAUDE_STATE_DIR == "/home/vscode/.claude-state"


def test_the_labels_the_build_owns_are_the_labels_the_listing_reads() -> None:
    assert containers.PROJECT_LABEL == "devcontainer.project"
    assert containers.PROFILE_LABEL == "devcontainer.profile"
    assert containers.PROFILE_REF_LABEL == "devcontainer.profile.ref"


def test_a_base_without_a_build_section_is_carried_through_without_one() -> None:
    configuration = {"image": "an-image", "remoteUser": "vscode"}

    override = override_for(configuration, bundles=("terraform",))

    assert "build" not in override
    assert override["image"] == "an-image"


def test_a_base_with_no_build_section_is_refused_for_a_dockerfile_step_claim() -> None:
    configuration = {"image": "an-image", "remoteUser": "vscode"}

    with pytest.raises(
        override_config.OverrideConfigError, match="aws.*builds no Dockerfile"
    ):
        override_for(configuration, bundles=("aws",))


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
def test_a_field_of_the_wrong_shape_is_refused_by_name(
    key: str, value: object, shape: str
) -> None:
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
    for fragment in (
        "PROFILE_REF is empty",
        "'nonsense' is not KEY=VALUE",
        "moon",
        "PROFILE_FILE",
    ):
        assert fragment in message, message


def test_an_engine_that_names_no_kind_is_refused_by_the_patch_itself() -> None:
    with pytest.raises(override_config.OverrideConfigError, match="not a kind"):
        override_config.engine_patch(
            override_config.EngineEnvironment(kind="moon", values={})
        )


def test_what_the_container_is_told_is_the_seeded_kinds_empty_patch() -> None:
    """An azure engine's patch is empty, like an ec2 or a gcp one's.

    Every container reads the copy its build seeds, so no store address is
    stamped into any environment: the kind is told nothing, and a value given
    for a key no patch needs is not passed on.
    """
    environment = override_config.engine_patch(
        override_config.EngineEnvironment(kind="azure", values={})
    )

    assert environment == {}


# ---------------------------------------------------------------------------
# the features and the record of the selection
# ---------------------------------------------------------------------------

EC2 = override_config.EngineEnvironment(kind="ec2", values={})


def test_an_ec2_engine_installs_what_the_profile_lists_with_no_forced_bundle() -> None:
    """The aws bundle was forced on an EC2 profile so the container's postCreate
    could read its store; the container reads the seeded file now, so the profile's
    own `bundles` list is the whole decision."""
    override = override_for(engine=EC2, bundles=("terraform",))

    features = override["features"]
    assert isinstance(features, dict)
    assert set(features) == {*core_features(), *bundle_features("terraform")}


def test_the_override_installs_the_core_and_given_bundles_and_records_them() -> None:
    override = override_for(
        bundles=("aws", "terraform"), tool_ref="devcontainer--v2.0.0"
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
    environment = override_for()["containerEnv"]

    assert isinstance(environment, dict)
    assert environment[TOOL_REF_ENV] == ""
    assert environment[BUNDLES_ENV] == ",".join(DEFAULT_BUNDLES)


def test_a_config_folder_with_no_bundles_folder_is_refused_naming_it_and_its_checkout(
    tmp_path: Path,
) -> None:
    """A profile that pins nothing builds from a checkout, so the message asks for one
    that holds the bundle files and names no `tool_ref`, which the profile does not
    have."""
    floor = TOOL_REF_FLOOR[SCHEMA_VERSION]

    with pytest.raises(override_config.OverrideConfigError) as raised:
        override_for(config_dir=str(tmp_path))

    assert str(raised.value) == (
        f"ERROR: the config folder {tmp_path} has no bundles folder\n"
        "Every build reads the bundle files of its config, so a config without them "
        f"cannot be built: a checkout must hold .devcontainer/bundles, which {floor} "
        "and later releases do."
    )


def test_a_pinned_config_folder_with_no_bundles_folder_is_refused_naming_ref_and_floor(
    tmp_path: Path,
) -> None:
    """A profile that pins a `tool_ref` is told which ref it pinned and what a ref must
    be: the floor, a release after it, or a branch or commit that contains it."""
    floor = TOOL_REF_FLOOR[SCHEMA_VERSION]

    with pytest.raises(override_config.OverrideConfigError) as raised:
        override_for(config_dir=str(tmp_path), tool_ref="devcontainer--v1.0.1")

    assert str(raised.value) == (
        f"ERROR: the config folder {tmp_path} has no bundles folder\n"
        "Every build reads the bundle files of its config, so a config without them "
        "cannot be built: this profile's tool_ref is 'devcontainer--v1.0.1', and a "
        "tool_ref must be "
        f"{floor}, a later release, or a branch or commit that contains {floor}."
    )


def test_a_config_folder_the_disk_refuses_is_named_and_is_not_one_with_no_bundles(
    tmp_path: Path,
) -> None:
    """The refusal of the disk is not worded as a config that has no `bundles` folder,
    whose remedy is about the checkout or the `tool_ref`."""
    config = tmp_path / name_too_long(tmp_path)

    error = raised_error(
        lambda: override_for(config_dir=str(config), tool_ref="devcontainer--v1.0.1"),
        override_config.OverrideConfigError,
    )

    assert str(config / "bundles") in str(error)
    assert os.strerror(errno.ENAMETOOLONG) in str(error)
    assert "has no bundles folder" not in str(error)


def test_a_bundle_file_that_cannot_be_used_is_an_override_error_that_names_it(
    tmp_path: Path,
) -> None:
    (tmp_path / "bundles").mkdir()
    (tmp_path / "bundles" / "aws.json").write_text("not json", encoding="utf-8")

    with pytest.raises(
        override_config.OverrideConfigError,
        match=re.escape(str(tmp_path / "bundles" / "aws.json")),
    ):
        override_for(bundles=("aws",), config_dir=str(tmp_path))


def test_a_name_that_is_not_a_bundle_cannot_reach_the_record_of_the_bundles() -> None:
    """The names are written to the container's environment joined by commas, so a name
    with a comma in it, which a file can be called, would record two."""
    with pytest.raises(
        override_config.OverrideConfigError, match="is not the name of a bundle"
    ):
        override_for(bundles=("evil,aws",))


# ---------------------------------------------------------------------------
# what `devcontainer read-configuration` printed is read under the nesting limit
# ---------------------------------------------------------------------------

# What the refusal calls the text it was given. The command echoes `devcontainer.json`,
# which an operator owns, so the text is held to the limit a file is.
_PRINTED = "what `devcontainer read-configuration` printed"

# The levels the document holds above what a case nests: the document itself, and
# `customizations`, the key an operator can put any value under.
_ABOVE = 2


def _printed(shape: str, levels: int, leaf: str = "null") -> str:
    """What the command prints for a config that holds `levels` levels of `shape` under
    `customizations`, with `leaf` at the bottom."""
    value = deep_text(shape, levels, leaf)
    return '{"configuration": {"customizations": ' + value + "}}"


@over_deep_documents
def test_a_configuration_nested_too_deeply_is_refused_in_one_error(
    shape: str, depth: int
) -> None:
    marker = uuid.uuid4().hex
    printed = _printed(shape, depth, json.dumps(marker))

    message = refusal(
        lambda: override_config.configuration_of(printed),
        override_config.OverrideConfigError,
    )

    names_the_file_and_nothing_in_it(message, _PRINTED, marker)
    lines = message.splitlines()
    assert len(lines) == 2, lines
    assert "devcontainer.json" in lines[1], "the second line is what to change"


@pytest.mark.parametrize(
    ("levels", "refused"),
    [(MAX_NESTING_DEPTH - _ABOVE, False), (MAX_NESTING_DEPTH - _ABOVE + 1, True)],
    ids=["at the limit", "one level past it"],
)
def test_the_limit_on_a_configuration_is_the_limit_on_any_file(
    levels: int, refused: bool
) -> None:
    printed = _printed("objects", levels)

    if refused:
        message = refusal(
            lambda: override_config.configuration_of(printed),
            override_config.OverrideConfigError,
        )
        assert "nested too deeply" in message, message
    else:
        configuration = override_config.configuration_of(printed)
        assert list(configuration) == ["customizations"]


# ---------------------------------------------------------------------------
# the arguments, the dump, and every refusal around them
# ---------------------------------------------------------------------------


def _settings_arguments(
    profile_file: Path = Path("profiles/demo/profile.json"),
    **extra: str,
) -> list[str]:
    """The `KEY=VALUE` arguments of a good run, over the config folder this
    repository ships, with the values a case overrides."""
    given = {
        "PROFILE_FILE": str(profile_file),
        "PROFILE_REF": REF,
        "ENGINE_KIND": "local",
        "CONFIG_DIR": str(REPO_CONFIG_DIR),
        "CONTAINER_WORKSPACES_ROOT": WORKSPACES_ROOT,
        **extra,
    }
    return [f"{key}={value}" for key, value in given.items()]


def test_parse_settings_returns_the_settings_the_arguments_give() -> None:
    arguments = _settings_arguments(
        ENGINE_KIND="azure",
        PROFILE_FILE="profiles/other/profile.json",
    )

    settings = override_config.parse_settings(arguments)

    assert settings.profile_file == Path("profiles/other/profile.json")
    assert settings.profile_ref == REF
    assert settings.config_dir == str(REPO_CONFIG_DIR)
    assert settings.workspaces_root == WORKSPACES_ROOT
    assert settings.engine == override_config.EngineEnvironment(kind="azure", values={})


def test_parse_settings_refuses_a_setting_it_does_not_know() -> None:
    error = raised_error(
        lambda: override_config.parse_settings(["MOON=is-not-one"]),
        override_config.OverrideConfigError,
    )

    assert "MOON is not a setting" in str(error)


def test_parse_settings_refuses_a_setting_given_twice() -> None:
    arguments = _settings_arguments() + [f"PROFILE_REF={REF}"]

    error = raised_error(
        lambda: override_config.parse_settings(arguments),
        override_config.OverrideConfigError,
    )

    assert "PROFILE_REF is given more than once" in str(error)


def test_a_workspaces_root_the_override_cannot_mount_is_refused_part_by_part() -> None:
    """A comma, a quote, a control character and a relative path each break the mount
    option or the workspace folder the value is written into, and the refusal names
    every one it finds."""
    arguments = _settings_arguments(CONTAINER_WORKSPACES_ROOT='rel,ative"root\n')

    error = raised_error(
        lambda: override_config.parse_settings(arguments),
        override_config.OverrideConfigError,
    )

    message = str(error)
    assert "holds a comma" in message
    assert "holds a quote" in message
    assert "holds a control character" in message
    assert "is not an absolute path" in message


def test_configuration_of_refuses_text_that_is_not_the_dump() -> None:
    error = raised_error(
        lambda: override_config.configuration_of("not the dump at all"),
        override_config.OverrideConfigError,
    )

    assert "standard input is not what" in str(error)
    assert "`devcontainer read-configuration`" in str(error)


@pytest.mark.parametrize(
    "dump",
    ("{}", '{"configuration": "a string, not an object"}'),
    ids=["no configuration key", "configuration is not an object"],
)
def test_configuration_of_refuses_a_dump_with_no_configuration_object(
    dump: str,
) -> None:
    error = raised_error(
        lambda: override_config.configuration_of(dump),
        override_config.OverrideConfigError,
    )

    assert "standard input is not what" in str(error), dump


def test_an_engine_patch_refuses_a_kind_that_is_not_one() -> None:
    error = raised_error(
        lambda: override_config.engine_patch(
            override_config.EngineEnvironment(kind="kubernetes", values={})
        ),
        override_config.OverrideConfigError,
    )

    message = str(error)
    assert "ENGINE_KIND=kubernetes is not a kind" in message
    assert "the kinds are" in message
    assert "make list-instances" not in message, (
        "nothing is configured for a patch any more: the refusal names the "
        "kinds there are, and no store address a record would carry"
    )


@pytest.mark.parametrize(
    "kind",
    [
        override_config.KIND_LOCAL,
        override_config.KIND_EC2,
        override_config.KIND_SSH,
        override_config.KIND_AZURE,
        override_config.KIND_GCP,
    ],
)
def test_an_engine_patch_gives_every_kind_nothing(kind: str) -> None:
    """Every kind's container reads the seeded copy of `shell.env`, so no kind
    adds store addressing: the patch of each is empty."""
    patch = override_config.engine_patch(
        override_config.EngineEnvironment(kind=kind, values={})
    )

    assert patch == {}


def test_the_run_args_the_build_owns_are_dropped_in_both_spellings() -> None:
    """A name or an owned label the base carries is replaced, whether it is written
    `--name value` or `--name=value`; a label the build does not set is kept."""
    override = override_for(
        {
            "runArgs": [
                f"--name={CHECKOUT}-kept-name",
                f"--label={containers.PROFILE_LABEL}=stale",
                "--label",
                "kept=yes",
                "--label=kept-too=yes",
                "-l",
                "also-kept=yes",
            ]
        },
        bundles=(),
    )

    run_args = override["runArgs"]
    assert isinstance(run_args, list)
    words = [str(word) for word in run_args]
    assert CHECKOUT not in " ".join(words)
    assert "stale" not in " ".join(words)
    assert words[words.index("--name") + 1] == f"{PROJECT}-{PROFILE}"
    assert words[words.index("--label") + 1] == "kept=yes"
    assert "--label=kept-too=yes" in words
    assert words[words.index("-l") + 1] == "also-kept=yes"


def test_a_mount_s_target_is_read_from_the_shape_it_was_written_in() -> None:
    string_mount = "source=/host/one,target=/in/container,type=bind"
    object_mount = {"type": "volume", "source": "one", "target": "/in/volume"}

    assert override_config._mount_target(string_mount) == "/in/container"
    assert override_config._mount_target(object_mount) == "/in/volume"
    assert override_config._mount_target("source=/host/one") is None
    assert override_config._mount_target(5) is None


def test_a_base_mount_at_an_owned_target_is_dropped_and_the_rest_are_kept() -> None:
    owned = override_config._OWNED_MOUNT_TARGETS[0]
    base = [
        f"source=/host/old,target={owned},type=volume",
        {"type": "volume", "source": "kept", "target": "/in/kept"},
        "source=/host/bind,target=/in/bind,type=bind",
    ]

    override = override_for({"mounts": base}, bundles=())

    mounts = override["mounts"]
    assert isinstance(mounts, list)
    targets = [
        entry["target"]
        for entry in mounts
        if isinstance(entry, dict) and "target" in entry
    ]
    assert owned in targets, (
        f"the profile's own volume still mounts at {owned}: {targets!r}"
    )
    base_at_owned = [
        entry
        for entry in mounts
        if isinstance(entry, dict)
        and entry.get("target") == owned
        and entry.get("source") == "/host/old"
    ]
    assert base_at_owned == [], "the base's own mount at an owned target survived"
    assert "/in/kept" in targets, "an object mount the build does not own was dropped"
    string_mounts = [entry for entry in mounts if isinstance(entry, str)]
    assert string_mounts == ["source=/host/bind,target=/in/bind,type=bind"], (
        "a string mount the build does not own is carried through as it was: "
        f"{string_mounts!r}"
    )


def test_a_mount_whose_target_cannot_be_read_is_refused() -> None:
    error = raised_error(
        lambda: override_for(
            {"mounts": [{"type": "volume", "source": "one", "target": 5}]},
            bundles=(),
        ),
        override_config.OverrideConfigError,
    )

    message = str(error)
    assert "names a target that is not a string" in message
    assert "5" in message


def test_two_base_mounts_of_one_target_are_refused_naming_it() -> None:
    base = [
        "source=/host/one,target=/in/twice,type=bind",
        "source=/host/two,target=/in/twice,type=bind",
    ]

    error = raised_error(
        lambda: override_for({"mounts": base}, bundles=()),
        override_config.OverrideConfigError,
    )

    assert "two mounts name the target /in/twice" in str(error)


def test_a_base_mount_that_names_no_target_is_carried_through() -> None:
    override = override_for({"mounts": ["source=/host/no-target"]}, bundles=())

    mounts = override["mounts"]
    assert isinstance(mounts, list)
    assert "source=/host/no-target" in mounts


def test_the_editor_labels_carry_the_extensions_and_the_command() -> None:
    override = override_for(
        extensions=("an.extension",),
        post_attach_command="echo hello",
        bundles=(),
    )

    run_args = override["runArgs"]
    assert isinstance(run_args, list)
    words = [str(word) for word in run_args]
    assert f"{containers.PROFILE_EXTENSIONS_LABEL}=an.extension" in words
    assert f"{containers.PROFILE_COMMAND_LABEL}=echo hello" in words
    assert override[override_config.POST_ATTACH_COMMAND] == "echo hello"


def test_a_declared_command_runs_after_the_base_s_own() -> None:
    override = override_for(
        {"postAttachCommand": "base-first"},
        post_attach_command="echo hello",
        bundles=(),
    )

    assert override[override_config.POST_ATTACH_COMMAND] == "base-first && echo hello"


def test_a_base_post_attach_command_that_is_not_a_command_line_is_refused() -> None:
    error = raised_error(
        lambda: override_for(
            {"postAttachCommand": ["one", "two"]},
            post_attach_command="echo hello",
            bundles=(),
        ),
        override_config.OverrideConfigError,
    )

    assert "`postAttachCommand` in the configuration is not one command line" in str(
        error
    )


def test_a_base_extension_entry_that_is_not_text_is_refused() -> None:
    error = raised_error(
        lambda: override_for(
            {"customizations": {"vscode": {"extensions": ["ok", 5]}}},
            bundles=(),
        ),
        override_config.OverrideConfigError,
    )

    assert "holds an entry that is not a string" in str(error)


def test_a_base_with_its_own_settings_and_no_extensions_keeps_its_settings() -> None:
    override = override_for(
        {"customizations": {"vscode": {"settings": {"kept": "yes"}}}},
        bundles=(),
        extensions=(),
    )

    customizations = override["customizations"]
    assert isinstance(customizations, dict)
    vscode = customizations["vscode"]
    assert isinstance(vscode, dict)
    assert vscode["settings"] == {"kept": "yes"}
    assert "extensions" not in vscode, (
        f"an empty extension list must not be written over the base's own: {vscode!r}"
    )


def test_a_base_and_bundles_and_extensions_with_no_customizations_add_none() -> None:
    override = override_for(configuration={}, bundles=(), extensions=())

    assert "customizations" not in override


def test_a_dockerfile_step_a_bundle_claims_needs_a_dockerfile_that_can_be_read() -> (
    None
):
    error = raised_error(
        lambda: override_for(
            {"build": {"dockerfile": "no-such-folder/Dockerfile", "context": ".."}},
            bundles=(),
        ),
        override_config.OverrideConfigError,
    )

    assert "ERROR:" in str(error)


def test_render_prints_the_override_as_json_ended_by_a_newline() -> None:
    assert override_config.render({"a": 1}) == '{\n  "a": 1\n}\n'


def test_override_from_builds_the_same_override_build_override_does(
    tmp_path: Path,
) -> None:
    """The command entry is the pure builder behind it: one reads the profile and the
    dump, the other takes them made, and they give one override."""
    from gd_kit.profile import load_profile
    from profile_support import fixture_document, write_profile

    profile_file = write_profile(tmp_path / "profiles", fixture_document(), PROFILE)
    stdin = json.dumps(base_configuration())
    arguments = _settings_arguments(profile_file=profile_file)
    profile = load_profile(profile_file)
    assert profile.name == PROFILE

    printed = override_config.override_from(arguments, stdin)

    assert printed.endswith("\n")
    made = override_config.build_override(
        override_config.configuration_of(stdin),
        profile=profile.name,
        profile_ref=REF,
        bundles=profile.bundles,
        tool_ref=profile.tool_ref,
        engine=override_config.EngineEnvironment(kind="local", values={}),
        config_dir=str(REPO_CONFIG_DIR),
        workspaces_root=WORKSPACES_ROOT,
        extensions=profile.extensions,
        post_attach_command=profile.post_attach_command,
    )
    assert json.loads(printed) == made
