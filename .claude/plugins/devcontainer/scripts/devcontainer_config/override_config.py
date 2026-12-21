"""The configuration a build hands `devcontainer up` in place of the repository's own.

Every engine builds the same way (decision D8), so every build runs `devcontainer up` from one
generated configuration. It starts from what `devcontainer read-configuration` resolved from
`.devcontainer/devcontainer.json`, which is static and valid on its own, and adds what only a build
for one profile knows:

- the workspace is the volume `general-dev-<profile>`, mounted at the workspaces root, and the
  workspace folder is `/workspaces/general-dev`, whatever the folder of the checkout is called;
- the container is named `general-dev-<profile>` and carries the labels `devcontainer.project`,
  `devcontainer.profile` and `devcontainer.profile.ref`, which every selecting target reads;
- the environment names where Claude keeps its state, `CLAUDE_CONFIG_DIR`, which is the mount point
  of the profile's `-claude` volume (decision D17), records the profile's bundles and `tool_ref`
  (under the names `gd_kit.profile.bundles` gives, which only a rebuild changes), records the
  layout of a config root from before bundles (`layout_record`), carries what the engine kind's
  postCreate bootstrap reads, and, for a config root from before the container dropped opencode,
  sets that root's two provider variables to `0` (`legacy_toggles`);
- the features are the core, which the base holds, and the bundles the profile lists, from the
  files of the `bundles` folder of the config. The Dev Containers CLI reads the override in place of
  `devcontainer.json`, it does not merge the two, so this replaces the base's `features` and a
  bundle left out is not installed. The pipx tools of the bundles are installed by the Python
  feature of the core, whose options the override sets, and the extensions and settings the bundles
  own are merged into the base's `customizations.vscode` (the rules are `bundle_merge`'s). A config
  folder with no `bundles` folder is from before bundles and installs the four of release 1.0.0
  whatever the profile says, with gcloud and the Python tools besides, so it accepts only those
  four and its features and customizations are carried unchanged, once the features are known to be
  there: the absent folder is the only sign of the layout, so a `devcontainer.json` that lacks one
  of `LEGACY_FEATURE_IDS` is refused, naming the ids. An `ec2` engine needs the `aws` bundle,
  because the bootstrap that reads its store runs the AWS CLI;
- the Dockerfile and its context are made absolute, since the override is read from a temporary
  file and not from the folder the paths in the base are relative to. The bundles of the profile
  are also passed to the image build as the build argument `GD_BUNDLES`, which gates the steps of
  the Dockerfile that install the tools of the bundles no feature installs (`dockerfile_steps`),
  so a bundle left out has none of its tools, and a Dockerfile that does not gate them as it must
  is refused;
- `updateRemoteUserUID` is false, so the container user keeps the uid its image gives it on every
  host. The build hands the workspace and the Claude volume to that uid, and they are named volumes
  and not binds of the host's files; the Dev Containers CLI on a Linux host would otherwise change
  the user's uid to the host user's and leave the user with files it does not own.

The command is `python3 -m devcontainer_config.cli profile-override KEY=VALUE...` with
`devcontainer read-configuration`'s output on standard input and the override on standard output.
The settings are `PROFILE_FILE`, `PROFILE_REF`, `ENGINE_KIND`, `CONFIG_DIR` and
`CONTAINER_WORKSPACES_ROOT`, and the values an engine kind's patch is made from, named as the
container's own environment names them. `CONTAINER_WORKSPACES_ROOT` is one absolute path with no
comma, quote or control character, because it is written into the workspace mount. Nothing here
reads a value: a profile holds names only, and the environment of an engine holds the names of its
stores.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from gd_kit.profile import load_profile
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

from devcontainer_config import bundle_merge, containers, dockerfile_steps, repo
from devcontainer_config import bundles as bundle_files

JsonObject = dict[str, object]

# The engine kinds a build is for: the engine of this machine, and the four kinds of remote engine
# `rd_engine_kind` names (an EC2 instance is `ec2`, the default of that predicate).
KIND_LOCAL = "local"
KIND_EC2 = "ec2"
KIND_SSH = "ssh"
KIND_AZURE = "azure"
KIND_GCP = "gcp"

# The environment a container reads to find its store, by the names it reads them under.
ENGINE_KIND_VARIABLE = "DEVCONTAINER_ENGINE_KIND"
SSM_PREFIX_VARIABLE = "DEVCONTAINER_SSM_PREFIX"
VAULT_NAME_VARIABLE = "DEVCONTAINER_VAULT_NAME"
GCP_PROJECT_VARIABLE = "DEVCONTAINER_GCP_PROJECT"
SECRETS_PREFIX_VARIABLE = "DEVCONTAINER_SECRETS_PREFIX"

# What each kind adds to the container's environment: the entries it always has, and the values it
# needs from the caller, which go in under the names they are given by. An ssh engine has no store,
# and gets the prefix empty, as it always has: its seed volume carries the files a store would.
_ENGINE_PATCHES: Mapping[str, tuple[Mapping[str, str], tuple[str, ...]]] = {
    KIND_LOCAL: ({}, ()),
    KIND_EC2: ({}, (SSM_PREFIX_VARIABLE,)),
    KIND_SSH: ({SSM_PREFIX_VARIABLE: ""}, ()),
    KIND_AZURE: ({ENGINE_KIND_VARIABLE: KIND_AZURE}, (VAULT_NAME_VARIABLE,)),
    KIND_GCP: (
        {ENGINE_KIND_VARIABLE: KIND_GCP},
        (GCP_PROJECT_VARIABLE, SECRETS_PREFIX_VARIABLE),
    ),
}

# The settings the command takes. The first five are required, and an engine's values are optional
# beyond what its kind needs.
PROFILE_FILE = "PROFILE_FILE"
PROFILE_REF = "PROFILE_REF"
ENGINE_KIND = "ENGINE_KIND"
CONFIG_DIR = "CONFIG_DIR"
WORKSPACES_ROOT = "CONTAINER_WORKSPACES_ROOT"
_REQUIRED = (PROFILE_FILE, PROFILE_REF, ENGINE_KIND, CONFIG_DIR, WORKSPACES_ROOT)
_ENGINE_VALUES = (
    SSM_PREFIX_VARIABLE,
    VAULT_NAME_VARIABLE,
    GCP_PROJECT_VARIABLE,
    SECRETS_PREFIX_VARIABLE,
)

CLAUDE_CONFIG_DIR_VARIABLE = "CLAUDE_CONFIG_DIR"

# The one rule left of the section a profile used to hold for opencode. A config root from before
# the container dropped opencode has the file that configures it, and its postCreate refused to
# provision unless both provider variables were set. A profile no longer says which providers
# opencode may call, so a build of such a root turns both off. A root without the file reads
# neither variable and gets neither (docs/adr/0005 states the rule).
LEGACY_CONFIG_FILE = "opencode.json"
LEGACY_TOGGLES = ("ZAI_ENABLED", "OPENROUTER_ENABLED")
LEGACY_TOGGLE_OFF = "0"

# What the container records of its profile's selection, which only a rebuild changes, is
# `BUNDLES_ENV` and `TOOL_REF_ENV`. Both are set on every build, empty when there is nothing to say
# (no bundles, no `tool_ref`), so a container that has the variable empty differs from one built
# before the record, which has no variable. `LAYOUT_ENV` records something about the image and not
# about the selection, and only for a config folder from before bundles (`layout_record`).

# The bundle that puts the AWS CLI on the path, found by the command and not by its name, which is
# gd-kit's to say. An `ec2` engine's bootstrap reads its store with `aws`, so a profile on that
# engine cannot leave it out.
(AWS_BUNDLE,) = [name for name, commands in BUNDLE_COMMANDS.items() if "aws" in commands]

# What a workspaces root cannot hold, each with its name for the message. The root is written into
# `target=<root>` in a `--mount` string and into the workspace folder, and docker reads that string
# as comma separated fields in which a quote opens a quoted field, so either one in the value would
# add or change an option the build never set.
_MOUNT_SEPARATORS: Mapping[str, str] = {",": "comma", '"': "quote"}

# The labels the build owns, which it replaces in what the base carries in `runArgs`.
_OWNED_LABELS = frozenset(
    {containers.PROJECT_LABEL, containers.PROFILE_LABEL, containers.PROFILE_REF_LABEL}
)

_READ_CONFIGURATION = "devcontainer read-configuration --workspace-folder <checkout>"


class OverrideConfigError(RuntimeError):
    """The override cannot be made. The message says what is wrong and how to fix it."""


@dataclass(frozen=True)
class EngineEnvironment:
    """The engine a build is for: its kind, and the values the kind's patch is made from."""

    kind: str
    values: Mapping[str, str]


