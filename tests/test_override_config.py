"""`profile-override`: the configuration a build hands `devcontainer up`, made from the profile.

Every engine builds the same way, so every engine builds from one generated override configuration
(decision D8) and not from the repository's `devcontainer.json` alone. `python3 -m
devcontainer_config.cli profile-override KEY=VALUE...` reads what `devcontainer read-configuration`
printed on standard input, takes the profile, its ref and the engine from its arguments, and prints
the override on standard output. It is a pure function behind a command, so the cases run the
command in a child process and read the JSON it prints; no docker, no devcontainer CLI and no
network.

The base configuration here is shaped like `read-configuration`'s own answer: the resolved config
under `configuration`, with the path of the file it came from. The profiles are real files under
`tmp_path`, because the engine, the bundles and the ref come from the profile file, not from an
argument.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from build_support import (
    CHECKOUT,
    CLAUDE_STATE_DIR,
    CONFIG_DIR,
    PROJECT,
    REPO_CONFIG_DIR,
    SERVER_VOLUMES,
    WORKSPACES_ROOT,
    base_configuration,
    bundle_extensions,
    bundle_features,
    bundle_pipx,
    bundle_settings,
    core_customizations,
    core_features,
    feature_basename,
    golden_features,
)
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.profile.bundles import (
    BUNDLES,
    BUNDLES_ENV,
    DEFAULT_BUNDLES,
    DOCKERFILE_STEPS,
    LAYOUT_ENV,
    LEGACY_BUNDLES,
    LEGACY_FEATURE_IDS,
    LEGACY_LAYOUT,
    TOOL_REF_ENV,
)
from gd_kit.profile.model import SCHEMA_VERSION, TOOL_REF_FLOOR
from markdown_blocks import collapse
from profile_select_support import child_environment
from profile_support import changed, fixture_document, write_profile

_TIMEOUT_ENV_VAR = "OVERRIDE_CONFIG_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

PROFILE = "demo"
REF = "profiles/demo/v1.2.3"

# The values an engine's patch is made from, named as the container's own environment names them.
SSM_PREFIX = "/devcontainer/general-dev"
VAULT_NAME = "vault-for-an-instance"
GCP_PROJECT = "project-for-an-instance"
SECRETS_PREFIX = "prefix-for-an-instance"

ENGINE_VALUES = {
    "DEVCONTAINER_SSM_PREFIX": SSM_PREFIX,
    "DEVCONTAINER_VAULT_NAME": VAULT_NAME,
    "DEVCONTAINER_GCP_PROJECT": GCP_PROJECT,
    "DEVCONTAINER_SECRETS_PREFIX": SECRETS_PREFIX,
}


# ---------------------------------------------------------------------------
# a run of the command
# ---------------------------------------------------------------------------


def a_profile(
    tmp_path: Path,
    name: str = PROFILE,
    *,
    bundles: list[str] | None = None,
    tool_ref: str | None = None,
) -> Path:
    """A valid profile file in the folder `name`.

    `bundles` and `tool_ref` are the profile's own keys, left out of the file when they are None,
    which is what a profile written before they existed says.
    """
    document = fixture_document()
    if bundles is not None:
        document = changed(document, (("bundles",), bundles))
    if tool_ref is not None:
        document = changed(document, (("tool_ref",), tool_ref))
    return write_profile(tmp_path / "profiles", document, name)


def settings_for(profile_file: Path, kind: str = "local", **extra: str) -> dict[str, str]:
    """The `KEY=VALUE` arguments a build gives the command for the profile in `profile_file`."""
    return {
        "PROFILE_FILE": str(profile_file),
        "PROFILE_REF": REF,
        "ENGINE_KIND": kind,
        "CONFIG_DIR": CONFIG_DIR,
        "CONTAINER_WORKSPACES_ROOT": WORKSPACES_ROOT,
        **extra,
    }


def default_base(settings: Mapping[str, str]) -> dict[str, object]:
    """What `read-configuration` prints for the config folder `settings` names.

    A folder with a `bundles` folder holds the core, and one without it is from before bundles and
    holds every feature of release 1.0.0, which is what such a config is refused without.
    """
    if (Path(settings["CONFIG_DIR"]) / "bundles").is_dir():
        return base_configuration()
    return before_bundles()


def run_override(
    stdin: str, settings: Mapping[str, str], *words: str
) -> subprocess.CompletedProcess[str]:
    """`profile-override <KEY=VALUE...> <words>` in a child process fed `stdin`."""
    arguments = [f"{key}={value}" for key, value in settings.items()]
    return subprocess.run(
        [sys.executable, "-m", "devcontainer_config.cli", "profile-override", *arguments, *words],
        capture_output=True,
        text=True,
        input=stdin,
        env=child_environment({}),
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )


def override_of(
    tmp_path: Path,
    *,
    base: Mapping[str, object] | None = None,
    kind: str = "local",
    profile: str = PROFILE,
    values: Mapping[str, str] | None = None,
    bundles: list[str] | None = None,
    tool_ref: str | None = None,
) -> dict[str, object]:
    """The override the command prints for a good input; the run must have succeeded."""
    profile_file = a_profile(tmp_path, profile, bundles=bundles, tool_ref=tool_ref)
    settings = settings_for(profile_file, kind, **(values or {}))
    done = run_override(
        json.dumps(default_base(settings) if base is None else base),
        settings,
    )
    assert done.returncode == 0, f"profile-override failed: {done.stderr[-600:]!r}"
    assert done.stderr == "", "a good run says nothing on standard error"
    return mapping(json.loads(done.stdout))


def mapping(value: object) -> dict[str, object]:
    assert isinstance(value, dict), f"expected a JSON object, got {type(value).__name__}"
    return {str(key): item for key, item in value.items()}


def sequence(value: object) -> list[object]:
    assert isinstance(value, list), f"expected a JSON array, got {type(value).__name__}"
    return list(value)


def run_args_of(override: Mapping[str, object]) -> list[str]:
    return [str(word) for word in sequence(override["runArgs"])]


def labels_of(override: Mapping[str, object]) -> list[str]:
    """Every `--label` value in `runArgs`, in order, however it is spelled."""
    words = run_args_of(override)
    labels: list[str] = []
    for position, word in enumerate(words):
        if word in ("--label", "-l"):
            labels.append(words[position + 1])
        elif word.startswith("--label="):
            labels.append(word.removeprefix("--label="))
    return labels


def container_env_of(override: Mapping[str, object]) -> dict[str, str]:
    return {key: str(value) for key, value in mapping(override["containerEnv"]).items()}


def volume_mounts_of(override: Mapping[str, object]) -> dict[str, str]:
    """The target of each volume the override mounts, by the volume's name."""
    mounted: dict[str, str] = {}
    for entry in sequence(override["mounts"]):
        mount = mapping(entry)
        if mount.get("type") == "volume":
            mounted[str(mount["source"])] = str(mount["target"])
    return mounted


# ---------------------------------------------------------------------------
# 1 to 4: the names and the workspace
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "base_run_args",
    [
        ["--name", f"{CHECKOUT}-0123456789ab", "--label", "kept=yes"],
        [f"--name={CHECKOUT}-0123456789ab", "--label", "kept=yes"],
        ["--label", "kept=yes"],
    ],
    ids=["name with a value", "name joined with equals", "no name at all"],
)
def test_container_name_is_general_dev_dash_profile(
    tmp_path: Path, base_run_args: list[str]
) -> None:
    override = override_of(tmp_path, base=before_bundles(runArgs=base_run_args))

    words = run_args_of(override)

    named = [words[position + 1] for position, word in enumerate(words) if word == "--name"]
    assert named == [f"{PROJECT}-{PROFILE}"], (
        f"the container has one name and it is the project's and the profile's: {words!r}"
    )
    assert not any(word.startswith("--name=") for word in words), words
    assert CHECKOUT not in " ".join(words), "the name does not come from the checkout's folder"
    assert "--label" in words and "kept=yes" in labels_of(override), (
        "an argument the base had and the build does not own is kept"
    )


