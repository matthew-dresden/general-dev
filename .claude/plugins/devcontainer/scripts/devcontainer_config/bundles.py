"""The bundle files of a container definition: what each optional bundle installs and
owns.

A container has the core, what `.devcontainer/devcontainer.json` holds, and the bundles
its profile lists on top of it. A bundle is a named set of related tools together with
the VS Code extensions and settings that exist only because of them, and each is a file
of its own, `.devcontainer/bundles/<name>.json`, that holds up to three keys and nothing
else:

- `features`: the features that install its tools, as `{"<feature id>": {<options>}}`;
- `pipx`: the pipx tools it adds, as a list of package names, never a version, which the
  Python feature of the core installs;
- `customizations.vscode`: the `extensions` it owns, where an entry that starts with `-`
  excludes an extension, and the `settings` that exist only because of its tools.

A bundle whose only tool a Dockerfile step installs has nothing to say in its file, so
`{}` is a bundle file. A key that is there holds something: an empty list or object is
refused, because the file says what the bundle holds and not what it leaves out.

This module reads those files into `Bundle` values. The rules that merge them into the
core are in `devcontainer_config.bundle_merge`, the names of the bundles belong to
`gd_kit.profile.bundles`, and what a profile's selection does to a build is
`override_config`'s.

`folder_of` finds that folder in a config by its name and not by the name of a release,
because the name of a tag is no proof of what it holds, and a build refuses a config
that has none.

A refusal is a `BundleError` that names the file at fault, or the name that is not a
bundle's. Only the files of the bundles a profile lists are read, so a file of a bundle
it does not list cannot stop its build.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from gd_kit import pathlook
from gd_kit.nesting import TooDeepError, parse_json
from gd_kit.profile.bundles import BUNDLES

FOLDER_NAME = "bundles"
FEATURES_KEY = "features"
PIPX_KEY = "pipx"
CUSTOMIZATIONS_KEY = "customizations"
VSCODE_KEY = "vscode"
EXTENSIONS_KEY = "extensions"
SETTINGS_KEY = "settings"

# An extension id behind this prefix is excluded: the editor does not install it, though
# a feature asks for it.
EXCLUSION_PREFIX = "-"

_KEYS = (FEATURES_KEY, PIPX_KEY, CUSTOMIZATIONS_KEY)
_VSCODE_KEYS = (EXTENSIONS_KEY, SETTINGS_KEY)

# A pipx tool is a package name and nothing more: no version, extras, comma or space.
# The Python feature installs each name as it is.
_PACKAGE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class BundleError(RuntimeError):
    """A bundle file cannot be used. The message names the file and says what is wrong
    with it."""


@dataclass(frozen=True)
class Bundle:
    """What one bundle file holds, checked. An absent key is an empty part."""

    name: str
    path: Path
    features: Mapping[str, object]
    pipx: tuple[str, ...]
    extensions: tuple[str, ...]
    settings: Mapping[str, object]


def folder_of(config_dir: Path) -> Path | None:
    """The folder of bundle files in `config_dir`, or None when it has none.

    Raises:
        BundleError: the path of the folder is one the disk refuses to look up (a
            folder this user may not search, a name too long). A config that cannot be
            looked up is not a config that has no folder of bundles.
    """
    folder = config_dir / FOLDER_NAME
    try:
        return folder if pathlook.is_dir(folder) else None
    except OSError as error:
        raise BundleError(
            f"the bundles folder {folder} cannot be looked up: {error.strerror}"
        ) from error


def read_bundles(folder: Path, names: Sequence[str]) -> list[Bundle]:
    """The bundles `names` lists, read from `<folder>/<name>.json`, in the order of
    `names`.

    A name is the name of a bundle (`gd_kit.profile.bundles.BUNDLES`) and nothing else,
    since it is a path below `folder` and, in the record of a build, one entry of a list
    joined by commas.

    Raises:
        BundleError: a name is not the name of a bundle, a file is missing or cannot be
            read, is not JSON or is nested too deeply, or holds a key, a feature, a
            tool, an extension or a setting that the format does not allow.
    """
    for name in names:
        if name not in BUNDLES:
            raise BundleError(
                f"{name!r} is not the name of a bundle\nThe bundles are "
                f"{_listed(BUNDLES)}."
            )
    return [_read(folder / f"{name}.json", name) for name in names]


def _read(path: Path, name: str) -> Bundle:
    document = _document_of(path)
    unknown = [key for key in document if key not in _KEYS]
    if unknown:
        raise BundleError(
            f"the bundle file {path} holds the key {unknown[0]!r}\n"
            f"It holds {_listed(_KEYS)} and nothing else."
        )
    vscode = _vscode_of(path, document.get(CUSTOMIZATIONS_KEY))
    return Bundle(
        name=name,
        path=path,
        features=_features_of(path, document.get(FEATURES_KEY)),
        pipx=_pipx_of(path, document.get(PIPX_KEY)),
        extensions=_extensions_of(path, vscode.get(EXTENSIONS_KEY)),
        settings=_settings_of(path, vscode.get(SETTINGS_KEY)),
    )


def _document_of(path: Path) -> dict[str, object]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise BundleError(
            f"the bundle file {path} does not exist\n"
            "A profile lists a bundle by the name of a file in the bundles folder of "
            "the config."
        ) from error
    except UnicodeDecodeError as error:
        raise BundleError(f"the bundle file {path} is not UTF-8 text") from error
    except OSError as error:
        raise BundleError(
            f"the bundle file {path} cannot be read: {error.strerror}"
        ) from error
    try:
        document = parse_json(text, f"the bundle file {path}")
    except json.JSONDecodeError as error:
        raise BundleError(f"the bundle file {path} is not JSON: {error}") from error
    except TooDeepError as error:
        raise BundleError(str(error)) from error
    if not isinstance(document, dict):
        raise BundleError(f"the bundle file {path} is not a JSON object")
    return {str(key): value for key, value in document.items()}


def _listed(names: Sequence[str]) -> str:
    return ", ".join(f"`{name}`" for name in names)


def _held(path: Path, where: str, value: object) -> dict[str, object]:
    """The JSON object `value` is, which has something in it, as the part of the file at
    `where`."""
    if not isinstance(value, dict) or not value:
        raise BundleError(
            f"the bundle file {path} holds `{where}` that is not a JSON object with "
            "something in "
            "it\nLeave the key out when there is nothing to put in it."
        )
    return {str(key): item for key, item in value.items()}


def _vscode_of(path: Path, customizations: object) -> dict[str, object]:
    """The `customizations.vscode` object of the file, which is empty when the file has
    none."""
    if customizations is None:
        return {}
    held = _held(path, CUSTOMIZATIONS_KEY, customizations)
    for key in held:
        if key != VSCODE_KEY:
            raise BundleError(
                f"the bundle file {path} holds the customization {key!r}\n"
                f"It holds {_listed([VSCODE_KEY])} and nothing else."
            )
    where = f"{CUSTOMIZATIONS_KEY}.{VSCODE_KEY}"
    vscode = _held(path, where, held[VSCODE_KEY])
    for key in vscode:
        if key not in _VSCODE_KEYS:
            raise BundleError(
                f"the bundle file {path} holds the key {key!r} in `{where}`\n"
                f"It holds {_listed(_VSCODE_KEYS)} and nothing else."
            )
    return vscode


def _features_of(path: Path, value: object) -> dict[str, object]:
    if value is None:
        return {}
    features = _held(path, FEATURES_KEY, value)
    for feature_id, options in features.items():
        if not isinstance(options, dict):
            raise BundleError(
                f"the bundle file {path} gives the feature {feature_id} options that "
                "are not a JSON object\nWrite {} for a feature that takes none."
            )
    return features


def _pipx_of(path: Path, value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not value:
        raise BundleError(
            f"the bundle file {path} holds `{PIPX_KEY}` that is not a list of package "
            "names\n"
            "Leave the key out when the bundle adds no pipx tool."
        )
    tools: list[str] = []
    for tool in value:
        if not isinstance(tool, str) or not _PACKAGE_NAME.fullmatch(tool):
            raise BundleError(
                f"the bundle file {path} lists the pipx tool {tool!r}, which is not a "
                "package name\nA tool is its name alone, such as ruff, with no "
                "version, extras, comma or space: the Python feature installs it by "
                "that name."
            )
        if tool in tools:
            raise BundleError(
                f"the bundle file {path} lists the pipx tool {tool!r} twice"
            )
        tools.append(tool)
    return tuple(tools)


def _extensions_of(path: Path, value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    where = f"{CUSTOMIZATIONS_KEY}.{VSCODE_KEY}.{EXTENSIONS_KEY}"
    if not isinstance(value, list) or not value:
        raise BundleError(
            f"the bundle file {path} holds `{where}` that is not a list of extension "
            "ids\n"
            "Leave the key out when the bundle owns no extension."
        )
    entries: list[str] = []
    for entry in value:
        if (
            not isinstance(entry, str)
            or entry.removeprefix(EXCLUSION_PREFIX).strip() == ""
        ):
            raise BundleError(
                f"the bundle file {path} lists {entry!r} in `{where}`, which is not an "
                "extension id\nAn entry is an id such as publisher.name, or an id "
                f"behind `{EXCLUSION_PREFIX}` to exclude it."
            )
        if entry in entries:
            raise BundleError(
                f"the bundle file {path} lists {entry!r} twice in `{where}`"
            )
        entries.append(entry)
    return tuple(entries)


def _settings_of(path: Path, value: object) -> dict[str, object]:
    if value is None:
        return {}
    where = f"{CUSTOMIZATIONS_KEY}.{VSCODE_KEY}.{SETTINGS_KEY}"
    settings = _held(path, where, value)
    if "" in settings:
        raise BundleError(
            f"the bundle file {path} holds a setting with no name in `{where}`"
        )
    return settings