@dataclass(frozen=True)
class Settings:
    """What the command was given, checked."""

    profile_file: Path
    profile_ref: str
    config_dir: str
    workspaces_root: str
    engine: EngineEnvironment


# ---------------------------------------------------------------------------
# the settings
# ---------------------------------------------------------------------------


def parse_settings(arguments: Sequence[str]) -> Settings:
    """The `Settings` that `KEY=VALUE` arguments say, or the failure that lists every problem.

    Raises:
        OverrideConfigError: an argument is not `KEY=VALUE`, names no setting or names one twice, a
            required setting is missing or empty, or the engine kind is not one of the kinds.
    """
    given: dict[str, str] = {}
    problems: list[str] = []
    known = (*_REQUIRED, *_ENGINE_VALUES)
    for argument in arguments:
        key, separator, value = argument.partition("=")
        if not separator:
            problems.append(f"{argument!r} is not KEY=VALUE")
        elif key not in known:
            problems.append(f"{key} is not a setting; the settings are {', '.join(known)}")
        elif key in given:
            problems.append(f"{key} is given more than once")
        else:
            given[key] = value
    problems.extend(
        f"{key} is not set" if key not in given else f"{key} is empty"
        for key in _REQUIRED
        if not given.get(key)
    )
    kind = given.get(ENGINE_KIND)
    if kind and kind not in _ENGINE_PATCHES:
        problems.append(f"{ENGINE_KIND}={kind} is not a kind; the kinds are {_kinds()}")
    problems.extend(_workspaces_root_problems(given.get(WORKSPACES_ROOT)))
    if problems:
        raise OverrideConfigError(
            "ERROR: profile-override cannot use its arguments\n"
            + "\n".join(f"  {problem}" for problem in problems)
        )
    return Settings(
        profile_file=Path(given[PROFILE_FILE]),
        profile_ref=given[PROFILE_REF],
        config_dir=given[CONFIG_DIR],
        workspaces_root=given[WORKSPACES_ROOT],
        engine=EngineEnvironment(
            kind=given[ENGINE_KIND],
            values={key: given[key] for key in _ENGINE_VALUES if key in given},
        ),
    )