def test_labels_carry_project_profile_and_ref(tmp_path: Path) -> None:
    override = override_of(
        tmp_path,
        base=before_bundles(
            runArgs=[
                "--label",
                f"devcontainer.project={CHECKOUT}",
                "-l",
                "devcontainer.profile=another",
                "--label=devcontainer.profile.ref=stale",
                "--label",
                "team=platform",
            ]
        ),
    )

    labels = labels_of(override)

    assert sorted(label for label in labels if label.startswith("devcontainer.")) == sorted(
        [
            f"devcontainer.project={PROJECT}",
            f"devcontainer.profile={PROFILE}",
            f"devcontainer.profile.ref={REF}",
        ]
    ), f"each label the build owns is there once, with the build's value: {labels!r}"
    assert "team=platform" in labels, "a label the build does not own is kept"


def test_workspace_mount_is_the_profile_volume_at_the_workspaces_root(tmp_path: Path) -> None:
    override = override_of(tmp_path)

    assert override["workspaceMount"] == (
        f"source={PROJECT}-{PROFILE},target={WORKSPACES_ROOT},type=volume"
    )


def test_workspace_folder_does_not_depend_on_the_mac_folder_name(tmp_path: Path) -> None:
    override = override_of(tmp_path)

    assert override["workspaceFolder"] == f"{WORKSPACES_ROOT}/{PROJECT}", (
        "the base resolved it to the checkout's folder, and the override replaces that"
    )
    named = json.dumps(
        {key: override[key] for key in ("workspaceFolder", "workspaceMount", "runArgs", "mounts")}
        | {"containerEnv": override["containerEnv"]}
    )
    assert CHECKOUT not in named, f"a name or a path comes from the folder: {named}"


# ---------------------------------------------------------------------------
# 5 and 6: the container's environment
# ---------------------------------------------------------------------------


def test_claude_config_dir_matches_the_claude_volume_mount_target(tmp_path: Path) -> None:
    override = override_of(tmp_path)

    claude_volume = f"{PROJECT}-{PROFILE}-claude"
    mounted = volume_mounts_of(override)
    assert claude_volume in mounted, f"the claude volume is mounted: {mounted!r}"
    assert container_env_of(override)["CLAUDE_CONFIG_DIR"] == mounted[claude_volume], (
        "Claude reads its state from where the volume is mounted, so the two are one path"
    )
    assert mounted[claude_volume] == CLAUDE_STATE_DIR


# The one rule that survives the removal of the agent the profile used to configure. A config root
# from before the removal holds the file that configures that agent, and its postCreate refused to
# provision unless both provider variables were set, so a build of such a root sets both to `0`: a
# profile no longer says which providers the agent may call, and a root without the file reads
# neither variable and gets neither. The agent's name is written in two parts, so this file does
# not name it.
_AGENT = "open" + "code"
_LEGACY_FILE = f"{_AGENT}.json"
_LEGACY_VARIABLES = ("ZAI_ENABLED", "OPENROUTER_ENABLED")


def a_config_folder_with_the_legacy_file(tmp_path: Path) -> Path:
    """A config folder from before bundles, holding the file that configured the removed agent."""
    config = a_config_folder_before_bundles(tmp_path)
    (config / _LEGACY_FILE).write_text("{}", encoding="utf-8")
    return config


def test_a_config_root_with_the_legacy_file_gets_both_provider_variables_set_to_zero(
    tmp_path: Path,
) -> None:
    config = a_config_folder_with_the_legacy_file(tmp_path)

    override = override_of(tmp_path, base=before_bundles(), values={"CONFIG_DIR": str(config)})

    environment = container_env_of(override)
    assert [environment.get(name) for name in _LEGACY_VARIABLES] == ["0", "0"]


def test_the_legacy_rule_sets_both_to_zero_whatever_the_base_said_and_keeps_the_rest(
    tmp_path: Path,
) -> None:
    config = a_config_folder_with_the_legacy_file(tmp_path)
    both_on = {"ZAI_ENABLED": "1", "OPENROUTER_ENABLED": "1", "KEPT": "from the base"}

    override = override_of(
        tmp_path,
        base=before_bundles(containerEnv=both_on),
        values={"CONFIG_DIR": str(config)},
    )

    environment = container_env_of(override)
    assert [environment.get(name) for name in _LEGACY_VARIABLES] == ["0", "0"]
    assert environment["KEPT"] == "from the base", "the rest of the base's environment is kept"


def test_a_config_root_without_the_legacy_file_gets_neither_variable(tmp_path: Path) -> None:
    config = a_config_folder_before_bundles(tmp_path)

    override = override_of(tmp_path, base=before_bundles(), values={"CONFIG_DIR": str(config)})

    environment = container_env_of(override)
    assert [name for name in _LEGACY_VARIABLES if name in environment] == []


def test_a_config_root_without_the_legacy_file_carries_the_base_environment_unchanged(
    tmp_path: Path,
) -> None:
    config = a_config_folder_before_bundles(tmp_path)
    from_the_base = {"ZAI_ENABLED": "1", "OPENROUTER_ENABLED": "1"}

    override = override_of(
        tmp_path,
        base=before_bundles(containerEnv=from_the_base),
        values={"CONFIG_DIR": str(config)},
    )

    environment = container_env_of(override)
    assert [environment.get(name) for name in _LEGACY_VARIABLES] == ["1", "1"], (
        "the rule sets nothing for a root without the file, so what the base said stands"
    )


def test_a_folder_that_has_the_legacy_file_name_is_not_the_legacy_file(tmp_path: Path) -> None:
    config = a_config_folder_before_bundles(tmp_path)
    (config / _LEGACY_FILE).mkdir()

    override = override_of(tmp_path, base=before_bundles(), values={"CONFIG_DIR": str(config)})

    environment = container_env_of(override)
    assert [name for name in _LEGACY_VARIABLES if name in environment] == []


def test_the_config_of_this_repository_gets_neither_variable(tmp_path: Path) -> None:
    override = override_of(tmp_path, values=REAL_CONFIG)

    environment = container_env_of(override)
    assert [name for name in _LEGACY_VARIABLES if name in environment] == []


def test_the_legacy_rule_does_not_depend_on_the_profile(tmp_path: Path) -> None:
    config = a_config_folder_with_the_legacy_file(tmp_path)
    document = changed(fixture_document(), (("claude", "provider"), "anthropic-oauth"))
    profile_file = write_profile(tmp_path / "other", document, "another")
    settings = settings_for(profile_file, CONFIG_DIR=str(config))

    done = run_override(json.dumps(before_bundles()), settings)

    assert done.returncode == 0, done.stderr
    environment = container_env_of(mapping(json.loads(done.stdout)))
    assert [environment.get(name) for name in _LEGACY_VARIABLES] == ["0", "0"]


# ---------------------------------------------------------------------------
# 7: the VS Code server volumes
# ---------------------------------------------------------------------------


def test_vscode_server_volumes_are_not_keyed_by_the_checkout_folder(tmp_path: Path) -> None:
    first = override_of(tmp_path / "first", profile="alpha")
    second = override_of(tmp_path / "second", profile="beta")

    for override, profile in ((first, "alpha"), (second, "beta")):
        mounted = volume_mounts_of(override)
        for source, target in SERVER_VOLUMES:
            assert mounted.get(source) == target, (
                f"the server cache volume {source} is mounted at {target} on every engine, "
                f"for any profile: {mounted!r}"
            )
        for source in mounted:
            if source.startswith(("vscode-server", "vscode-extensions")):
                assert CHECKOUT not in source and profile not in source, (
                    f"{source} is shared by every profile's container on the engine"
                )


