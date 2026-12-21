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
`tmp_path`, because the opencode toggles come from the profile file, not from an argument.
"""

from __future__ import annotations

import json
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
    SERVER_VOLUMES,
    WORKSPACES_ROOT,
    base_configuration,
)
from devcontainer_config.hostprobe import read_positive_seconds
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


def a_profile(tmp_path: Path, providers: list[str] | None = None, name: str = PROFILE) -> Path:
    """A valid profile file in the folder `name`, listing `providers` for opencode if given."""
    document = fixture_document()
    if providers is not None:
        # A provider the profile lists needs its key among the secrets, so the profile is valid.
        keys = {f"{provider.upper()}_API_KEY": {"source": "keychain"} for provider in providers}
        document = changed(
            document,
            (("opencode", "providers"), providers),
            (("secrets",), {"EXAMPLE_API_TOKEN": {"source": "keychain"}, **keys}),
        )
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
    providers: list[str] | None = None,
    kind: str = "local",
    profile: str = PROFILE,
    values: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """The override the command prints for a good input; the run must have succeeded."""
    profile_file = a_profile(tmp_path, providers, profile)
    done = run_override(
        json.dumps(base_configuration() if base is None else base),
        settings_for(profile_file, kind, **(values or {})),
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
    override = override_of(tmp_path, base=base_configuration(runArgs=base_run_args))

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
        base=base_configuration(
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


@pytest.mark.parametrize(
    ("providers", "zai", "openrouter"),
    [
        (["zai"], "1", "0"),
        (["openrouter"], "0", "1"),
        (["zai", "openrouter"], "1", "1"),
        ([], "0", "0"),
    ],
    ids=["zai only", "openrouter only", "both", "neither"],
)
def test_opencode_toggles_come_from_the_profile(
    tmp_path: Path, providers: list[str], zai: str, openrouter: str
) -> None:
    both_on = {"ZAI_ENABLED": "1", "OPENROUTER_ENABLED": "1", "KEPT": "from the base"}
    override = override_of(
        tmp_path, base=base_configuration(containerEnv=both_on), providers=providers
    )

    environment = container_env_of(override)

    assert (environment["ZAI_ENABLED"], environment["OPENROUTER_ENABLED"]) == (zai, openrouter), (
        "the profile decides, whatever the base said"
    )
    assert environment["KEPT"] == "from the base", "the rest of the base's environment is kept"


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
        "ZAI_ENABLED": "1",
        "OPENROUTER_ENABLED": "0",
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
        base=base_configuration(build={"dockerfile": "Dockerfile", "context": ".."}),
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

    override = override_of(
        tmp_path, base=base_configuration(**said), kind=kind, values=ENGINE_VALUES
    )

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
        json.dumps(base_configuration()), settings_for(a_profile(tmp_path), kind, **values)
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

    done = run_override(json.dumps(base_configuration()), settings)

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

    done = run_override(json.dumps(base_configuration()), settings, *words)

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

    done = run_override(json.dumps(base_configuration()), settings)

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
