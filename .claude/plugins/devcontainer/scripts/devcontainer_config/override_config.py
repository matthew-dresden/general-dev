"""The configuration a build hands `devcontainer up` in place of the repository's own.

Every engine builds the same way (decision D8), so every build runs `devcontainer up`
from one generated configuration. It starts from what `devcontainer read-configuration`
resolved from `.devcontainer/devcontainer.json`, which is static and valid on its own,
and adds what only a build for one profile knows:

- the workspace is the volume `general-dev-<profile>`, mounted at the workspaces root,
  and the workspace folder is `/workspaces/general-dev`, whatever the folder of the
  checkout is called;
- the mounts are the base's with any mount at the two VS Code targets replaced by the
  profile's own two volumes there, `vscode-server-general-dev-<profile>` over the
  server builds and `vscode-extensions-cache-general-dev-<profile>` over the cached
  extension packages, then the Claude volume, one mount per target, so the editor
  state of one profile is never another's and a clean of one profile leaves nothing
  of it behind;
- the container is named `general-dev-<profile>` and carries the labels
  `devcontainer.project`, `devcontainer.profile` and `devcontainer.profile.ref`, which
  every selecting target reads;
- the environment names where Claude keeps its state, `CLAUDE_CONFIG_DIR`, which is the
  mount point of the profile's `-claude` volume (decision D17), records the profile's
  bundles and `tool_ref` (under the names `gd_kit.profile.bundles` gives, which only a
  rebuild changes) and carries what the engine kind's postCreate bootstrap reads;
- the features are the core, which the base holds, and the bundles the profile lists,
  from the files of the `bundles` folder of the config. The Dev Containers CLI reads the
  override in place of `devcontainer.json`, it does not merge the two, so this replaces
  the base's `features` and a bundle left out is not installed. The pipx tools of the
  bundles are installed by the Python feature of the core, whose options the override
  sets, and the extensions and settings the bundles own are merged into the base's
  `customizations.vscode` (the rules are `bundle_merge`'s), with the ids of the
  profile's own `extensions` after them, each once. A config folder with no
  `bundles` folder is refused, naming the folder, since every build reads the bundle
  files of its config. An `ec2` engine needs the `aws` bundle, because the bootstrap
  that reads its store runs the AWS CLI;
- the `postAttachCommand` of a profile that declares one is the base's own value,
  whatever hooks it runs, then the profile's command, joined with `&&`: the steps the
  definition runs keep running first, and the profile's command runs only when they
  succeeded. A profile that declares none leaves the key as the base holds it. A base
  whose value is not one command line is refused, naming the key, when the profile
  declares a command;
- the labels a profile's editor declarations add are stamped on the container only
  when the profile declares them, `devcontainer.profile.extensions` and
  `devcontainer.profile.postAttachCommand`, so `docker inspect` answers what the
  profile declared and a rebuild after a field was removed stamps no label;
- a base that builds a Dockerfile is also given `image`, the name the build is tagged
  with, which `repo.image_name` composes from the profile and the ref: no folder
  enters it, so two clones of one commit build the same tag, and two profiles never
  share one, so a clean of one profile never removes the tag another container was
  built from. The `devcontainer.profile.ref` label stays where the ref is read from,
  and the tag agrees with it. A base that builds no Dockerfile keeps its own `image`;
- the Dockerfile and its context are made absolute, since the override is read from a
  temporary file and not from the folder the paths in the base are relative to. The
  bundles of the profile are also passed to the image build as the build argument
  `GD_BUNDLES`, which gates the steps of the Dockerfile that install the tools of the
  bundles no feature installs (`dockerfile_steps`), so a bundle left out has none of its
  tools, and a Dockerfile that does not gate them as it must is refused;
- `updateRemoteUserUID` is false, so the container user keeps the uid its image gives it
  on every host. The build hands the workspace and the Claude volume to that uid, and
  they are named volumes and not binds of the host's files; the Dev Containers CLI on a
  Linux host would otherwise change the user's uid to the host user's and leave the user
  with files it does not own.

The command is `python3 -m devcontainer_config.cli profile-override KEY=VALUE...` with
`devcontainer read-configuration`'s output on standard input and the override on
standard output. That output echoes `devcontainer.json`, so it is refused, in one error,
when it nests past the limit of `gd_kit.nesting`, as any file an operator owns is. The
settings are `PROFILE_FILE`, `PROFILE_REF`, `ENGINE_KIND`, `CONFIG_DIR` and
`CONTAINER_WORKSPACES_ROOT`, and the values an engine kind's patch is made from, named
as the container's own environment names them. `CONTAINER_WORKSPACES_ROOT` is one
absolute path with no comma, quote or control character, because it is written into the
workspace mount. Nothing here reads a value: a profile holds names only, and the
environment of an engine holds the names of its stores.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from gd_kit.nesting import TooDeepError, parse_json
from gd_kit.profile import load_profile
from gd_kit.profile.bundles import (
    BUNDLE_COMMANDS,
    BUNDLES_ENV,
    DEFAULT_BUNDLES,
    TOOL_REF_ENV,
)

from devcontainer_config import bundle_merge, containers, dockerfile_steps, repo
from devcontainer_config import bundles as bundle_files
from devcontainer_config.tool_ref import FLOOR

JsonObject = dict[str, object]

# The engine kinds a build is for: the engine of this machine, and the four kinds of
# remote engine `rd_engine_kind` names (an EC2 instance is `ec2`, the default of that
# predicate).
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

# What each kind adds to the container's environment: the entries it always has, and the
# values it needs from the caller, which go in under the names they are given by. An ssh
# engine has no store, and gets the prefix empty, as it always has: its seed volume
# carries the files a store would.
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

# The settings the command takes. The first five are required, and an engine's values
# are optional beyond what its kind needs.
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

# The key of the base configuration that holds the steps the definition runs at
# attach. A profile that declares a command of its own is composed after them, read
# from here and never restated.
POST_ATTACH_COMMAND = "postAttachCommand"

# What the container records of its profile's selection, which only a rebuild changes,
# is `BUNDLES_ENV` and `TOOL_REF_ENV`. Both are set on every build, empty when there is
# nothing to say (no bundles, no `tool_ref`), so a container that has the variable empty
# differs from one built before the record, which has no variable.

# The bundle that puts the AWS CLI on the path, found by the command and not by its
# name, which is gd-kit's to say. An `ec2` engine's bootstrap reads its store with
# `aws`, so a profile on that engine cannot leave it out.
(AWS_BUNDLE,) = [
    name for name, commands in BUNDLE_COMMANDS.items() if "aws" in commands
]

# What a workspaces root cannot hold, each with its name for the message. The root is
# written into `target=<root>` in a `--mount` string and into the workspace folder, and
# docker reads that string as comma separated fields in which a quote opens a quoted
# field, so either one in the value would add or change an option the build never set.
_MOUNT_SEPARATORS: Mapping[str, str] = {",": "comma", '"': "quote"}

# The labels the build owns, which it replaces in what the base carries in `runArgs`.
_OWNED_LABELS = frozenset(
    {
        containers.PROJECT_LABEL,
        containers.PROFILE_LABEL,
        containers.PROFILE_REF_LABEL,
        containers.PROFILE_EXTENSIONS_LABEL,
        containers.PROFILE_COMMAND_LABEL,
    }
)

_READ_CONFIGURATION = "devcontainer read-configuration --workspace-folder <checkout>"

# What the refusal of a text nested past the limit calls it.
_READ_CONFIGURATION_NAME = "what `devcontainer read-configuration` printed"


class OverrideConfigError(RuntimeError):
    """The override cannot be made. The message says what is wrong and how to fix it."""


@dataclass(frozen=True)
class EngineEnvironment:
    """The engine a build is for: its kind, and the values the kind's patch is made
    from."""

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
    """The `Settings` that `KEY=VALUE` arguments say, or the failure that lists every
    problem.

    Raises:
        OverrideConfigError: an argument is not `KEY=VALUE`, names no setting or names
            one twice, a required setting is missing or empty, or the engine kind is not
            one of the kinds.
    """
    given: dict[str, str] = {}
    problems: list[str] = []
    known = (*_REQUIRED, *_ENGINE_VALUES)
    for argument in arguments:
        key, separator, value = argument.partition("=")
        if not separator:
            problems.append(f"{argument!r} is not KEY=VALUE")
        elif key not in known:
            problems.append(
                f"{key} is not a setting; the settings are {', '.join(known)}"
            )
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
    """What is wrong with the value of `CONTAINER_WORKSPACES_ROOT`, which is one
    absolute path.

    A value that is not given or is empty is reported as a missing setting and not here.
    The value is the user's own environment, so it is checked where it is read: a
    relative path names no mount target, and a comma, a quote or a control character
    would change the mount option it is written into.
    """
    if not value:
        return []
    shown = f"{WORKSPACES_ROOT}={value!r}"
    problems = [
        f"{shown} holds a {name}, which would add or change a mount option; use a path "
        "without it"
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

    The command echoes what `devcontainer.json` holds, and the override carries the keys
    it does not name through unchanged, so the text is held to the nesting limit of a
    file an operator owns. A dump of the override gives up on a document far shallower
    than a parser reads.

    Raises:
        OverrideConfigError: the text is not JSON, is nested past the limit, or is not
            an object that holds an object under `configuration`.
    """
    refusal = OverrideConfigError(
        "ERROR: standard input is not what `devcontainer read-configuration` prints\n"
        "It is a JSON object that holds the resolved config as an object under "
        "`configuration`.\n"
        f"Pipe it in: {_READ_CONFIGURATION} | python3 -m devcontainer_config.cli "
        "profile-override"
    )
    try:
        document = parse_json(read_configuration_output, _READ_CONFIGURATION_NAME)
    except json.JSONDecodeError as error:
        raise refusal from error
    except TooDeepError as error:
        raise OverrideConfigError(
            f"ERROR: {error}\nFlatten the config in devcontainer.json, then retry."
        ) from error
    configuration = (
        document.get("configuration") if isinstance(document, dict) else None
    )
    if not isinstance(configuration, dict):
        raise refusal
    return {str(key): value for key, value in configuration.items()}