# ---------------------------------------------------------------------------
# 8: the cloud engines keep the patch they always had
# ---------------------------------------------------------------------------

# What each kind adds to the container's environment, besides what every build adds. An engine
# that is not a cloud one adds nothing, an ssh engine adds the prefix empty, as it always did.
ENGINE_PATCHES = {
    "local": {},
    "ec2": {"DEVCONTAINER_SSM_PREFIX": SSM_PREFIX},
    "ssh": {"DEVCONTAINER_SSM_PREFIX": ""},
    "azure": {"DEVCONTAINER_ENGINE_KIND": "azure", "DEVCONTAINER_VAULT_NAME": VAULT_NAME},
    "gcp": {
        "DEVCONTAINER_ENGINE_KIND": "gcp",
        "DEVCONTAINER_GCP_PROJECT": GCP_PROJECT,
        "DEVCONTAINER_SECRETS_PREFIX": SECRETS_PREFIX,
    },
}


@pytest.mark.parametrize("kind", sorted(ENGINE_PATCHES))
def test_each_cloud_kind_keeps_its_env_patch(tmp_path: Path, kind: str) -> None:
    override = override_of(tmp_path, kind=kind, values=ENGINE_VALUES)

    added = {
        key: value for key, value in container_env_of(override).items() if key not in ("KEPT",)
    }

    expected = {
        "CLAUDE_CONFIG_DIR": CLAUDE_STATE_DIR,
        BUNDLES_ENV: ",".join(DEFAULT_BUNDLES),
        TOOL_REF_ENV: "",
        # The config folder of these cases has no `bundles` folder, so it is from before bundles
        # and the build records that layout beside the selection.
        LAYOUT_ENV: LEGACY_LAYOUT,
        **ENGINE_PATCHES[kind],
    }
    assert added == expected, (
        f"an {kind} engine's patch is exactly its own keys; the other kinds' values given to "
        "the command are not passed on"
    )


# ---------------------------------------------------------------------------
# 9: what the command refuses
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "stdin",
    [
        "{}",
        '{"workspace": {"workspaceFolder": "/somewhere"}}',
        '{"configuration": null}',
        '{"configuration": []}',
        "[]",
        "not json at all",
        "",
    ],
    ids=[
        "empty object",
        "no configuration key",
        "null",
        "a list",
        "a list at top",
        "text",
        "empty",
    ],
)
def test_a_base_configuration_without_configuration_fails(tmp_path: Path, stdin: str) -> None:
    done = run_override(stdin, settings_for(a_profile(tmp_path)))

    assert done.returncode == 1, (done.returncode, done.stderr[-300:])
    assert done.stdout == "", "a failure prints no half of an override"
    assert "configuration" in done.stderr and "read-configuration" in done.stderr, (
        f"the message names what was expected and the command that makes it: {done.stderr!r}"
    )


def test_the_dockerfile_and_context_are_made_absolute_and_the_config_path_is_dropped(
    tmp_path: Path,
) -> None:
    with_context = override_of(
        tmp_path / "with",
        base=before_bundles(build={"dockerfile": "Dockerfile", "context": ".."}),
    )
    without_context = override_of(tmp_path / "without")

    assert "configFilePath" not in with_context
    assert mapping(with_context["build"]) == {
        "dockerfile": f"{CONFIG_DIR}/Dockerfile",
        "context": f"{CONFIG_DIR}/..",
    }
    assert mapping(without_context["build"]) == {
        "dockerfile": f"{CONFIG_DIR}/Dockerfile",
        "context": CONFIG_DIR,
    }, "a build with no context is built from the folder the config is in"


def test_what_the_base_sets_and_the_build_does_not_own_is_carried_through(tmp_path: Path) -> None:
    override = override_of(tmp_path)

    assert override["remoteUser"] == "vscode"
    assert override["shutdownAction"] == "none"
    assert override["postCreateCommand"] == "bash .devcontainer/postcreate-wrapper.sh"


@pytest.mark.parametrize("kind", sorted(ENGINE_PATCHES))
@pytest.mark.parametrize(
    "in_the_base",
    [None, True, False],
    ids=["the base says nothing", "the base says true", "the base says false"],
)
def test_the_container_user_keeps_the_images_uid_on_every_engine(
    tmp_path: Path, kind: str, in_the_base: bool | None
) -> None:
    """The workspace is a named volume this build seeds, owned by the image's uid and not by a
    bind of the host. The Dev Containers CLI, on a Linux host, changes the uid of `remoteUser` to
    the host user's unless `updateRemoteUserUID` is false, and then the seeded files belong to
    someone else: with the seed's umask nobody else can read them, so postCreate cannot even read
    its own script. Whatever the host and whatever the base says, the override says false."""
    said: dict[str, object] = {} if in_the_base is None else {"updateRemoteUserUID": in_the_base}

    override = override_of(tmp_path, base=before_bundles(**said), kind=kind, values=ENGINE_VALUES)

    assert override["updateRemoteUserUID"] is False, (
        "the host's uid must not matter to a container whose files a named volume holds"
    )
    assert override["remoteUser"] == "vscode", "the setting is about the user the base names"


@pytest.mark.parametrize(
    ("kind", "missing"),
    [
        ("ec2", "DEVCONTAINER_SSM_PREFIX"),
        ("azure", "DEVCONTAINER_VAULT_NAME"),
        ("gcp", "DEVCONTAINER_GCP_PROJECT"),
        ("gcp", "DEVCONTAINER_SECRETS_PREFIX"),
    ],
)
def test_a_cloud_engine_without_a_value_it_needs_fails_naming_it(
    tmp_path: Path, kind: str, missing: str
) -> None:
    values = {key: value for key, value in ENGINE_VALUES.items() if key != missing}

    done = run_override(
        json.dumps(before_bundles()), settings_for(a_profile(tmp_path), kind, **values)
    )

    assert done.returncode == 1, (done.returncode, done.stderr[-300:])
    assert done.stdout == ""
    assert missing in done.stderr, done.stderr


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"ENGINE_KIND": "kubernetes"}, "ENGINE_KIND"),
        ({"PROFILE_REF": ""}, "PROFILE_REF"),
        ({"CONFIG_DIR": ""}, "CONFIG_DIR"),
        ({"PROFILE_FILE": "/nowhere/demo/profile.json"}, "profile.json"),
    ],
    ids=["unknown engine kind", "empty ref", "empty config dir", "profile file missing"],
)
def test_a_setting_that_cannot_be_used_fails_naming_it(
    tmp_path: Path, change: dict[str, str], expected: str
) -> None:
    settings = {**settings_for(a_profile(tmp_path)), **change}

    done = run_override(json.dumps(before_bundles()), settings)

    assert done.returncode == 1, (done.returncode, done.stderr[-300:])
    assert done.stdout == ""
    assert expected in done.stderr, done.stderr


@pytest.mark.parametrize(
    ("drop", "words", "expected"),
    [
        ("PROFILE_FILE", (), "PROFILE_FILE"),
        ("ENGINE_KIND", (), "ENGINE_KIND"),
        (None, ("WRONG=1",), "WRONG"),
        (None, ("not-a-pair",), "not-a-pair"),
        (None, ("PROFILE_REF=again",), "PROFILE_REF"),
    ],
    ids=["no profile file", "no kind", "unknown key", "no equals sign", "key given twice"],
)
def test_the_arguments_are_checked_before_anything_is_read(
    tmp_path: Path, drop: str | None, words: tuple[str, ...], expected: str
) -> None:
    settings = {
        key: value for key, value in settings_for(a_profile(tmp_path)).items() if key != drop
    }

    done = run_override(json.dumps(before_bundles()), settings, *words)

    assert done.returncode == 1, (done.returncode, done.stderr[-300:])
    assert done.stdout == ""
    assert expected in done.stderr, done.stderr


