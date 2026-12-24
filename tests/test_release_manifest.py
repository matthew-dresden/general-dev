"""The released plugin's manifest at the repository root.

Claude Code installs a plugin from its git repository with the repository root
as the plugin root, and finds the release by the tag `<name>--v<version>` that
`.github/workflows/release.yml` creates. This repository holds no other copy of
the plugin: the root `.claude-plugin/plugin.json` is the one manifest, and it
carries four contracts, each pinned here against what the repository itself
declares rather than a value written into this module:

- `name` is the prefix `docs/skills.md` documents every invocation under, which
  is also the prefix of the release tag.
- There is no `version`. The release tag is the version; a `version` here is
  only the label Claude Code displays, and it would go stale at the next release.
- `skills` is a path that stays inside the repository root and resolves to the
  canonical skills home. A path that left the root would ship the plugin with no
  skills, because Claude Code refuses to follow it.
- The repository's own `.claude/settings.json` does not register the checkout as
  a `directory` marketplace, so a session here loads the plugin from its release
  tag and never as a second copy of it from this folder.

The repository root is resolved through `devcontainer_config.repo.find_root`,
so a checkout outside a repository surfaces as a `RepoError` naming the cause.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from devcontainer_config import repo


def _root() -> Path:
    return repo.find_root(Path(__file__).resolve().parent)


def _load(path: Path) -> dict[str, Any]:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(manifest, dict), f"{path} is not a JSON object"
    return manifest


def _released() -> dict[str, Any]:
    return _load(_root() / ".claude-plugin" / "plugin.json")


def test_released_manifest_carries_no_version() -> None:
    """Claude Code resolves a consumer's range against the release tags and installs the
    tag's commit; a `version` field changes only the label it displays, so one here
    would mislabel every release after the first."""
    assert "version" not in _released(), (
        "remove 'version' from .claude-plugin/plugin.json; the release tag is the "
        "version"
    )


def test_released_skills_path_stays_inside_the_root_and_names_the_canonical_home() -> (
    None
):
    root = _root()
    declared = _released().get("skills")
    assert isinstance(declared, str) and declared.startswith("./"), (
        f"skills {declared!r} must be a path starting with ./"
    )
    assert ".." not in Path(declared).parts, (
        f"skills {declared!r} climbs out of the plugin root, which Claude Code refuses"
    )
    resolved = (root / declared).resolve()
    assert resolved.is_dir(), (
        f"skills {declared!r} does not resolve to a directory under {root}"
    )
    assert resolved.is_relative_to(root.resolve()), (
        f"skills {declared!r} resolves to {resolved}, outside {root}"
    )
    canonical = (root / ".agents" / "skills").resolve()
    assert resolved == canonical, (
        f"skills {declared!r} resolves to {resolved}, not the canonical skills home "
        f"{canonical}"
    )


def test_released_skills_path_exposes_at_least_one_skill() -> None:
    """A manifest whose path holds no skill would install an empty plugin without an
    error."""
    skills = (_root() / _released()["skills"]).resolve()
    names = sorted(entry.parent.name for entry in skills.glob("*/SKILL.md"))
    assert names, (
        f"{skills} holds no <name>/SKILL.md, so the released plugin would carry no "
        "skills"
    )


def test_project_settings_do_not_register_this_checkout_as_a_folder_marketplace() -> (
    None
):
    """The plugin reaches a session from its release tag. A `directory` marketplace
    whose path is this checkout would load a second copy from the working tree."""
    root = _root()
    settings_path = root / ".claude" / "settings.json"
    if not settings_path.is_file():
        return
    marketplaces = _load(settings_path).get("extraKnownMarketplaces", {})
    assert isinstance(marketplaces, dict), (
        f"{settings_path}: extraKnownMarketplaces is not an object"
    )
    registered = [
        name
        for name, entry in marketplaces.items()
        if isinstance(entry, dict)
        and isinstance(entry.get("source"), dict)
        and entry["source"].get("source") == "directory"
        and (root / str(entry["source"].get("path", ""))).resolve() == root.resolve()
    ]
    assert not registered, (
        f"{settings_path} registers this checkout as a folder marketplace under "
        f"{registered}; "
        "the plugin installs from its release tag, so remove the registration"
    )


def test_released_name_is_the_prefix_the_documentation_invokes_skills_by() -> None:
    """The name is both the release tag's prefix and the slash-command prefix, so
    a rename would break every documented invocation and every consumer's range."""
    name = _released().get("name")
    assert isinstance(name, str) and name, "the root manifest has no name"
    documented = (_root() / "docs" / "skills.md").read_text(encoding="utf-8")
    assert f"`/{name}:gd-<name>`" in documented, (
        f"docs/skills.md does not document the invocation `/{name}:gd-<name>` for the "
        f"plugin named {name!r}"
    )