def _kinds() -> str:
    return ", ".join(_ENGINE_PATCHES)


def _workspaces_root_problems(value: str | None) -> list[str]:
    """What is wrong with the value of `CONTAINER_WORKSPACES_ROOT`, which is one absolute path.

    A value that is not given or is empty is reported as a missing setting and not here. The value
    is the user's own environment, so it is checked where it is read: a relative path names no
    mount target, and a comma, a quote or a control character would change the mount option it is
    written into.
    """
    if not value:
        return []
    shown = f"{WORKSPACES_ROOT}={value!r}"
    problems = [
        f"{shown} holds a {name}, which would add or change a mount option; use a path without it"
        for separator, name in _MOUNT_SEPARATORS.items()
        if separator in value
    ]
    if not value.isprintable():
        problems.append(f"{shown} holds a control character; use a path without one")
    if not value.startswith("/"):
        problems.append(f"{shown} is not an absolute path; it must start with a slash")
    return problems


# ---------------------------------------------------------------------------
# the base
# ---------------------------------------------------------------------------


def configuration_of(read_configuration_output: str) -> JsonObject:
    """The resolved configuration inside what `devcontainer read-configuration` printed.

    Raises:
        OverrideConfigError: the text is not JSON, or is not an object that holds an object under
            `configuration`.
    """
    refusal = OverrideConfigError(
        "ERROR: standard input is not what `devcontainer read-configuration` prints\n"
        "It is a JSON object that holds the resolved config as an object under `configuration`.\n"
        f"Pipe it in: {_READ_CONFIGURATION} | python3 -m devcontainer_config.cli profile-override"
    )
    try:
        document = json.loads(read_configuration_output)
    except json.JSONDecodeError as error:
        raise refusal from error
    configuration = document.get("configuration") if isinstance(document, dict) else None
    if not isinstance(configuration, dict):
        raise refusal
    return {str(key): value for key, value in configuration.items()}