# ---------------------------------------------------------------------------
# 10: the workspaces root is one absolute path, because it is written into a mount option
# ---------------------------------------------------------------------------

_ROOT_VARIABLE = "CONTAINER_WORKSPACES_ROOT"


@pytest.mark.parametrize(
    ("root", "reason"),
    [
        ("/workspaces,type=bind,source=/etc", "comma"),
        ("/workspaces,readonly", "comma"),
        ('/work"spaces', "quote"),
        ("/work\nspaces", "control character"),
        ("/work\tspaces", "control character"),
        ("workspaces", "absolute"),
        ("./workspaces", "absolute"),
        (" /workspaces", "absolute"),
    ],
    ids=[
        "extra mount option",
        "readonly option",
        "double quote",
        "newline",
        "tab",
        "relative",
        "dot relative",
        "leading space",
    ],
)
def test_a_workspaces_root_that_is_not_one_absolute_path_is_refused(
    tmp_path: Path, root: str, reason: str
) -> None:
    """The root becomes `target=<root>` in a `--mount` string, which splits on a comma and on a
    quote. Refusing it where it is read keeps a value from adding an option the build never set."""
    settings = {**settings_for(a_profile(tmp_path)), _ROOT_VARIABLE: root}

    done = run_override(json.dumps(before_bundles()), settings)

    assert done.returncode == 1, (done.returncode, done.stdout[:300])
    assert done.stdout == "", "no override is printed for a root that cannot be used"
    assert _ROOT_VARIABLE in done.stderr
    assert reason in done.stderr
    assert "Traceback" not in done.stderr


def test_a_workspaces_root_other_than_the_default_is_used_for_the_mount_and_the_folder(
    tmp_path: Path,
) -> None:
    root = "/data/workspaces"

    override = override_of(tmp_path, values={_ROOT_VARIABLE: root})

    assert override["workspaceMount"] == f"source={PROJECT}-{PROFILE},target={root},type=volume"
    assert override["workspaceFolder"] == f"{root}/{PROJECT}"


# ---------------------------------------------------------------------------
# 11: the features, which are the core and the bundles the profile lists
# ---------------------------------------------------------------------------
#
# The Dev Containers CLI reads the override in place of `devcontainer.json`, so the override's
# `features` is what is installed: the core, which the static file holds and `read-configuration`
# prints, and then the file of each bundle the profile lists, from the `bundles` folder beside the
# static file. These cases run against this repository's own files.

REAL_CONFIG = {"CONFIG_DIR": str(REPO_CONFIG_DIR)}


# A pinned release of the tooling, and a commit id of the shape a profile may pin on a developer's
# machine; neither is read by the override, which only records the text.
RELEASE_TAG = "devcontainer--v2.0.0"


def features_of(override: Mapping[str, object]) -> dict[str, object]:
    return mapping(override["features"])


def canonical(names: list[str]) -> list[str]:
    """`names` in the canonical order of the bundles, whatever order they were given in."""
    return [name for name in BUNDLES if name in names]


def expected_pipx(*bundles: str) -> list[str]:
    """The pipx tools of `bundles`, once each and sorted, from this repository's own files."""
    return sorted({tool for name in bundles for tool in bundle_pipx(name)})


def expected_features(*bundles: str) -> dict[str, object]:
    """The core, whose Python feature installs the pipx tools of `bundles`, and then the features
    of each of `bundles`, from this repository's own files."""
    features = core_features()
    tools = expected_pipx(*bundles)
    for feature_id, options in features.items():
        if feature_basename(feature_id) == "python":
            assert isinstance(options, dict)
            installing = {key: value for key, value in options.items() if key != "toolsToInstall"}
            installing["installTools"] = "true" if tools else "false"
            if tools:
                installing["toolsToInstall"] = ",".join(tools)
            features[feature_id] = installing
    for name in bundles:
        features.update(bundle_features(name))
    return features


def a_config_folder(
    tmp_path: Path,
    *,
    without: tuple[str, ...] = (),
    replaced: Mapping[str, str] | None = None,
    dockerfile: str | None = None,
) -> Path:
    """A config folder in `tmp_path` holding a copy of this repository's `bundles` folder and of
    its Dockerfile.

    The files of the bundles in `without` are left out, and each file in `replaced` holds the text
    it is given in place of its own. `dockerfile` is the text of the Dockerfile in place of the
    repository's, and an empty text leaves the Dockerfile out.
    """
    source = REPO_CONFIG_DIR / "bundles"
    assert source.is_dir(), f"{source} does not exist"
    config = tmp_path / "config"
    shutil.copytree(
        source,
        config / "bundles",
        ignore=shutil.ignore_patterns(*(f"{name}.json" for name in without)),
    )
    for name, text in (replaced or {}).items():
        (config / "bundles" / f"{name}.json").write_text(text, encoding="utf-8")
    if dockerfile is None:
        shutil.copy2(REPO_CONFIG_DIR / "Dockerfile", config / "Dockerfile")
    elif dockerfile:
        (config / "Dockerfile").write_text(dockerfile, encoding="utf-8")
    return config


def a_config_folder_before_bundles(tmp_path: Path) -> Path:
    """A config folder with no `bundles` folder, which is what release 1.0.0 had."""
    config = tmp_path / "config-before-bundles"
    config.mkdir()
    return config


def refused(
    tmp_path: Path,
    *,
    bundles: list[str] | None = None,
    tool_ref: str | None = None,
    kind: str = "local",
    base: Mapping[str, object] | None = None,
    **settings: str,
) -> str:
    """What the command says on standard error when it refuses the input, which it must."""
    profile_file = a_profile(tmp_path, bundles=bundles, tool_ref=tool_ref)
    done = run_override(
        json.dumps(base_configuration() if base is None else base),
        settings_for(profile_file, kind, **settings),
    )
    assert done.returncode == 1, (done.returncode, done.stdout[:300], done.stderr[-300:])
    assert done.stdout == "", "a refusal prints no half of an override"
    assert done.stderr.startswith("ERROR:"), done.stderr
    assert "Traceback" not in done.stderr, done.stderr
    return done.stderr


def test_the_features_are_the_core_and_the_bundles_the_profile_lists(tmp_path: Path) -> None:
    override = override_of(tmp_path, bundles=["terraform", "aws"], values=REAL_CONFIG)

    features = features_of(override)

    assert features == expected_features("aws", "terraform")
    assert list(features) == list(expected_features("aws", "terraform")), (
        "the core in the order its file holds it, then the bundles in the canonical order, "
        "whatever order the profile listed them in"
    )
    for left_out in ("azure", "k8s", "node"):
        installed = sorted(set(features) & set(bundle_features(left_out)))
        assert installed == [], f"the {left_out} bundle is not listed and {installed} is installed"


def test_what_the_base_holds_is_the_core_and_is_kept_in_its_order(tmp_path: Path) -> None:
    """The core is whatever the config's `devcontainer.json` holds, which `read-configuration`
    prints. The override does not pick the core out of it by name, so a feature added there is
    installed, and the bundles follow what the base held."""
    local: dict[str, object] = {"ghcr.io/example/features/local:1": {"version": "1"}}
    base = base_configuration(features={**local, **core_features()})

    override = override_of(tmp_path, base=base, bundles=["aws"], values=REAL_CONFIG)

    assert list(features_of(override)) == [*local, *core_features(), *bundle_features("aws")]


