"""The bundle files of a container definition: the features each optional bundle installs.

A container has the core, the features `.devcontainer/devcontainer.json` holds, and the bundles its
profile lists on top of it. Each bundle is a file of its own, `.devcontainer/bundles/<name>.json`,
shaped `{"features": {"<feature id>": {<options>}}}` and nothing more, so a feature id is written in
one file and nowhere else. This module reads those files and adds the ones a profile lists to the
core. The names of the bundles belong to `gd_kit.profile.bundles`, and what a profile's selection
does to a build is `override_config`'s.

A config folder with no `bundles` folder is one from before bundles, release 1.0.0's, whose
`devcontainer.json` holds every feature. `folder_of` tells the two layouts apart by that folder and
not by the name of a release, because the name of a tag is no proof of what it holds.

A refusal is a `BundleError` that names the file at fault. Only the files of the bundles a profile
lists are read, so a file of a bundle it does not list cannot stop its build.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

FOLDER_NAME = "bundles"
FEATURES_KEY = "features"


class BundleError(RuntimeError):
    """A bundle file cannot be used. The message names the file and says what is wrong with it."""


def folder_of(config_dir: Path) -> Path | None:
    """The folder of bundle files in `config_dir`, or None when it has none, as release 1.0.0."""
    folder = config_dir / FOLDER_NAME
    return folder if folder.is_dir() else None


def features_with(
    core: Mapping[str, object], folder: Path, names: Sequence[str]
) -> dict[str, object]:
    """`core` and then the features of each bundle in `names`, read from `<folder>/<name>.json`.

    The result is a new mapping in that order: the core in the order it was given, and each
    bundle's features after it in the order of `names`. A feature id belongs to the core or to one
    bundle, so one that is in two places is refused rather than left to the later of the two.

    Raises:
        BundleError: a file is missing or cannot be read, is not a JSON object of the shape
            `{"features": {<feature id>: {<options>}}}`, or lists a feature the core or an earlier
            bundle already installs.
    """
    features = dict(core)
    owners: dict[str, Path | None] = dict.fromkeys(core)
    for name in names:
        path = folder / f"{name}.json"
        for feature_id, options in _read(path).items():
            if feature_id in owners:
                raise BundleError(_repeated(path, feature_id, owners[feature_id]))
            features[feature_id] = options
            owners[feature_id] = path
    return features


def _repeated(path: Path, feature_id: str, owner: Path | None) -> str:
    holder = "the core" if owner is None else str(owner)
    return (
        f"{path} lists the feature {feature_id}, which {holder} already installs\n"
        "A feature belongs to the core or to one bundle. Take it out of one of the two."
    )


def _read(path: Path) -> dict[str, object]:
    """The features the bundle file at `path` installs, checked."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise BundleError(
            f"the bundle file {path} does not exist\n"
            "A profile lists a bundle by the name of a file in the bundles folder of the config."
        ) from error
    except UnicodeDecodeError as error:
        raise BundleError(f"the bundle file {path} is not UTF-8 text") from error
    except OSError as error:
        raise BundleError(f"the bundle file {path} cannot be read: {error.strerror}") from error
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise BundleError(f"the bundle file {path} is not JSON: {error}") from error
    if not isinstance(document, dict):
        raise BundleError(f"the bundle file {path} is not a JSON object")
    extra = sorted(str(key) for key in document if key != FEATURES_KEY)
    if extra:
        raise BundleError(
            f"the bundle file {path} holds the key {extra[0]!r}\n"
            f"It holds `{FEATURES_KEY}` and nothing else."
        )
    features = document.get(FEATURES_KEY)
    if not isinstance(features, dict) or not features:
        raise BundleError(
            f"the bundle file {path} has no `{FEATURES_KEY}`\n"
            f"It holds an object under `{FEATURES_KEY}` with at least one feature in it."
        )
    for feature_id, options in features.items():
        if not isinstance(options, dict):
            raise BundleError(
                f"the bundle file {path} gives the feature {feature_id} options that are not a "
                "JSON object\nWrite {} for a feature that takes none."
            )
    return {str(feature_id): options for feature_id, options in features.items()}