def _object_of(
    configuration: Mapping[str, object], key: str, field: str | None = None
) -> JsonObject:
    """The object `configuration` holds under `key`, which is empty when it holds none.

    `field` is the name the refusal gives the key when it is nested, as `customizations.vscode`.
    """
    value = configuration.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise OverrideConfigError(
            f"ERROR: `{field or key}` in the configuration is not a JSON object"
        )
    return {str(name): item for name, item in value.items()}


def _list_of(
    configuration: Mapping[str, object], key: str, field: str | None = None
) -> list[object]:
    value = configuration.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise OverrideConfigError(
            f"ERROR: `{field or key}` in the configuration is not a JSON array"
        )
    return list(value)


# ---------------------------------------------------------------------------
# the override
# ---------------------------------------------------------------------------


def engine_patch(engine: EngineEnvironment) -> dict[str, str]:
    """What `engine`'s kind adds to the container's environment.

    Raises:
        OverrideConfigError: the kind is not one of the kinds, or a value it needs is empty.
    """
    if engine.kind not in _ENGINE_PATCHES:
        raise OverrideConfigError(
            f"ERROR: {ENGINE_KIND}={engine.kind} is not a kind; the kinds are {_kinds()}"
        )
    fixed, needed = _ENGINE_PATCHES[engine.kind]
    missing = [name for name in needed if not engine.values.get(name)]
    if missing:
        raise OverrideConfigError(
            f"ERROR: an {engine.kind} engine needs {', '.join(missing)}, which is empty\n"
            "The container's postCreate reads it to find the store its configuration is in. It "
            "comes from the engine's resolved address block; an azure or gcp engine's is in the "
            "record that `make instance-deploy INSTANCE=<name>` writes.\n"
            "What is configured:  make list-instances"
        )
    return {**fixed, **{name: engine.values[name] for name in needed}}


def _without_owned_arguments(run_args: Sequence[object]) -> list[str]:
    """`run_args` without a name and without the labels the build sets, whatever their spelling."""
    words = [str(word) for word in run_args]
    kept: list[str] = []
    position = 0
    while position < len(words):
        owned = _owned_width(words, position)
        if owned:
            position += owned
        else:
            kept.append(words[position])
            position += 1
    return kept


def _owned_width(words: Sequence[str], position: int) -> int:
    """How many words from `position` are a name or a label the build owns; 0 when none are.

    A name is `--name <name>` or `--name=<name>`. A label is `--label <k=v>`, `-l <k=v>` or
    `--label=<k=v>`, and only a key the build sets counts.
    """
    word = words[position]
    if word == "--name":
        _require_value(words, position)
        return 2
    if word.startswith("--name="):
        return 1
    if word in ("--label", "-l"):
        _require_value(words, position)
        label, width = words[position + 1], 2
    elif word.startswith("--label="):
        label, width = word.removeprefix("--label="), 1
    else:
        return 0
    return width if label.partition("=")[0] in _OWNED_LABELS else 0


def _require_value(words: Sequence[str], position: int) -> None:
    if position + 1 >= len(words):
        raise OverrideConfigError(
            f"ERROR: `runArgs` ends with {words[position]}, which takes a value"
        )


def _bundled(
    configuration: Mapping[str, object],
    *,
    config_dir: str,
    bundles: Sequence[str],
    tool_ref: str | None,
) -> JsonObject:
    """What the bundles the profile lists set in the override, in place of what the base holds.

    That is the `features` of the core and the bundles, whose Python feature installs their pipx
    tools, and the `customizations` with their extensions and settings merged in.

    A config folder with no `bundles` folder is from before bundles, so its `configuration` holds
    every feature and customization and they are carried unchanged, which is right only for the
    selection that folder's container always had: the four bundles of release 1.0.0 (and gcloud and
    the Python tools, which `layout_record` has the container record). The absent folder is all
    that says so, which is why the features that folder holds are checked against
    `LEGACY_FEATURE_IDS`. Nothing is set for it.
    """
    core = _object_of(configuration, "features")
    folder = bundle_files.folder_of(Path(config_dir))
    if folder is None:
        if tuple(bundles) != LEGACY_BUNDLES:
            raise OverrideConfigError(_before_bundles_refusal(config_dir, bundles, tool_ref))
        _require_the_legacy_features(core, config_dir=config_dir, tool_ref=tool_ref)
        return {}
    try:
        selected = bundle_files.read_bundles(folder, bundles)
        features = bundle_merge.with_pipx_tools(
            bundle_merge.merged_features(core, selected), bundle_merge.pipx_tools(selected)
        )
        customizations = _customizations(configuration, selected)
    except bundle_files.BundleError as error:
        raise OverrideConfigError(f"ERROR: {error}") from error
    return {"features": features, **customizations}