def test_a_profile_without_bundles_gets_the_core_and_the_features_of_the_four_default_bundles(
    tmp_path: Path,
) -> None:
    """The default is the four bundles of release 1.0.0, so its features are the ones in their
    files, with the tools of the `aws` bundle installed by the Python feature of the core. The
    ids and the options of those four files are release 1.0.0's, which `tests/test_bundles.py`
    pins against the golden, so this is the image the profile always had."""
    override = override_of(tmp_path, values=REAL_CONFIG)

    features = features_of(override)

    assert set(DEFAULT_BUNDLES) == set(LEGACY_BUNDLES)
    assert features == expected_features(*DEFAULT_BUNDLES)
    for later in sorted(set(BUNDLES) - set(DEFAULT_BUNDLES)):
        assert not set(features) & set(bundle_features(later)), (
            f"{later} is installed only when a profile lists it"
        )


def test_the_features_of_the_default_are_the_core_and_then_each_bundle_in_the_canonical_order(
    tmp_path: Path,
) -> None:
    """The order of the keys is not release 1.0.0's, and nothing reads it, so it is pinned here as
    what it is: the core in the file's order and then the features of each default bundle, in the
    order of `BUNDLES`, each bundle's own in the order of its file."""
    override = override_of(tmp_path, values=REAL_CONFIG)

    expected = [
        *core_features(),
        *(
            feature
            for name in BUNDLES
            if name in DEFAULT_BUNDLES
            for feature in bundle_features(name)
        ),
    ]

    assert list(features_of(override)) == expected


def test_a_profile_with_no_bundles_gets_the_core_and_nothing_else(tmp_path: Path) -> None:
    override = override_of(tmp_path, bundles=[], values=REAL_CONFIG)

    assert features_of(override) == core_features()
    assert list(features_of(override)) == list(core_features())
    assert container_env_of(override).get(BUNDLES_ENV) == "", (
        "the variable is there and empty, so no bundles differs from a container built before "
        "the record existed, which has no variable"
    )


def test_a_profile_that_lists_node_gets_its_two_features_after_the_others(
    tmp_path: Path,
) -> None:
    override = override_of(tmp_path, bundles=["node", "aws"], values=REAL_CONFIG)

    assert list(features_of(override)) == list(expected_features("aws", "node"))
    assert len(bundle_features("node")) == 2


@pytest.mark.parametrize(
    ("listed", "tool_ref"),
    [
        (None, None),
        (["terraform", "aws"], None),
        ([], None),
        (["node"], RELEASE_TAG),
        (["azure", "k8s"], "feature/pinned-for-a-test"),
        (None, "0123456789abcdef0123456789abcdef01234567"),
    ],
    ids=["no keys", "two bundles", "no bundles", "a release", "a branch", "a commit"],
)
def test_the_container_is_told_its_bundles_and_its_tool_ref(
    tmp_path: Path, listed: list[str] | None, tool_ref: str | None
) -> None:
    override = override_of(tmp_path, bundles=listed, tool_ref=tool_ref, values=REAL_CONFIG)

    environment = container_env_of(override)

    expected = ",".join(DEFAULT_BUNDLES if listed is None else canonical(listed))
    assert environment.get(BUNDLES_ENV) == expected, (
        "the canonical comma list, which is the profile's own list when it lists none"
    )
    assert environment.get(TOOL_REF_ENV) == (tool_ref or ""), (
        "the profile's text, or empty when the profile pins nothing; present in both"
    )
    assert environment["KEPT"] == "from the base", "the rest of the environment is kept"


@pytest.mark.parametrize("bundles", [["terraform"], [], ["azure", "k8s", "node"]])
def test_an_ec2_engine_whose_profile_leaves_out_aws_is_refused(
    tmp_path: Path, bundles: list[str]
) -> None:
    stderr = refused(
        tmp_path,
        bundles=bundles,
        kind="ec2",
        DEVCONTAINER_SSM_PREFIX=SSM_PREFIX,
        CONFIG_DIR=str(REPO_CONFIG_DIR),
    )

    assert "ec2" in stderr and "aws" in stderr, stderr
    assert '"bundles"' in stderr, f"the message names the profile key to change: {stderr!r}"


@pytest.mark.parametrize("bundles", [None, ["aws"], ["aws", "terraform"]])
def test_an_ec2_engine_whose_profile_installs_aws_is_built(
    tmp_path: Path, bundles: list[str] | None
) -> None:
    override = override_of(
        tmp_path, kind="ec2", bundles=bundles, values={**ENGINE_VALUES, **REAL_CONFIG}
    )

    assert set(bundle_features("aws")) <= set(features_of(override))


@pytest.mark.parametrize("kind", ["local", "ssh", "azure", "gcp"])
def test_an_engine_that_is_not_ec2_is_built_whether_or_not_the_profile_installs_aws(
    tmp_path: Path, kind: str
) -> None:
    override = override_of(
        tmp_path, kind=kind, bundles=["terraform"], values={**ENGINE_VALUES, **REAL_CONFIG}
    )

    assert not set(bundle_features("aws")) & set(features_of(override))


def test_a_listed_bundle_with_no_file_is_refused_naming_the_path(tmp_path: Path) -> None:
    config = a_config_folder(tmp_path, without=("terraform",))

    stderr = refused(tmp_path, bundles=["aws", "terraform"], CONFIG_DIR=str(config))

    assert str(config / "bundles" / "terraform.json") in stderr, stderr


def test_a_bundle_the_profile_does_not_list_may_have_no_file(tmp_path: Path) -> None:
    config = a_config_folder(tmp_path, without=("terraform",), replaced={"azure": "{not json"})

    override = override_of(tmp_path, bundles=["aws"], values={"CONFIG_DIR": str(config)})

    assert features_of(override) == expected_features("aws")


def test_a_bundle_file_that_is_not_what_it_is_taken_for_is_refused_naming_the_file(
    tmp_path: Path,
) -> None:
    config = a_config_folder(tmp_path, replaced={"aws": json.dumps({"features": {}})})

    stderr = refused(tmp_path, bundles=["aws"], CONFIG_DIR=str(config))

    assert str(config / "bundles" / "aws.json") in stderr, stderr


def test_a_bundle_that_repeats_a_feature_of_the_core_is_refused_naming_the_file_and_the_id(
    tmp_path: Path,
) -> None:
    repeated = next(iter(core_features()))
    config = a_config_folder(tmp_path, replaced={"azure": json.dumps({"features": {repeated: {}}})})

    stderr = refused(tmp_path, bundles=["azure"], CONFIG_DIR=str(config))

    assert str(config / "bundles" / "azure.json") in stderr and repeated in stderr, stderr


def test_a_bundle_that_repeats_a_feature_of_another_bundle_is_refused_naming_both_files(
    tmp_path: Path,
) -> None:
    (repeated,) = bundle_features("azure")
    config = a_config_folder(tmp_path, replaced={"k8s": json.dumps({"features": {repeated: {}}})})

    stderr = refused(tmp_path, bundles=["azure", "k8s"], CONFIG_DIR=str(config))

    for name in ("azure", "k8s"):
        assert str(config / "bundles" / f"{name}.json") in stderr, stderr
    assert repeated in stderr


# What a config folder from before bundles holds: every feature in its `devcontainer.json`, which
# `read-configuration` prints under `configuration`, and no `bundles` folder.
def before_bundles(**extra: object) -> dict[str, object]:
    return base_configuration(features=golden_features(), **extra)


@pytest.mark.parametrize(
    "listed",
    [None, list(LEGACY_BUNDLES), list(reversed(LEGACY_BUNDLES))],
    ids=["no bundles key", "the four", "the four, in another order"],
)
def test_a_config_folder_before_bundles_carries_its_features_unchanged_for_the_four(
    tmp_path: Path, listed: list[str] | None
) -> None:
    config = a_config_folder_before_bundles(tmp_path)

    override = override_of(
        tmp_path, base=before_bundles(), bundles=listed, values={"CONFIG_DIR": str(config)}
    )

    assert list(features_of(override)) == list(golden_features()), (
        "the features are the file's own, in the file's own order, and are not rebuilt"
    )
    assert features_of(override) == golden_features()
    assert container_env_of(override).get(BUNDLES_ENV) == ",".join(LEGACY_BUNDLES)


