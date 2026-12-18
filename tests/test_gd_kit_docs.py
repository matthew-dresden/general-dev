"""The documents for `gd-kit`, the GitHub settings targets and the two decisions behind them.

Documentation is part of the change, so what a reader is told is held to what exists: the page names
only make targets the Makefile defines and only modules the package carries, the README reaches the
page, every relative link in the new documents resolves, and each decision record carries the
sections a record needs and the fact it exists to keep.

Hermetic: reads files, runs nothing, and needs no network.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from conftest import _makefile_text
from devcontainer_config.repo import find_root

_PAGE = Path("docs") / "gd-kit.md"
_ADR_DIRECTORY = Path("docs") / "adr"
_ADR_SHARED = _ADR_DIRECTORY / "0001-shared-gd-kit.md"
_ADR_MERGE = _ADR_DIRECTORY / "0002-autonomous-merge.md"
_NEW_DOCUMENTS = (_PAGE, _ADR_SHARED, _ADR_MERGE, Path("packages") / "gd-kit" / "README.md")
_ADR_SECTIONS = ("## Status", "## Context", "## Decision", "## Consequences")
_MODULES = (
    "conventional",
    "semver",
    "release",
    "secrets_scan",
    "githooks",
    "github_settings",
)


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _text(relative: Path) -> str:
    return (_root() / relative).read_text(encoding="utf-8")


@pytest.mark.parametrize("relative", _NEW_DOCUMENTS)
def test_the_new_document_exists_and_says_something(relative: Path) -> None:
    assert _text(relative).strip()


@pytest.mark.parametrize("relative", _NEW_DOCUMENTS)
def test_every_relative_link_in_the_new_document_resolves(relative: Path) -> None:
    text = _text(relative)
    broken: list[str] = []
    for target in re.findall(r"\]\((?!https?://|#|mailto:)([^)\s#]+)", text):
        if not ((_root() / relative).parent / target).resolve().exists():
            broken.append(target)

    assert broken == []


def test_the_page_is_reachable_from_the_readme() -> None:
    readme = _text(Path("README.md"))

    assert "(docs/gd-kit.md)" in readme
    assert "(docs/adr/0001-shared-gd-kit.md)" in readme or "docs/adr/" in readme


def test_the_readme_layout_names_the_package_the_config_and_the_decision_records() -> None:
    layout = _text(Path("README.md")).split("## Layout", 1)[1]

    for path in (
        "`packages/gd-kit/`",
        "`config/github-settings.json`",
        "`docs/gd-kit.md`",
        "`docs/adr/`",
    ):
        assert path in layout, f"the README layout has no row for {path}"


def test_the_page_names_every_module_the_package_carries() -> None:
    page = _text(_PAGE)

    for module in _MODULES:
        assert f"`{module}`" in page or f"gd_kit.{module}" in page, module


def test_the_page_tells_another_repository_how_to_pin_the_kit() -> None:
    page = _text(_PAGE)

    assert "pip install" in page
    assert "#subdirectory=packages/gd-kit" in page
    assert "PYTHONPATH" in page


def test_the_page_documents_the_settings_targets_and_the_backup_variable() -> None:
    page = _text(_PAGE)

    for target in ("make github-verify", "make github-apply", "make release", "make pr-title"):
        assert f"`{target}" in page, target
    assert "RULESET_BACKUP" in page
    assert "config/github-settings.json" in page


def test_every_make_target_the_page_names_exists() -> None:
    defined = set(re.findall(r"^([A-Za-z0-9_.-]+):(?!=)", _makefile_text(), re.MULTILINE))
    named = set(re.findall(r"`make ([a-z][a-z0-9-]*)", _text(_PAGE)))

    assert named, "the page names no make target"
    assert named <= defined, sorted(named - defined)


def test_the_page_links_both_decision_records() -> None:
    page = _text(_PAGE)

    assert "adr/0001-shared-gd-kit.md" in page
    assert "adr/0002-autonomous-merge.md" in page


@pytest.mark.parametrize("record", [_ADR_SHARED, _ADR_MERGE])
def test_a_decision_record_has_the_sections_a_record_needs(record: Path) -> None:
    text = _text(record)

    assert text.startswith("# "), "a record opens with its title"
    for section in _ADR_SECTIONS:
        assert section in text, f"{record} has no {section!r} section"


def test_the_shared_kit_record_says_why_the_code_moved_and_what_stays() -> None:
    text = _text(_ADR_SHARED)

    assert "gd-kit" in text
    assert "PYTHONPATH" in text
    assert "devcontainer--v" in text


def test_the_merge_record_keeps_the_owners_decision_and_the_rule_it_overrides() -> None:
    text = _text(_ADR_MERGE)

    assert "auto-merge" in text.lower() or "automatically" in text.lower()
    assert "required check" in text.lower()
    assert "CLAUDE.md" in text
    assert "owner" in text.lower()


def test_releasing_the_plugin_names_the_new_homes_of_the_release_logic() -> None:
    skills = _text(Path("docs") / "skills.md")
    section = skills.split("## Releasing the plugin", 1)[1].split("\n## ", 1)[0]

    assert "gd_kit.conventional" in section
    assert "gd_kit.semver" in section or "gd_kit.release" in section
    assert "devcontainer_config.plugin_release" in section
    assert "make release" in section
    assert "make pr-title" in section