def _customizations(
    configuration: Mapping[str, object], bundles: Sequence[bundle_files.Bundle]
) -> JsonObject:
    """The `customizations` of the container, or nothing when it has none.

    They are the base's, whose `vscode` extensions and settings have those of `bundles` merged in,
    and whatever else the base holds there is kept. A base with no customizations and bundles that
    add none gives none.

    Raises:
        OverrideConfigError: the base holds `customizations`, its `vscode`, the `extensions` or the
            `settings` there in a shape other than an object, an object, a list of strings and an
            object.
        bundle_files.BundleError: the core and a bundle, or two bundles, set a setting to different
            values.
    """
    customizations = _object_of(configuration, "customizations")
    vscode = _object_of(customizations, "vscode", "customizations.vscode")
    listed = _list_of(vscode, "extensions", "customizations.vscode.extensions")
    core_extensions = [entry for entry in listed if isinstance(entry, str)]
    if len(core_extensions) != len(listed):
        raise OverrideConfigError(
            "ERROR: `customizations.vscode.extensions` in the configuration holds an entry that "
            "is not a string"
        )
    core_settings = _object_of(vscode, "settings", "customizations.vscode.settings")
    extensions = bundle_merge.merged_extensions(core_extensions, bundles)
    settings = bundle_merge.merged_settings(core_settings, bundles)
    if extensions or "extensions" in vscode:
        vscode["extensions"] = extensions
    if settings or "settings" in vscode:
        vscode["settings"] = settings
    if vscode:
        customizations["vscode"] = vscode
    return {"customizations": customizations} if customizations else {}


def _subject_of(config_dir: str, tool_ref: str | None) -> str:
    return f"tool_ref {tool_ref!r}" if tool_ref else f"the container definition in {config_dir}"


def _before_bundles_refusal(config_dir: str, bundles: Sequence[str], tool_ref: str | None) -> str:
    return (
        f"ERROR: {_subject_of(config_dir, tool_ref)} predates bundles, so it builds its container "
        f"with {', '.join(LEGACY_BUNDLES)} whatever the profile selects, and this profile's "
        f"bundles are {', '.join(bundles) or 'none'}\n"
        'Set "bundles" to exactly those four, or leave it out, or move tool_ref to a release that '
        "has .devcontainer/bundles."
    )


def _require_the_legacy_features(
    core: Mapping[str, object], *, config_dir: str, tool_ref: str | None
) -> None:
    """A config with no `bundles` folder holds the features of the four bundles of release 1.0.0.

    The folder being absent is the only sign of the layout from before bundles, so a folder that
    lost its `bundles` and holds the core alone would build a container with none of the four and
    say nothing. The ids are `LEGACY_FEATURE_IDS`, which a test holds to the features block of
    release 1.0.0, so no second list of them exists here. A version tag is not compared: a release
    keeps the versions it shipped, and a later bump of the ones this checkout installs must not
    make that release refuse to build.

    Raises:
        OverrideConfigError: `core` lacks a feature of the four.
    """
    held = {bundle_merge.untagged(feature_id) for feature_id in core}
    missing = [feature_id for feature_id in LEGACY_FEATURE_IDS if feature_id not in held]
    if not missing:
        return
    raise OverrideConfigError(
        f"ERROR: {_subject_of(config_dir, tool_ref)} has no bundles folder, so it is read as one "
        f"from before bundles, whose devcontainer.json holds the features of "
        f"{', '.join(LEGACY_BUNDLES)}, and this one lacks: {', '.join(missing)}\n"
        "Restore the bundles folder, or hold those features in devcontainer.json"
        + (", or move tool_ref to a release that has .devcontainer/bundles." if tool_ref else ".")
    )


