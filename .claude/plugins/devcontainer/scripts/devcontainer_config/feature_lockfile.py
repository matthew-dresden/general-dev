"""The subset of the committed feature lockfile that one build resolves.

The repository commits `.devcontainer/devcontainer-lock.json`, which records
the `version`, `resolved` and `integrity` of every feature
`.devcontainer/devcontainer.json` and `.devcontainer/bundles/<name>.json`
request. The devcontainer CLI reads a lockfile from beside the configuration
it is given, pins each feature of the configuration at its locked
`integrity` digest, and, under `--frozen-lockfile`, compares the file with
the lock it computes for the configuration's own features: exactly, refusing
any difference. A build resolves a subset of the committed union, the core
and the bundles of one profile, so the union file beside the configuration
can never satisfy the comparison, and the build is given a copy of the
configuration with the subset beside it instead.

`subset_features` is that subset: the feature ids the override configuration
resolves, filtered out of the committed lock in the committed file's own
order, which is the order the CLI sorts its computed lock into, so the file
it is given and the lock it computes match entry for entry. An entry keeps
the `dependsOn` it was written with, since the CLI reads that metadata from
the same manifest it pinned. A feature the CLI resolves only as another
feature's `dependsOn`, which no configuration file requests, is part of no
lock the CLI computes, and so of no subset; the measured CLI (0.93.0)
excludes such an entry from the lock it writes too.

`materialize` writes the subset beside the copied configuration, and is what
`container.sh` reaches through `devcontainer_config.cli lock-subset`.

A feature the lock does not hold is a refusal naming the feature, and never a
feature resolved afresh: the lock is the record of what `latest` resolved to,
and a build installs no version it does not record. The way to bring the
record back in step with the files is documented in `docs/devcontainer.md`,
`The feature lockfile`, and it is a reviewed pull request that CI builds.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path

from gd_kit.nesting import TooDeepError, parse_json


class LockfileError(Exception):
    """The lockfile, or a feature of it, cannot be used as it stands."""


def read_lock(path: Path) -> dict[str, Mapping[str, object]]:
    """The features of the lockfile at `path`, keyed by the exact feature id, each
    entry as the CLI wrote it. A file that cannot be read, that is not JSON,
    that is nested past the limit or that holds no object under `features` is
    refused naming the file."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise LockfileError(f"{path} cannot be read: {error}") from error
    try:
        document = parse_json(text, f"the lockfile {path}")
    except json.JSONDecodeError as error:
        raise LockfileError(f"{path} is not JSON: {error}") from error
    except TooDeepError as error:
        raise LockfileError(str(error)) from error
    return _features_of(document, path)


def _features_of(document: object, named: object) -> dict[str, Mapping[str, object]]:
    """The object under `features` of `document`, keyed by the exact feature id. A
    document with no object there is refused naming what was read."""
    if not isinstance(document, dict) or not isinstance(document.get("features"), dict):
        raise LockfileError(f"{named} holds no object under 'features'")
    features = document["features"]
    return {str(feature_id): entry for feature_id, entry in features.items()}


def subset_features(
    union: Mapping[str, object], requested: Iterable[str]
) -> dict[str, object]:
    """The lock document that holds the features of the union `requested` names, in
    the union's own order, each entry as the union wrote it.

    A requested feature the union does not hold is refused naming it, because a
    build that resolved it afresh would install a version the record does not
    hold.
    """
    features = _features_of(union, "the lock document")
    wanted = [str(feature_id) for feature_id in requested]
    unknown = sorted(set(wanted) - set(features))
    if unknown:
        raise LockfileError(
            f"the feature {unknown[0]} is not in the lockfile. A build installs"
            " only what the lock records; bring the lockfile back in step with"
            " the configuration files the way docs/devcontainer.md, The feature"
            " lockfile, describes."
        )
    kept = {
        feature_id: entry
        for feature_id, entry in features.items()
        if feature_id in set(wanted)
    }
    return {"features": kept}


def materialize(union_path: Path, override_path: Path, out_path: Path) -> None:
    """Write beside `out_path` the subset of the lockfile at `union_path` that the
    override configuration at `override_path` resolves.

    The override configuration is what a build hands the CLI, and its
    `features` are what the build resolves, so its feature ids are the
    requested ones. A file that is not a configuration with features is
    refused naming the file.
    """
    union = read_lock(union_path)
    try:
        text = override_path.read_text(encoding="utf-8")
    except OSError as error:
        raise LockfileError(f"{override_path} cannot be read: {error}") from error
    # The override configuration is what `devcontainer read-configuration` printed,
    # laid over by `devcontainer_config.cli profile-override`, and so carries the
    # operator's own `devcontainer.json`, which is read with the same depth limit
    # every reader of a file in this package uses.
    try:
        document = parse_json(text, f"the override configuration {override_path}")
    except json.JSONDecodeError as error:
        raise LockfileError(f"{override_path} is not JSON: {error}") from error
    except TooDeepError as error:
        raise LockfileError(str(error)) from error
    if not isinstance(document, dict) or not isinstance(document.get("features"), dict):
        raise LockfileError(f"{override_path} resolves no features")
    requested = [str(feature_id) for feature_id in document["features"]]
    subset = subset_features({"features": union}, requested)
    out_path.write_text(json.dumps(subset, indent=2) + "\n", encoding="utf-8")
