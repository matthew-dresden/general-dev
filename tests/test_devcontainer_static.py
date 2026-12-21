"""`.devcontainer/devcontainer.json` is static: valid on its own and naming nothing from a variable.

A container is built from the file plus the override `make build PROFILE=<name>` lays over it
(`tests/test_override_config.py`), and what the profile decides is in the override. The file holds
the core features, the ones every container has, and no bundle: those are the files of
`.devcontainer/bundles` (`tests/test_bundles.py`), and the override installs the ones a profile
lists. The file itself names the project, so it has to agree with the one definition of the
project's name
(`devcontainer_config.repo.PROJECT_NAME`, decision D16), and it takes no value from the machine that
builds it: not the folder a checkout sits in, not the id the devcontainer CLI makes for a folder,
not the environment of the host. The two opencode toggles in particular are not defaulted here
(decision D15), so a container built without a profile has no toggle and refuses to provision,
naming `make build PROFILE=<name>` (`tests/test_postcreate_hooks.py`).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from build_support import (
    PROJECT,
    SERVER_VOLUMES,
    bundle_features,
    feature_basename,
    static_features,
)
from devcontainer_config import repo
from gd_kit.profile.bundles import BUNDLES, CORE

_CONFIG = Path(__file__).resolve().parents[1] / ".devcontainer" / "devcontainer.json"

# `${localEnv:...}`, `${localWorkspaceFolder}` and `${localWorkspaceFolderBasename}` read the
# machine that builds; `${devcontainerId}` is made from that machine's folder. `${containerEnv:...}`
# reads the container itself and is not one of them.
_HOST_VARIABLE = re.compile(r"\$\{(local\w*|devcontainerId)\b")

TOGGLES = ("ZAI_ENABLED", "OPENROUTER_ENABLED")


def _text() -> str:
    return _CONFIG.read_text(encoding="utf-8")


def _config() -> dict[str, object]:
    document = json.loads(_text())
    assert isinstance(document, dict)
    return {str(key): value for key, value in document.items()}


def _list_of(key: str) -> list[object]:
    value = _config()[key]
    assert isinstance(value, list), f"{key} is not a list: {value!r}"
    return value


def test_the_file_takes_no_value_from_the_machine_that_builds() -> None:
    found = _HOST_VARIABLE.findall(_text())

    assert found == [], (
        f"devcontainer.json reads {sorted(set(found))} from the builder; a name made from the "
        "folder or the host differs between machines, and the container is then not the same one"
    )


def test_the_workspace_folder_is_the_pinned_projects() -> None:
    assert _config()["workspaceFolder"] == repo.container_workspace(_CONFIG.parent)
    assert _config()["workspaceFolder"] == f"/workspaces/{repo.PROJECT_NAME}"


def test_the_container_is_named_and_labeled_for_the_pinned_project() -> None:
    run_args = _list_of("runArgs")

    assert run_args[run_args.index("--name") + 1] == repo.PROJECT_NAME
    assert run_args[run_args.index("--label") + 1] == f"devcontainer.project={repo.PROJECT_NAME}"


def test_the_vscode_server_volumes_are_named_for_the_pinned_project() -> None:
    mounts = _list_of("mounts")

    assert mounts == [
        {
            "type": "volume",
            "source": f"{source.removesuffix(f'-{PROJECT}')}-{repo.PROJECT_NAME}",
            "target": target,
        }
        for source, target in SERVER_VOLUMES
    ]


def test_the_file_holds_the_core_features_in_the_order_gd_kit_names_them_and_nothing_else() -> None:
    """The core is what every container has. The bundles a profile adds are the files of
    `.devcontainer/bundles`, and the override of a build puts them in, so a feature that stays in
    this file is installed whatever the profile says."""
    held = [feature_basename(feature_id) for feature_id in static_features()]

    assert held == list(CORE)


@pytest.mark.parametrize("bundle", BUNDLES)
def test_no_feature_of_a_bundle_is_in_the_file(bundle: str) -> None:
    held = set(static_features())

    leaked = sorted(held & set(bundle_features(bundle)))
    assert leaked == [], f"{leaked} belong to the {bundle} bundle, and the file holds the core only"


@pytest.mark.parametrize("toggle", TOGGLES)
def test_an_opencode_toggle_has_no_default_here(toggle: str) -> None:
    assert toggle not in _text(), (
        f"{toggle} comes from the profile, through the override; a default here would let a "
        "container built without a profile provision as if it had one"
    )