def _require_aws_for_ec2(engine: EngineEnvironment, bundles: Sequence[str]) -> None:
    if engine.kind != KIND_EC2 or AWS_BUNDLE in bundles:
        return
    raise OverrideConfigError(
        f"ERROR: an {KIND_EC2} engine needs the {AWS_BUNDLE} bundle, and this profile's bundles "
        f"are {', '.join(bundles) or 'none'}\n"
        "The container's postCreate reads the store of its configuration with the AWS CLI, so the "
        "bundle that installs it cannot be left out.\n"
        f'Add "{AWS_BUNDLE}" to "bundles" in the profile, or leave "bundles" out, which installs '
        f"{', '.join(DEFAULT_BUNDLES)}."
    )


def legacy_toggles(config_dir: str) -> dict[str, str]:
    """Both provider variables set to `0` when the config root has the legacy file, else none.

    `config_dir` is the `.devcontainer` folder the build reads, so the file is beside its
    `devcontainer.json`. Only a regular file counts, as the file does.
    """
    if not (Path(config_dir) / LEGACY_CONFIG_FILE).is_file():
        return {}
    return {name: LEGACY_TOGGLE_OFF for name in LEGACY_TOGGLES}


def layout_record(config_dir: str) -> dict[str, str]:
    """`LAYOUT_ENV` set to `LEGACY_LAYOUT` when the config folder is from before bundles, else none.

    Such a folder has no `bundles` folder, and the image it builds holds more than its bundles
    name, since release 1.0.0 and 1.0.1 gate nothing: gcloud and the Python tools are in every
    container. The record is how a check of what the container holds knows to expect that
    (`gd_kit.profile.bundles.LEGACY_LAYOUT_COMMANDS`); a layout with bundles records nothing.
    """
    if bundle_files.folder_of(Path(config_dir)) is not None:
        return {}
    return {LAYOUT_ENV: LEGACY_LAYOUT}


def build_override(
    configuration: Mapping[str, object],
    *,
    profile: str,
    profile_ref: str,
    bundles: Sequence[str],
    tool_ref: str | None,
    engine: EngineEnvironment,
    config_dir: str,
    workspaces_root: str,
) -> JsonObject:
    """The configuration that builds the container of `profile` on `engine`.

    `configuration` is the resolved config of `devcontainer read-configuration`. Everything in it
    that this function does not name is carried through unchanged, except what the bundles of the
    profile set (`_bundled`): `features`, which the override sets to the core it holds and the
    bundles, in `bundles`' order, and `customizations`, which gets their extensions and settings.
    That is the canonical order `Profile.bundles` has, and is what the container is told it was
    built with.

    Raises:
        OverrideConfigError: `configuration` holds a value of the wrong shape, `engine` needs a
            value it was not given or a bundle the profile leaves out, a bundle file cannot be
            used, or the config folder is from before bundles and the profile asks for others or
            the config lacks the features of the four.
    """
    _require_aws_for_ec2(engine, bundles)
    override: JsonObject = {
        key: value for key, value in configuration.items() if key != "configFilePath"
    }
    override.update(
        _bundled(configuration, config_dir=config_dir, bundles=bundles, tool_ref=tool_ref)
    )
    override["workspaceMount"] = (
        f"source={repo.workspace_volume(profile)},target={workspaces_root},type=volume"
    )
    override["workspaceFolder"] = repo.container_workspace(Path(config_dir), workspaces_root)
    override["updateRemoteUserUID"] = False
    override["containerEnv"] = {
        **_object_of(configuration, "containerEnv"),
        CLAUDE_CONFIG_DIR_VARIABLE: repo.CLAUDE_STATE_DIR,
        **legacy_toggles(config_dir),
        BUNDLES_ENV: ",".join(bundles),
        TOOL_REF_ENV: tool_ref or "",
        **layout_record(config_dir),
        **engine_patch(engine),
    }
    override["runArgs"] = [
        *_without_owned_arguments(_list_of(configuration, "runArgs")),
        "--name",
        repo.container_name(profile),
        *_label_arguments(
            (containers.PROJECT_LABEL, repo.PROJECT_NAME),
            (containers.PROFILE_LABEL, profile),
            (containers.PROFILE_REF_LABEL, profile_ref),
        ),
    ]
    override["mounts"] = [
        *_list_of(configuration, "mounts"),
        {
            "type": "volume",
            "source": repo.claude_volume(profile),
            "target": repo.CLAUDE_STATE_DIR,
        },
    ]
    build = _build_of(configuration, config_dir=config_dir, bundles=bundles)
    if build is not None:
        override["build"] = build
    return override