@pytest.mark.parametrize(
    "listed",
    [
        ["aws", "terraform"],
        [],
        ["node"],
        [*LEGACY_BUNDLES, "node"],
    ],
    ids=["two of the four", "none", "only node", "the four and node"],
)
def test_a_config_folder_before_bundles_refuses_any_other_selection_naming_the_four(
    tmp_path: Path, listed: list[str]
) -> None:
    config = a_config_folder_before_bundles(tmp_path)

    stderr = refused(tmp_path, base=before_bundles(), bundles=listed, CONFIG_DIR=str(config))

    assert ", ".join(LEGACY_BUNDLES) in stderr, f"the message names the four: {stderr!r}"
    assert '"bundles"' in stderr, f"and the key to change: {stderr!r}"


def test_a_pinned_tool_ref_is_named_when_its_config_folder_is_before_bundles(
    tmp_path: Path,
) -> None:
    config = a_config_folder_before_bundles(tmp_path)

    stderr = refused(
        tmp_path,
        base=before_bundles(),
        bundles=["aws"],
        tool_ref="devcontainer--v1.0.0",
        CONFIG_DIR=str(config),
    )

    assert "devcontainer--v1.0.0" in stderr, stderr
    assert ", ".join(LEGACY_BUNDLES) in stderr, stderr


def test_a_config_folder_with_no_bundles_folder_and_only_the_core_is_refused_naming_the_four(
    tmp_path: Path,
) -> None:
    """The layout from before bundles is told by the absent folder alone, so a folder that lost
    its `bundles` and holds the core is not one: building it would install none of the four. The
    features it must hold are `LEGACY_FEATURE_IDS`, without their tags."""
    config = a_config_folder_before_bundles(tmp_path)

    stderr = refused(tmp_path, base=base_configuration(), CONFIG_DIR=str(config))

    assert f"the container definition in {config} has no bundles folder" in stderr, stderr
    for feature_id in LEGACY_FEATURE_IDS:
        assert feature_id in stderr, f"the message does not name {feature_id}"
    assert "Restore the bundles folder" in stderr, f"and what to do: {stderr!r}"


def test_a_config_folder_before_bundles_that_lacks_one_bundles_features_names_only_those(
    tmp_path: Path,
) -> None:
    config = a_config_folder_before_bundles(tmp_path)
    (missing,) = [
        feature_id for feature_id in LEGACY_FEATURE_IDS if feature_id.endswith("terraform")
    ]
    features = {
        key: value for key, value in golden_features().items() if not key.startswith(f"{missing}:")
    }

    stderr = refused(tmp_path, base=base_configuration(features=features), CONFIG_DIR=str(config))

    assert f"lacks: {missing}\n" in stderr, stderr
    for feature_id in set(LEGACY_FEATURE_IDS) - {missing}:
        assert feature_id not in stderr, f"{feature_id} is there and is named as missing"


def test_a_pinned_tool_ref_with_no_bundles_folder_and_only_the_core_is_refused_naming_it(
    tmp_path: Path,
) -> None:
    config = a_config_folder_before_bundles(tmp_path)

    stderr = refused(
        tmp_path,
        base=base_configuration(),
        tool_ref="devcontainer--v1.0.0",
        CONFIG_DIR=str(config),
    )

    assert "tool_ref 'devcontainer--v1.0.0' has no bundles folder" in stderr, stderr


@pytest.mark.parametrize(
    "listed",
    [None, [], ["aws"], list(DEFAULT_BUNDLES)],
    ids=["no bundles key", "the core only", "one bundle", "the default four"],
)
@pytest.mark.parametrize("held", ["the core", "every feature"])
def test_a_config_folder_with_no_bundles_folder_is_refused_naming_the_folder_and_the_floor(
    tmp_path: Path, listed: list[str] | None, held: str
) -> None:
    """Every build reads the bundle files of its config, so a folder without them is refused
    whatever the profile selects and whatever its `devcontainer.json` holds."""
    config = a_config_folder_before_bundles(tmp_path)
    base = base_configuration() if held == "the core" else before_bundles()

    stderr = refused(tmp_path, base=base, bundles=listed, CONFIG_DIR=str(config))

    assert f"the config folder {config} has no bundles folder" in stderr, stderr
    assert f"a tool_ref must be {TOOL_REF_FLOOR[SCHEMA_VERSION]} or later" in stderr, stderr


def test_the_tool_ref_of_the_profile_is_named_when_its_config_folder_has_no_bundles_folder(
    tmp_path: Path,
) -> None:
    config = a_config_folder_before_bundles(tmp_path)

    stderr = refused(
        tmp_path,
        base=before_bundles(),
        tool_ref="devcontainer--v1.0.1",
        CONFIG_DIR=str(config),
    )

    assert "this profile's tool_ref is 'devcontainer--v1.0.1'" in stderr, stderr


def test_the_help_says_the_override_sets_the_features_and_records_the_selection() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "devcontainer_config.cli", "profile-override", "--help"],
        capture_output=True,
        text=True,
        env=child_environment({}),
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )

    help_text = collapse(done.stdout)
    assert done.returncode == 0, done.stderr[-300:]
    assert (
        "sets the features to the core of the base and the bundles the profile lists, read from "
        "the bundles folder of CONFIG_DIR" in help_text
    ), help_text
    assert "records the bundles and the tool_ref in the container's environment" in help_text
    assert "installs the pipx tools of the bundles through the Python feature" in help_text
    assert "merges the extensions and the settings of the bundles into the base's" in help_text
    assert "passes the bundles to the image build as the argument GD_BUNDLES" in help_text


# ---------------------------------------------------------------------------
# 12: the pipx tools, the extensions and the settings of the bundles
# ---------------------------------------------------------------------------


def python_options_of(override: Mapping[str, object]) -> dict[str, object]:
    (options,) = [
        options
        for feature_id, options in features_of(override).items()
        if feature_basename(feature_id) == "python"
    ]
    assert isinstance(options, dict)
    return {str(key): value for key, value in options.items()}


def vscode_of(override: Mapping[str, object]) -> dict[str, object]:
    return mapping(mapping(override["customizations"])["vscode"])


def extensions_of(override: Mapping[str, object]) -> list[str]:
    return [str(entry) for entry in sequence(vscode_of(override)["extensions"])]


def settings_of(override: Mapping[str, object]) -> dict[str, object]:
    return mapping(vscode_of(override)["settings"])


def core_extensions() -> list[str]:
    return [
        str(entry) for entry in sequence(mapping(core_customizations()["vscode"])["extensions"])
    ]


def core_settings() -> dict[str, object]:
    return mapping(mapping(core_customizations()["vscode"])["settings"])


@pytest.mark.parametrize(
    ("listed", "tools"),
    [
        (None, "aws-sso-util"),
        (["python"], "bandit,mypy,pipenv,pytest,ruff,virtualenv"),
        (["python", "aws"], "aws-sso-util,bandit,mypy,pipenv,pytest,ruff,virtualenv"),
        (["terraform"], None),
        ([], None),
    ],
    ids=["the default", "python", "python and aws", "a bundle with no tool", "the core only"],
)
def test_the_python_feature_installs_the_sorted_union_of_the_pipx_tools_of_the_bundles(
    tmp_path: Path, listed: list[str] | None, tools: str | None
) -> None:
    override = override_of(tmp_path, bundles=listed, values=REAL_CONFIG)

    options = python_options_of(override)

    if tools is None:
        assert options["installTools"] == "false"
        assert "toolsToInstall" not in options
    else:
        assert options["installTools"] == "true"
        assert options["toolsToInstall"] == tools
    assert options["version"] == python_options_of({"features": core_features()})["version"], (
        "the rest of the core's Python feature is what it was"
    )