def _object_of(
    configuration: Mapping[str, object], key: str, field: str | None = None
) -> JsonObject:
    """The object `configuration` holds under `key`, which is empty when it holds none.

    `field` is the name the refusal gives the key when it is nested, as
    `customizations.vscode`.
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
        OverrideConfigError: the kind is not one of the kinds, or a value it needs is
            empty.
    """
    if engine.kind not in _ENGINE_PATCHES:
        raise OverrideConfigError(
            f"ERROR: {ENGINE_KIND}={engine.kind} is not a kind; the kinds are "
            f"{_kinds()}"
        )
    fixed, needed = _ENGINE_PATCHES[engine.kind]
    missing = [name for name in needed if not engine.values.get(name)]
    if missing:
        raise OverrideConfigError(
            f"ERROR: an {engine.kind} engine needs {', '.join(missing)}, "
            "which is empty\n"
            "The container's postCreate reads it to find the store its configuration "
            "is in. It comes from the engine's resolved address block; an azure or gcp "
            "engine's is in the record that `make instance-deploy INSTANCE=<name>` "
            "writes.\n"
            "What is configured:  make list-instances"
        )
    return {**fixed, **{name: engine.values[name] for name in needed}}


def _without_owned_arguments(run_args: Sequence[object]) -> list[str]:
    """`run_args` without a name and without the labels the build sets, whatever their
    spelling."""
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
    """How many words from `position` are a name or a label the build owns; 0 when none
    are.

    A name is `--name <name>` or `--name=<name>`. A label is `--label <k=v>`, `-l <k=v>`
    or `--label=<k=v>`, and only a key the build sets counts.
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


# The mount targets the override owns: the base's entry at either is replaced, since
# the volumes that go there are the profile's own (issue #108), and a base that still
# declares the shared pair there, as the export of a `tool_ref` pinned before them
# does, must not keep it.
_OWNED_MOUNT_TARGETS = (repo.VSCODE_SERVER_DIR, repo.VSCODE_EXTENSIONS_CACHE_DIR)


def _mount_target(entry: object) -> object:
    """The target a mount entry names, or None when it names none the rule can read.

    The resolved config carries the object form the repository's file holds and the
    string form a mount written as one line holds, which it passes through as it is:
    an object's target is its `target`, and a string's is its `target=` field.
    """
    if isinstance(entry, str):
        fields = dict(
            field.partition("=")[::2] for field in entry.split(",") if "=" in field
        )
        return fields.get("target")
    if isinstance(entry, dict):
        return entry.get("target")
    return None


def _base_mounts_without_owned_targets(mounts: Sequence[object]) -> list[object]:
    """The base's mounts, without any whose target is one the override owns.

    Raises:
        OverrideConfigError: an entry names a target that is there and is not a
            string. Whether it names an owned target cannot be decided, and the Dev
            Containers CLI's own rule for what it cannot pair is silence, so the
            command refuses instead of passing it on.
    """
    kept: list[object] = []
    for entry in mounts:
        target = _mount_target(entry)
        if target is not None and not isinstance(target, str):
            raise OverrideConfigError(
                "ERROR: a mount of the configuration names a target that is not a "
                f"string: {target!r}\n"
                "The override mounts the profile's own volumes over "
                f"{repo.VSCODE_SERVER_DIR} and {repo.VSCODE_EXTENSIONS_CACHE_DIR}, so "
                "every mount's target is read to replace the ones the base declares "
                "there, and this one cannot be read."
            )
        if isinstance(target, str) and target in _OWNED_MOUNT_TARGETS:
            continue
        kept.append(entry)
    return kept


def _require_distinct_mount_targets(mounts: Sequence[object]) -> None:
    """Every mount of the override names a target no other names.

    The Dev Containers CLI resolves two mounts of one target to the last of them and
    says nothing, so a duplicate would quietly drop a volume the configuration names.

    Raises:
        OverrideConfigError: two mounts name one target, naming it.
    """
    seen: set[str] = set()
    for entry in mounts:
        target = _mount_target(entry)
        if not isinstance(target, str):
            continue
        if target in seen:
            raise OverrideConfigError(
                f"ERROR: two mounts name the target {target}\n"
                "The Dev Containers CLI would mount the last of the two and say "
                "nothing, so one of the volumes named here would silently not be "
                "mounted. Leave one of them out of the configuration."
            )
        seen.add(target)


def _bundled(
    configuration: Mapping[str, object],
    *,
    config_dir: str,
    bundles: Sequence[str],
    tool_ref: str | None,
    extensions: Sequence[str],
) -> JsonObject:
    """What the bundles the profile lists set in the override, in place of what the base
    holds.

    That is the `features` of the core and the bundles, whose Python feature installs
    their pipx tools, and the `customizations` with their extensions and settings merged
    in and the profile's own ids after them.

    Raises:
        OverrideConfigError: `config_dir` has no `bundles` folder, its `bundles` folder
            is a path the disk refuses to look up, a bundle file cannot be used, or the
            base and a bundle cannot be merged.
    """
    core = _object_of(configuration, "features")
    try:
        folder = bundle_files.folder_of(Path(config_dir))
        if folder is None:
            raise OverrideConfigError(_no_bundles_folder(config_dir, tool_ref))
        selected = bundle_files.read_bundles(folder, bundles)
        features = bundle_merge.with_pipx_tools(
            bundle_merge.merged_features(core, selected),
            bundle_merge.pipx_tools(selected),
        )
        customizations = _customizations(configuration, selected, extensions)
    except bundle_files.BundleError as error:
        raise OverrideConfigError(f"ERROR: {error}") from error
    return {"features": features, **customizations}


def _customizations(
    configuration: Mapping[str, object],
    bundles: Sequence[bundle_files.Bundle],
    extensions: Sequence[str],
) -> JsonObject:
    """The `customizations` of the container, or nothing when it has none.

    They are the base's, whose `vscode` extensions and settings have those of `bundles`
    merged in and the ids of the profile's own `extensions` after them, and whatever
    else the base holds there is kept. A base with no customizations and bundles that
    add none gives none.

    Raises:
        OverrideConfigError: the base holds `customizations`, its `vscode`, the
            `extensions` or the `settings` there in a shape other than an object, an
            object, a list of strings and an object.
        bundle_files.BundleError: the core and a bundle, or two bundles, set a setting
            to different values.
    """
    customizations = _object_of(configuration, "customizations")
    vscode = _object_of(customizations, "vscode", "customizations.vscode")
    listed = _list_of(vscode, "extensions", "customizations.vscode.extensions")
    core_extensions = [entry for entry in listed if isinstance(entry, str)]
    if len(core_extensions) != len(listed):
        raise OverrideConfigError(
            "ERROR: `customizations.vscode.extensions` in the configuration holds an "
            "entry that "
            "is not a string"
        )
    core_settings = _object_of(vscode, "settings", "customizations.vscode.settings")
    extensions = bundle_merge.merged_extensions(core_extensions, bundles, extensions)
    settings = bundle_merge.merged_settings(core_settings, bundles)
    if extensions or "extensions" in vscode:
        vscode["extensions"] = extensions
    if settings or "settings" in vscode:
        vscode["settings"] = settings
    if vscode:
        customizations["vscode"] = vscode
    return {"customizations": customizations} if customizations else {}


def _no_bundles_folder(config_dir: str, tool_ref: str | None) -> str:
    """The refusal of a config with no `bundles` folder, worded by whether the profile
    pins a ref.

    A profile that pins nothing builds from a checkout, which must hold the bundle files
    and names no `tool_ref`. A profile that pins one is told the ref it pinned and what
    a ref must be: the floor, a release after it, or a branch or commit that contains
    it.
    """
    if tool_ref:
        needs = (
            f"this profile's tool_ref is '{tool_ref}', and a tool_ref must be {FLOOR}, "
            f"a later release, or a branch or commit that contains {FLOOR}"
        )
    else:
        needs = (
            f"a checkout must hold .devcontainer/bundles, which {FLOOR} and later "
            "releases do"
        )
    return (
        f"ERROR: the config folder {config_dir} has no bundles folder\n"
        "Every build reads the bundle files of its config, so a config without them "
        "cannot be "
        f"built: {needs}."
    )


def _require_aws_for_ec2(engine: EngineEnvironment, bundles: Sequence[str]) -> None:
    if engine.kind != KIND_EC2 or AWS_BUNDLE in bundles:
        return
    raise OverrideConfigError(
        f"ERROR: an {KIND_EC2} engine needs the {AWS_BUNDLE} bundle, and this "
        "profile's bundles "
        f"are {', '.join(bundles) or 'none'}\n"
        "The container's postCreate reads the store of its configuration with the AWS "
        "CLI, so the bundle that installs it cannot be left out.\n"
        f'Add "{AWS_BUNDLE}" to "bundles" in the profile, or leave "bundles" out, '
        "which installs "
        f"{', '.join(DEFAULT_BUNDLES)}."
    )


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
    extensions: Sequence[str],
    post_attach_command: str | None,
) -> JsonObject:
    """The configuration that builds the container of `profile` on `engine`.

    `configuration` is the resolved config of `devcontainer read-configuration`.
    Everything in it that this function does not name is carried through unchanged,
    except what the bundles of the profile set (`_bundled`): `features`, which the
    override sets to the core it holds and the bundles, in `bundles`' order, and
    `customizations`, which gets their extensions and settings and the profile's own
    ids after them. That is the canonical order `Profile.bundles` has, and is what the
    container is told it was built with. `extensions` and `post_attach_command` are
    what the profile declared for the editor, empty and None when it declared none: a
    declared command is composed after the base's own `postAttachCommand`, and a
    declared field is stamped on the container as a label.

    A base whose configuration builds a Dockerfile is also given the name the build is
    tagged with, `repo.image_name` of the profile and the ref, so the tag carries no
    folder and no two profiles share one. A base that builds no Dockerfile keeps its
    own `image`, carried through as it is.

    The `mounts` are the base's, with any mount at one of the two VS Code targets
    (`repo.VSCODE_SERVER_DIR` and `repo.VSCODE_EXTENSIONS_CACHE_DIR`) replaced by the
    profile's own two volumes there, then the Claude volume: one mount per target,
    since two of one target would be resolved by the Dev Containers CLI to the last
    of them in silence, and a base that still declares the shared pair, as the export
    of a `tool_ref` pinned before per-profile volumes does, must not keep it.

    Raises:
        OverrideConfigError: `configuration` holds a value of the wrong shape, `engine`
            needs a value it was not given or a bundle the profile leaves out, a bundle
            file cannot be used, or the config folder has no `bundles` folder.
    """
    _require_aws_for_ec2(engine, bundles)
    override: JsonObject = {
        key: value for key, value in configuration.items() if key != "configFilePath"
    }
    override.update(
        _bundled(
            configuration,
            config_dir=config_dir,
            bundles=bundles,
            tool_ref=tool_ref,
            extensions=extensions,
        )
    )
    command = _post_attach_command(configuration, post_attach_command)
    if command is not None:
        override[POST_ATTACH_COMMAND] = command
    override["workspaceMount"] = (
        f"source={repo.workspace_volume(profile)},target={workspaces_root},type=volume"
    )
    override["workspaceFolder"] = repo.container_workspace(
        Path(config_dir), workspaces_root
    )
    override["updateRemoteUserUID"] = False
    override["containerEnv"] = {
        **_object_of(configuration, "containerEnv"),
        CLAUDE_CONFIG_DIR_VARIABLE: repo.CLAUDE_STATE_DIR,
        BUNDLES_ENV: ",".join(bundles),
        TOOL_REF_ENV: tool_ref or "",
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
            *_editor_labels(extensions, post_attach_command),
        ),
    ]
    mounts: list[object] = [
        *_base_mounts_without_owned_targets(_list_of(configuration, "mounts")),
        {
            "type": "volume",
            "source": repo.claude_volume(profile),
            "target": repo.CLAUDE_STATE_DIR,
        },
        {
            "type": "volume",
            "source": repo.vscode_server_volume(profile),
            "target": repo.VSCODE_SERVER_DIR,
        },
        {
            "type": "volume",
            "source": repo.vscode_extensions_volume(profile),
            "target": repo.VSCODE_EXTENSIONS_CACHE_DIR,
        },
    ]
    _require_distinct_mount_targets(mounts)
    override["mounts"] = mounts
    build = _build_of(configuration, config_dir=config_dir, bundles=bundles)
    if build is not None:
        override["build"] = build
        override["image"] = repo.image_name(profile, profile_ref)
    return override


def _post_attach_command(
    configuration: Mapping[str, object], declared: str | None
) -> str | None:
    """The `postAttachCommand` of the override, or None for one the base already holds
    as it is.

    A profile that declares a command runs it after the steps the definition runs,
    which are read from the base's own value: the two are joined with `&&`, so the
    definition's hooks run first and the profile's command runs only when they
    succeeded. A base that holds none gives the profile's command alone, and one that
    holds something else there is refused, since two commands cannot run in a row if
    one of them is not a command.

    Raises:
        OverrideConfigError: the base holds `postAttachCommand` in a shape that is not
            one command line, and the profile declares one.
    """
    if declared is None:
        return None
    held = configuration.get(POST_ATTACH_COMMAND)
    if held is None:
        return declared
    if not isinstance(held, str):
        raise OverrideConfigError(
            f"ERROR: `{POST_ATTACH_COMMAND}` in the configuration is not one command "
            "line\n"
            "The command the profile declares runs after what the configuration "
            "holds, so both are one command line each."
        )
    return f"{held} && {declared}"


def _editor_labels(
    extensions: Sequence[str], post_attach_command: str | None
) -> tuple[tuple[str, str], ...]:
    """The labels that carry what the profile declared, each only when it declares it.

    A profile that declares neither adds none, so its container is labeled as it
    always was, and one whose field is gone is not labeled again.
    """
    labels: list[tuple[str, str]] = []
    if extensions:
        labels.append((containers.PROFILE_EXTENSIONS_LABEL, ",".join(extensions)))
    if post_attach_command is not None:
        labels.append((containers.PROFILE_COMMAND_LABEL, post_attach_command))
    return tuple(labels)


def _build_of(
    configuration: Mapping[str, object], *, config_dir: str, bundles: Sequence[str]
) -> JsonObject | None:
    """The `build` of the container with its Dockerfile and context made absolute, or
    None when the base builds no Dockerfile and so has nothing to change.

    A config folder gates the steps of its Dockerfile by bundle, so its build is given
    the bundles of the profile as the build argument `GD_BUNDLES`, which the Dev
    Containers CLI hands to the image build, and the Dockerfile is checked to gate its
    steps as it must and to hold one for each bundle that claims a step
    (`dockerfile_steps`). The arguments the base holds are kept.

    Raises:
        OverrideConfigError: `build` or its `args` is not an object, the Dockerfile
            cannot be used for the bundles, or a bundle that claims a step has no
            Dockerfile to hold it in.
    """
    build = _object_of(configuration, "build")
    dockerfile = build.get("dockerfile")
    _require_the_steps(config_dir, dockerfile, bundles)
    if not dockerfile:
        return None
    build["args"] = {
        **_object_of(build, "args", "build.args"),
        dockerfile_steps.BUILD_ARG: ",".join(bundles),
    }
    build["dockerfile"] = f"{config_dir}/{dockerfile}"
    build["context"] = (
        f"{config_dir}/{build['context']}" if build.get("context") else config_dir
    )
    return build


def _require_the_steps(
    config_dir: str, dockerfile: object, bundles: Sequence[str]
) -> None:
    """The Dockerfile of a config folder gates its steps, and holds one for each bundle
    of `bundles` that claims a step; a build with no Dockerfile holds none, so it is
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
            "Build from the Dockerfile of the config, or take those bundles out of the "
            "profile."
        )


def _label_arguments(*labels: tuple[str, str]) -> list[str]:
    return [word for key, value in labels for word in ("--label", f"{key}={value}")]


def render(override: Mapping[str, object]) -> str:
    """`override` as the JSON text the devcontainer CLI reads, ended by a newline."""
    return json.dumps(override, indent=2) + "\n"


def override_from(arguments: Sequence[str], standard_input: str) -> str:
    """The override for the `KEY=VALUE` `arguments` and what `read-configuration`
    printed.

    The profile file is read here: its bundles and `tool_ref` are what the container is
    told, its bundles decide which of the config's bundle files are installed, and its
    `extensions` and `postAttachCommand` are what the editor of the container gets.

    Raises:
        OverrideConfigError: an argument cannot be used, the input is not a
            configuration, or an engine value is missing.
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
            extensions=profile.extensions,
            post_attach_command=profile.post_attach_command,
        )
    )
