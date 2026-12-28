"""The rules that merge the bundles a profile lists into what the core of a container
holds.

`devcontainer_config.bundles` reads the bundle files, and this module says what the
container holds once the bundles are on top of the core. The bundles are given in the
canonical order of `gd_kit.profile.bundles`, which is the order every list here is built
in:

- the features are the core's and then each bundle's, and a feature belongs to one place
  whatever tag its id carries;
- the pipx tools are the sorted union of the `pipx` lists of the bundles, and the Python
  feature of the core installs them: its `toolsToInstall` is that union and its
  `installTools` is `"true"` when the union is not empty and `"false"` when it is;
- the extensions are the core's list and then each bundle's, then the profile's own,
  each once. An entry that starts with `-` excludes an extension, and it is dropped
  when the core, a selected bundle or the profile lists that extension positively, so
  a bundle can claim an extension the core excludes by default and the profile is the
  last word. Ids are compared without regard to case, as the editor does;
- the settings are merged key by key. A key two sources set to different values is
  refused naming both sources and the key, and equal values collapse. Values are equal
  when their JSON is, so `true` and `1` are different.

None of these changes what the caller holds: each returns a new value.

Every refusal is a `devcontainer_config.bundles.BundleError`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from devcontainer_config.bundles import EXCLUSION_PREFIX, Bundle, BundleError

# The feature that installs the pipx tools of the bundles, by its id without a tag.
PYTHON_FEATURE = "ghcr.io/devcontainers/features/python"

# The options of that feature that say which tools it installs.
INSTALL_TOOLS_OPTION = "installTools"
TOOLS_TO_INSTALL_OPTION = "toolsToInstall"

_THE_CORE = "the core"


def untagged(feature_id: str) -> str:
    """`feature_id` without its version tag or digest, which is what follows the last
    `/`'s `:` or `@`: a registry can have a port, and the part before the last `/` is
    not a tag."""
    return re.sub(r"[:@][^/]*$", "", feature_id)


# ---------------------------------------------------------------------------
# the features and the pipx tools
# ---------------------------------------------------------------------------


def merged_features(
    core: Mapping[str, object], bundles: Sequence[Bundle]
) -> dict[str, object]:
    """`core` and then the features of each of `bundles`, in that order.

    A feature belongs to the core or to one bundle, and the tag of its id says which
    release of it installs and not which feature it is, so one that is in two places is
    refused whatever tag each id carries, rather than left to the later of the two.

    Raises:
        BundleError: a bundle lists a feature the core or an earlier bundle already
            installs.
    """
    features = dict(core)
    owners: dict[str, tuple[str, Path | None]] = {
        untagged(feature_id): (feature_id, None) for feature_id in core
    }
    for bundle in bundles:
        for feature_id, options in bundle.features.items():
            held = owners.get(untagged(feature_id))
            if held is not None:
                held_id, path = held
                holder = _THE_CORE if path is None else str(path)
                as_id = "" if held_id == feature_id else f" as {held_id}"
                raise BundleError(
                    f"{bundle.path} lists the feature {feature_id}, which {holder} "
                    f"already installs{as_id}\nA feature belongs to the core or to one "
                    "bundle, at one tag. Take it out of one of the two."
                )
            features[feature_id] = options
            owners[untagged(feature_id)] = (feature_id, bundle.path)
    return features


def pipx_tools(bundles: Sequence[Bundle]) -> tuple[str, ...]:
    """The pipx tools of `bundles`, once each and sorted."""
    return tuple(sorted({tool for bundle in bundles for tool in bundle.pipx}))


def with_pipx_tools(
    features: Mapping[str, object], tools: Sequence[str]
) -> dict[str, object]:
    """`features`, whose Python feature installs `tools`, in the order given, and says
    so.

    The feature's `toolsToInstall` is the tools joined by commas and its `installTools`
    is `"true"`. With no tool the feature installs none: `installTools` is `"false"` and
    the `toolsToInstall` it held is gone, so the core is what names no tool.

    Raises:
        BundleError: there are tools and `features` holds no Python feature to install
            them, or the options of the Python feature are not a JSON object.
    """
    result = dict(features)
    python = [
        feature_id for feature_id in features if untagged(feature_id) == PYTHON_FEATURE
    ]
    if not python:
        if tools:
            raise BundleError(
                f"the pipx tools {', '.join(tools)} need the feature "
                f"{PYTHON_FEATURE} to install "
                "them, and the core holds none\nThe Python feature of the core "
                "installs the pipx "
                "tools of the bundles. Add it to the core, or take the tools out of "
                "the bundles."
            )
        return result
    for feature_id in python:
        options = features[feature_id]
        if not isinstance(options, dict):
            raise BundleError(
                f"the options of the feature {feature_id} are not a JSON object\n"
                "The pipx tools of the bundles are set in its options."
            )
        installing = {
            key: value
            for key, value in options.items()
            if key != TOOLS_TO_INSTALL_OPTION
        }
        installing[INSTALL_TOOLS_OPTION] = "true" if tools else "false"
        if tools:
            installing[TOOLS_TO_INSTALL_OPTION] = ",".join(tools)
        result[feature_id] = installing
    return result


# ---------------------------------------------------------------------------
# the extensions
# ---------------------------------------------------------------------------


def merged_extensions(
    core: Sequence[str],
    bundles: Sequence[Bundle],
    profile: Sequence[str] = (),
) -> list[str]:
    """The extension entries of `core`, then of each of `bundles`, then the profile's
    own, each once.

    An entry is kept at its first place, so a later copy is dropped, and an id the
    profile lists after a bundle's keeps the bundle's spelling. An exclusion, an
    entry that starts with `-`, is dropped when any source lists the extension
    positively, so the profile listing one undoes it.
    """
    entries = [
        *core,
        *(entry for bundle in bundles for entry in bundle.extensions),
        *profile,
    ]
    listed = {
        entry.casefold() for entry in entries if not entry.startswith(EXCLUSION_PREFIX)
    }
    merged: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        key = entry.casefold()
        if key in seen:
            continue
        if (
            entry.startswith(EXCLUSION_PREFIX)
            and key.removeprefix(EXCLUSION_PREFIX) in listed
        ):
            continue
        seen.add(key)
        merged.append(entry)
    return merged


# ---------------------------------------------------------------------------
# the settings
# ---------------------------------------------------------------------------


def merged_settings(
    core: Mapping[str, object], bundles: Sequence[Bundle]
) -> dict[str, object]:
    """`core`'s settings and then each of `bundles`', key by key.

    Raises:
        BundleError: two sources set a key to values whose JSON differs, naming both and
            the key.
    """
    settings = dict(core)
    owners: dict[str, str] = dict.fromkeys(core, _THE_CORE)
    for bundle in bundles:
        for key, value in bundle.settings.items():
            if key not in owners:
                settings[key] = value
                owners[key] = str(bundle.path)
            elif _json(settings[key]) != _json(value):
                raise BundleError(
                    f"the setting {key} has different values in {owners[key]} and "
                    f"{bundle.path}\n"
                    "A setting is set by one source, or by every source that sets it "
                    "to the same value. Take it out of one of the two, or make the "
                    "values equal."
                )
    return settings


def _json(value: object) -> str:
    """`value` as JSON with its keys in order, which is what makes two values the
    same."""
    return json.dumps(value, sort_keys=True)