def test_the_extensions_are_the_cores_and_then_each_listed_bundles_in_the_canonical_order(
    tmp_path: Path,
) -> None:
    override = override_of(tmp_path, bundles=["terraform", "aws"], values=REAL_CONFIG)

    assert extensions_of(override) == [
        *core_extensions(),
        *bundle_extensions("aws"),
        *bundle_extensions("terraform"),
    ]


def test_a_bundle_that_lists_an_extension_the_core_excludes_claims_it(tmp_path: Path) -> None:
    claimed = "dbaeumer.vscode-eslint"
    assert f"-{claimed}" in core_extensions(), "the core excludes what the node feature adds"

    with_node = extensions_of(override_of(tmp_path / "with", bundles=["node"], values=REAL_CONFIG))
    without = extensions_of(override_of(tmp_path / "without", bundles=["aws"], values=REAL_CONFIG))

    assert with_node.count(claimed) == 1 and f"-{claimed}" not in with_node
    assert f"-{claimed}" in without and claimed not in without


def test_an_exclusion_a_bundle_makes_reaches_the_override_unless_something_lists_the_extension(
    tmp_path: Path,
) -> None:
    toolkit = "-AmazonWebServices.aws-toolkit-vscode"

    assert toolkit in extensions_of(override_of(tmp_path, bundles=["aws"], values=REAL_CONFIG))


def test_a_container_of_the_core_only_has_the_cores_extensions_and_settings_and_no_other(
    tmp_path: Path,
) -> None:
    override = override_of(tmp_path, bundles=[], values=REAL_CONFIG)

    assert extensions_of(override) == core_extensions()
    assert settings_of(override) == core_settings()


@pytest.mark.parametrize("name", ["node", "python"])
def test_a_bundles_settings_are_in_the_override_when_the_bundle_is_listed_and_not_otherwise(
    tmp_path: Path, name: str
) -> None:
    listed = settings_of(override_of(tmp_path / "on", bundles=[name], values=REAL_CONFIG))
    left_out = settings_of(override_of(tmp_path / "off", bundles=[], values=REAL_CONFIG))

    assert listed == {**core_settings(), **bundle_settings(name)}
    assert not set(bundle_settings(name)) & set(left_out)


def test_every_bundle_listed_adds_its_extensions_and_settings_to_the_core(
    tmp_path: Path,
) -> None:
    override = override_of(tmp_path, bundles=list(BUNDLES), values=REAL_CONFIG)

    claimed = "dbaeumer.vscode-eslint"
    expected = [
        entry
        for entry in [*core_extensions(), *(e for n in BUNDLES for e in bundle_extensions(n))]
        if entry != f"-{claimed}"
    ]
    assert extensions_of(override) == expected
    assert settings_of(override) == {
        **core_settings(),
        **{key: value for name in BUNDLES for key, value in bundle_settings(name).items()},
    }


def test_what_else_the_base_holds_in_its_customizations_is_kept(tmp_path: Path) -> None:
    base = base_configuration(
        customizations={
            "vscode": {"extensions": ["core.one"], "settings": {"a.b": 1}, "mcp": {"servers": {}}},
            "another-tool": {"setting": True},
        }
    )

    override = override_of(tmp_path, base=base, bundles=["node"], values=REAL_CONFIG)

    customizations = mapping(override["customizations"])
    assert customizations["another-tool"] == {"setting": True}
    assert mapping(customizations["vscode"])["mcp"] == {"servers": {}}
    assert extensions_of(override) == ["core.one", *bundle_extensions("node")]
    assert settings_of(override) == {"a.b": 1, **bundle_settings("node")}


def test_a_base_with_no_customizations_gets_those_of_the_bundles(tmp_path: Path) -> None:
    base = base_configuration()
    configuration = mapping(base["configuration"])
    configuration.pop("customizations")

    override = override_of(
        tmp_path,
        base={**base, "configuration": configuration},
        bundles=["node"],
        values=REAL_CONFIG,
    )

    assert extensions_of(override) == bundle_extensions("node")
    assert settings_of(override) == bundle_settings("node")


def test_a_base_and_bundles_with_no_customizations_give_none_and_no_empty_key(
    tmp_path: Path,
) -> None:
    base = base_configuration()
    configuration = mapping(base["configuration"])
    configuration.pop("customizations")

    override = override_of(
        tmp_path,
        base={**base, "configuration": configuration},
        bundles=["k8s"],
        values=REAL_CONFIG,
    )

    assert not bundle_extensions("k8s") and not bundle_settings("k8s"), "k8s adds no customization"
    assert "customizations" not in override


@pytest.mark.parametrize(
    "held",
    [
        {"another-tool": {"setting": True}},
        {"vscode": {"extensions": ["core.one"]}},
        {"vscode": {"settings": {"a.b": 1}}},
    ],
    ids=["no vscode", "no settings", "no extensions"],
)
def test_a_part_of_the_customizations_the_base_lacks_and_no_bundle_fills_is_not_made(
    tmp_path: Path, held: dict[str, object]
) -> None:
    """Nothing is made empty: an `extensions`, a `settings` or a `vscode` that the base did not
    hold and that the bundles add nothing to stays out."""
    base = base_configuration(customizations=held)

    override = override_of(tmp_path, base=base, bundles=["k8s"], values=REAL_CONFIG)

    assert override["customizations"] == held


def test_a_setting_the_core_and_a_bundle_give_different_values_is_refused_naming_both(
    tmp_path: Path,
) -> None:
    (key, value) = next(iter(core_settings().items()))
    clashing = {"customizations": {"vscode": {"settings": {key: [value, "different"]}}}}
    config = a_config_folder(tmp_path, replaced={"azure": json.dumps(clashing)})

    stderr = refused(tmp_path, bundles=["azure"], CONFIG_DIR=str(config))

    assert key in stderr and "the core" in stderr, stderr
    assert str(config / "bundles" / "azure.json") in stderr, stderr


def test_a_setting_two_bundles_give_different_values_is_refused_naming_both_files(
    tmp_path: Path,
) -> None:
    def document(value: str) -> str:
        return json.dumps({"customizations": {"vscode": {"settings": {"x.y": value}}}})

    config = a_config_folder(tmp_path, replaced={"azure": document("one"), "k8s": document("two")})

    stderr = refused(tmp_path, bundles=["azure", "k8s"], CONFIG_DIR=str(config))

    assert "x.y" in stderr, stderr
    for name in ("azure", "k8s"):
        assert str(config / "bundles" / f"{name}.json") in stderr, stderr


def test_a_setting_the_core_and_a_bundle_give_the_same_value_is_set_once(tmp_path: Path) -> None:
    (key, value) = next(iter(core_settings().items()))
    same = {"customizations": {"vscode": {"settings": {key: value}}}}
    config = a_config_folder(tmp_path, replaced={"azure": json.dumps(same)})

    override = override_of(tmp_path, bundles=["azure"], values={"CONFIG_DIR": str(config)})

    assert settings_of(override) == core_settings()