def _build_of(
    configuration: Mapping[str, object], *, config_dir: str, bundles: Sequence[str]
) -> JsonObject | None:
    """The `build` of the container with its Dockerfile and context made absolute, or None when
    the base builds no Dockerfile and so has nothing to change.

    A config folder that has bundles gates the steps of its Dockerfile by bundle, so its build is
    given the bundles of the profile as the build argument `GD_BUNDLES`, which the Dev Containers
    CLI hands to the image build, and the Dockerfile is checked to gate its steps as it must and to
    hold one for each bundle that claims a step (`dockerfile_steps`). The arguments the base holds
    are kept. A folder from before bundles has no gated step, so it is given no argument.

    Raises:
        OverrideConfigError: `build` or its `args` is not an object, the Dockerfile cannot be used
            for the bundles, or a bundle that claims a step has no Dockerfile to hold it in.
    """
    build = _object_of(configuration, "build")
    dockerfile = build.get("dockerfile")
    gated = bundle_files.folder_of(Path(config_dir)) is not None
    if gated:
        _require_the_steps(config_dir, dockerfile, bundles)
    if not dockerfile:
        return None
    if gated:
        build["args"] = {
            **_object_of(build, "args", "build.args"),
            dockerfile_steps.BUILD_ARG: ",".join(bundles),
        }
    build["dockerfile"] = f"{config_dir}/{dockerfile}"
    build["context"] = f"{config_dir}/{build['context']}" if build.get("context") else config_dir
    return build


def _require_the_steps(config_dir: str, dockerfile: object, bundles: Sequence[str]) -> None:
    """The Dockerfile of a config folder that has bundles gates its steps, and holds one for each
    bundle of `bundles` that claims a step; a build with no Dockerfile holds none, so it is
    refused for such a bundle."""
    try:
        if dockerfile:
            dockerfile_steps.require_steps(Path(config_dir) / str(dockerfile), bundles)
            return
    except dockerfile_steps.DockerfileError as error:
        raise OverrideConfigError(f"ERROR: {error}") from error
    needing = dockerfile_steps.claimed(bundles)
    if needing:
        raise OverrideConfigError(
            f"ERROR: the bundles {', '.join(needing)} install a tool in a step of the "
            f"Dockerfile, and the configuration in {config_dir} builds no Dockerfile\n"
            "Build from the Dockerfile of the config, or take those bundles out of the profile."
        )


def _label_arguments(*labels: tuple[str, str]) -> list[str]:
    return [word for key, value in labels for word in ("--label", f"{key}={value}")]


def render(override: Mapping[str, object]) -> str:
    """`override` as the JSON text the devcontainer CLI reads, ended by a newline."""
    return json.dumps(override, indent=2) + "\n"


def override_from(arguments: Sequence[str], standard_input: str) -> str:
    """The override for the `KEY=VALUE` `arguments` and what `read-configuration` printed.

    The profile file is read here: its bundles and `tool_ref` are what the container is told, and
    its bundles decide which of the config's bundle files are installed.

    Raises:
        OverrideConfigError: an argument cannot be used, the input is not a configuration, or an
            engine value is missing.
        gd_kit.profile.ProfileError: the profile file cannot be read or is not valid.
    """
    settings = parse_settings(arguments)
    profile = load_profile(settings.profile_file)
    configuration = configuration_of(standard_input)
    return render(
        build_override(
            configuration,
            profile=profile.name,
            profile_ref=settings.profile_ref,
            bundles=profile.bundles,
            tool_ref=profile.tool_ref,
            engine=settings.engine,
            config_dir=settings.config_dir,
            workspaces_root=settings.workspaces_root,
        )
    )
