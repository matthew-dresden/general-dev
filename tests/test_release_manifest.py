"""The released plugin's manifest at the repository root.

Claude Code installs a plugin from its git repository with the repository root
as the plugin root, and finds the release by the tag `<name>--v<version>` that
`claude plugin tag` creates. So the root `.claude-plugin/plugin.json` carries
three contracts, each pinned here against what the repository itself declares
rather than a value written into this module:

- `name` and `version` equal the in-repo plugin's own manifest, so a tag made
  from either file names the same release.
- `version` is a plain `major.minor.patch`, the only form a release tag and a
  semver range in a consumer's dependency can compare.
- `skills` is a path that stays inside the repository root and resolves to the
  canonical skills home. The in-repo plugin's `skills/` symlink leaves its own
  plugin directory, which Claude Code refuses to follow, so a manifest path
  that escaped the root would ship the plugin with no skills.

The repository root is resolved through `devcontainer_config.repo.find_root`,
so a checkout outside a repository surfaces as a `RepoError` naming the cause.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from devcontainer_config import repo

_SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


def _root() -> Path:
    return repo.find_root(Path(__file__).resolve().parent)


def _load(path: Path) -> dict[str, Any]:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(manifest, dict), f"{path} is not a JSON object"
    return manifest


def _released() -> dict[str, Any]:
    return _load(_root() / ".claude-plugin" / "plugin.json")


def _in_repo() -> dict[str, Any]:
    return _load(_root() / ".claude" / "plugins" / "devcontainer" / ".claude-plugin" / "plugin.json")


@pytest.mark.parametrize("field", ["name", "version"])
def test_released_manifest_agrees_with_the_in_repo_plugin(field: str) -> None:
    """One plugin, one identity: a release tag must read the same from either file."""
    released, in_repo = _released(), _in_repo()
    assert released.get(field) == in_repo.get(field), (
        f"{field!r} differs: root manifest has {released.get(field)!r}, the in-repo "
        f"plugin manifest has {in_repo.get(field)!r}; bump both together"
    )


def test_released_version_is_plain_semver() -> None:
    version = _released().get("version")
    assert isinstance(version, str) and _SEMVER.match(version), (
        f"version {version!r} is not major.minor.patch; a release tag and a "
        "consumer's version range compare only that form"
    )


def test_released_skills_path_stays_inside_the_root_and_names_the_canonical_home() -> None:
    root = _root()
    declared = _released().get("skills")
    assert isinstance(declared, str) and declared.startswith("./"), (
        f"skills {declared!r} must be a path starting with ./"
    )
    assert ".." not in Path(declared).parts, (
        f"skills {declared!r} climbs out of the plugin root, which Claude Code refuses"
    )
    resolved = (root / declared).resolve()
    assert resolved.is_dir(), f"skills {declared!r} does not resolve to a directory under {root}"
    assert resolved.is_relative_to(root.resolve()), (
        f"skills {declared!r} resolves to {resolved}, outside {root}"
    )
    canonical = (root / ".agents" / "skills").resolve()
    assert resolved == canonical, (
        f"skills {declared!r} resolves to {resolved}, not the canonical skills home {canonical}"
    )


def test_released_skills_path_exposes_at_least_one_skill() -> None:
    """A manifest whose path holds no skill would install an empty plugin without an error."""
    skills = (_root() / _released()["skills"]).resolve()
    names = sorted(entry.parent.name for entry in skills.glob("*/SKILL.md"))
    assert names, f"{skills} holds no <name>/SKILL.md, so the released plugin would carry no skills"