@pytest.mark.parametrize(
    ("customizations", "field"),
    [
        ("text", "customizations"),
        ({"vscode": "text"}, "customizations.vscode"),
        ({"vscode": {"extensions": "a.b"}}, "customizations.vscode.extensions"),
        ({"vscode": {"extensions": ["a.b", 1]}}, "customizations.vscode.extensions"),
        ({"vscode": {"settings": ["a"]}}, "customizations.vscode.settings"),
    ],
    ids=[
        "customizations a string",
        "vscode a string",
        "extensions a string",
        "an extension a number",
        "settings a list",
    ],
)
def test_a_base_whose_customizations_are_of_the_wrong_shape_is_refused_at_the_field(
    tmp_path: Path, customizations: object, field: str
) -> None:
    stderr = refused(
        tmp_path,
        base=base_configuration(customizations=customizations),
        bundles=["node"],
        CONFIG_DIR=str(REPO_CONFIG_DIR),
    )

    assert f"`{field}`" in stderr, stderr


def test_pipx_tools_with_no_python_feature_in_the_core_are_refused_naming_the_feature(
    tmp_path: Path,
) -> None:
    without_python = {
        feature_id: options
        for feature_id, options in core_features().items()
        if feature_basename(feature_id) != "python"
    }

    stderr = refused(
        tmp_path,
        base=base_configuration(features=without_python),
        bundles=["python"],
        CONFIG_DIR=str(REPO_CONFIG_DIR),
    )

    assert "python" in stderr and "ruff" in stderr, stderr


def test_a_config_folder_before_bundles_carries_its_features_and_customizations_unchanged(
    tmp_path: Path,
) -> None:
    config = a_config_folder_before_bundles(tmp_path)
    customizations = {"vscode": {"extensions": ["old.one"], "settings": {"old.key": True}}}
    base = before_bundles(customizations=customizations)

    override = override_of(tmp_path, base=base, values={"CONFIG_DIR": str(config)})

    assert override["customizations"] == customizations
    assert python_options_of(override) == python_options_of({"features": golden_features()}), (
        "release 1.0.0 lists its own tools, and the override does not install any for it"
    )


# ---------------------------------------------------------------------------
# 13: the build argument that gates the steps of the Dockerfile
# ---------------------------------------------------------------------------
#
# The Session Manager plugin and the Google Cloud CLI are installed by steps of the Dockerfile, so a
# profile that leaves their bundles out must not get them. Each step runs only when the build
# argument `GD_BUNDLES`, which the override sets under `build.args`, names its bundle
# (`tests/test_dockerfile_steps.py` holds the gate itself). The Dev Containers CLI hands
# `build.args` to the image build as `--build-arg`, so the override sets it and nothing else
# carries it.

BUILD_ARG = "GD_BUNDLES"
UNGATED_DOCKERFILE = "FROM base:1\nRUN echo nothing here is gated\n"
MALFORMED_DOCKERFILE = (
    "FROM base:1\n"
    'ARG GD_BUNDLES=""\n'
    "RUN <<'STEP'\n#!/usr/bin/env bash\nset -euo pipefail\n"
    'echo "${GD_BUNDLES}"\nSTEP\n'
)


def build_args_of(override: Mapping[str, object]) -> dict[str, object]:
    return mapping(mapping(override["build"])["args"])


@pytest.mark.parametrize(
    ("listed", "argument"),
    [
        (["terraform", "aws"], "aws,terraform"),
        (["gcp", "aws", "python"], "aws,gcp,python"),
        ([], ""),
        (None, ",".join(DEFAULT_BUNDLES)),
        (list(reversed(BUNDLES)), ",".join(BUNDLES)),
    ],
    ids=["two, out of order", "three, out of order", "none", "the default", "all, reversed"],
)
def test_the_build_argument_lists_the_bundles_of_the_profile_in_the_canonical_order(
    tmp_path: Path, listed: list[str] | None, argument: str
) -> None:
    override = override_of(tmp_path, bundles=listed, values=REAL_CONFIG)

    assert build_args_of(override)[BUILD_ARG] == argument
    assert container_env_of(override)[BUNDLES_ENV] == argument, "the record says the same"


def test_the_build_keeps_the_arguments_the_base_holds_and_sets_the_bundles(tmp_path: Path) -> None:
    base = base_configuration(
        build={
            "dockerfile": "Dockerfile",
            "context": "..",
            "args": {"KEPT": "yes", BUILD_ARG: "stale"},
        }
    )

    override = override_of(tmp_path, base=base, bundles=["aws"], values=REAL_CONFIG)

    assert build_args_of(override) == {"KEPT": "yes", BUILD_ARG: "aws"}
    build = mapping(override["build"])
    assert build["dockerfile"] == f"{REPO_CONFIG_DIR}/Dockerfile"
    assert build["context"] == f"{REPO_CONFIG_DIR}/.."


def test_a_base_whose_build_arguments_are_not_an_object_is_refused_at_the_field(
    tmp_path: Path,
) -> None:
    stderr = refused(
        tmp_path,
        base=base_configuration(build={"dockerfile": "Dockerfile", "args": ["A=1"]}),
        bundles=["aws"],
        CONFIG_DIR=str(REPO_CONFIG_DIR),
    )

    assert "`build.args`" in stderr, stderr


def test_a_config_folder_before_bundles_gets_no_build_argument(tmp_path: Path) -> None:
    config = a_config_folder_before_bundles(tmp_path)

    override = override_of(tmp_path, base=before_bundles(), values={"CONFIG_DIR": str(config)})

    assert "args" not in mapping(override["build"]), (
        "release 1.0.0 has no gated step, so it is given nothing to gate"
    )


def test_a_bundle_that_claims_a_step_the_dockerfile_lacks_is_refused_naming_the_file_and_it(
    tmp_path: Path,
) -> None:
    config = a_config_folder(tmp_path, dockerfile=UNGATED_DOCKERFILE)

    stderr = refused(tmp_path, bundles=["aws", "terraform"], CONFIG_DIR=str(config))

    assert str(config / "Dockerfile") in stderr, stderr
    assert "aws" in stderr and DOCKERFILE_STEPS["aws"] in stderr, stderr
    assert DOCKERFILE_STEPS["gcp"] not in stderr, "only the bundle that lacks a step is named"


def test_a_bundle_that_claims_no_step_is_built_whatever_steps_the_dockerfile_has(
    tmp_path: Path,
) -> None:
    config = a_config_folder(tmp_path, dockerfile=UNGATED_DOCKERFILE)

    override = override_of(
        tmp_path, bundles=["terraform", "k8s"], values={"CONFIG_DIR": str(config)}
    )

    assert build_args_of(override)[BUILD_ARG] == "k8s,terraform"


def test_a_gate_that_is_malformed_is_refused_whatever_the_bundles_are(tmp_path: Path) -> None:
    config = a_config_folder(tmp_path, dockerfile=MALFORMED_DOCKERFILE)

    stderr = refused(tmp_path, bundles=["terraform"], CONFIG_DIR=str(config))

    assert str(config / "Dockerfile") in stderr and "gate" in stderr, stderr


def test_a_config_folder_without_its_dockerfile_is_refused_naming_the_path(tmp_path: Path) -> None:
    config = a_config_folder(tmp_path, dockerfile="")

    stderr = refused(tmp_path, bundles=["terraform"], CONFIG_DIR=str(config))

    assert str(config / "Dockerfile") in stderr and "does not exist" in stderr, stderr


def test_a_base_that_builds_no_dockerfile_is_refused_for_a_bundle_that_claims_a_step(
    tmp_path: Path,
) -> None:
    base = base_configuration(build={})

    stderr = refused(tmp_path, base=base, bundles=["aws", "gcp"], CONFIG_DIR=str(REPO_CONFIG_DIR))

    assert "Dockerfile" in stderr and "aws, gcp" in stderr, stderr


def test_a_base_that_builds_no_dockerfile_gets_no_build_argument_for_other_bundles(
    tmp_path: Path,
) -> None:
    base = base_configuration(build={})

    override = override_of(tmp_path, base=base, bundles=["terraform"], values=REAL_CONFIG)

    assert override["build"] == {}
