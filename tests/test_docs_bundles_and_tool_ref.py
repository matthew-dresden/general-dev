"""The documents and skills say what the bundles and the pinned tool ref do, and the decision record
carries the reasons once.

The profile reference, the container page and the runbook were written with the code of bundles and
`tool_ref`. These cases hold what was left for the last unit to the code it describes, the way the
other document tests do:

- `docs/gd-kit.md` names the `bundles` module and every name it exports, each read from the module;
- `docs/opencode.md` says the MCP wrappers that read AWS through SSM need the `aws` bundle, and the
  README says the tools of a bundle are there by bundle and where a profile chooses them;
- the runbook's upgrade note quotes, exactly, what a container built by release 1.0.0 prints, which
  `tests/test_documents_quote_what_profile_diff_prints.py` reads from the code;
- the profile reference states what the unpushed-work guard does with a clone at a tag, which
  `tests/test_workspace_guard_pinned_clone.py` proves;
- the container skills name a bundle or `tool_ref` change as a reason to rebuild, the pinned build,
  `DEV=1` and the coreutils `timeout` it needs, each of which `make help` and the build know;
- `docs/adr/0004-bundles-and-tool-ref.md` has the sections of a record, carries each decision, links
  the documents that hold the detail, and is linked from where the other records are, and no
  document sentence the earlier record held is left untrue by it.

The cases read files and run nothing but the code that holds the names.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from devcontainer_config.repo import find_root
from gd_kit.profile import bundles as kit
from gd_kit.profile.model import SCHEMA_FIRST_RELEASE, SCHEMA_VERSION
from markdown_blocks import blocks, collapse

_ROOT = find_root(Path(__file__).resolve().parent)

_README = "README.md"
_KIT_PAGE = "docs/gd-kit.md"
_OPENCODE = "docs/opencode.md"
_PROFILES = "docs/profiles.md"
_CONTAINER_PAGE = "docs/devcontainer.md"
_RUNBOOK = "docs/environment-setup.md"
_ADR_DIRECTORY = "docs/adr"
_ADR = f"{_ADR_DIRECTORY}/0004-bundles-and-tool-ref.md"
_PROFILE_ADR = f"{_ADR_DIRECTORY}/0003-profiles.md"
_SKILLS = ".agents/skills"
_LOCAL = f"{_SKILLS}/gd-container-local/SKILL.md"
_LIFECYCLE = f"{_SKILLS}/gd-container-lifecycle/SKILL.md"
_REMOTE = f"{_SKILLS}/gd-container-remote/SKILL.md"
_HELP = f"{_SKILLS}/gd-help/SKILL.md"
_HELP_SNAPSHOT = "tests/data/make-help.txt"

_ADR_SECTIONS = ("## Status", "## Context", "## Decision", "## Consequences")


def _text(relative: str) -> str:
    path = _ROOT / relative
    assert path.is_file(), f"{relative} does not exist"
    return path.read_text(encoding="utf-8")


def _flat(relative: str) -> str:
    return collapse(_text(relative))


def _block_that(relative: str, *needles: str) -> str:
    """The one block of the document that holds every needle."""
    found = [block for block in blocks(_text(relative)) if all(n in block for n in needles)]
    assert len(found) == 1, f"{relative} has {len(found)} blocks that hold {needles}"
    return found[0]


def _item_starting(relative: str, start: str, after: str = "") -> str:
    """The one block of the document, after the heading `after`, that starts with `start`."""
    text = _text(relative)
    assert after in text, f"{relative} has no {after}"
    found = [b for b in blocks(text[text.index(after) :]) if b.startswith(start)]
    assert len(found) == 1, f"{relative} has {len(found)} blocks that start {start!r}"
    return found[0]


def _section(relative: str, heading: str) -> str:
    """The text of `heading`, up to the next heading of its own level or a higher one."""
    level = len(heading) - len(heading.lstrip("#"))
    text = _text(relative)
    assert f"\n{heading}\n" in text, f"{relative} has no heading {heading}"
    start = text.index(f"\n{heading}\n") + 1
    following = re.search(rf"^#{{1,{level}}} ", text[start + len(heading) :], re.MULTILINE)
    end = start + len(heading) + following.start() if following else len(text)
    return text[start:end]


def _anchors(relative: str) -> set[str]:
    """The anchor GitHub gives each heading of the document."""
    anchors: set[str] = set()
    for line in _text(relative).splitlines():
        if line.startswith("#"):
            title = line.lstrip("#").strip().replace("`", "").lower()
            anchors.add(re.sub(r"\s", "-", re.sub(r"[^a-z0-9 _-]", "", title)))
    return anchors


# ---------------------------------------------------------------------------
# docs/gd-kit.md: the bundles module
# ---------------------------------------------------------------------------


def test_the_kit_page_names_the_bundles_module_and_everything_it_exports() -> None:
    entry = _item_starting(_KIT_PAGE, "- `bundles`:")

    assert "`gd_kit.profile.bundles`" in entry
    for name in kit.BUNDLES:
        assert f"`{name}`" in entry, f"the entry does not name the bundle {name}"
    for constant in ("CORE", "BUNDLES", "LEGACY_BUNDLES", "DEFAULT_BUNDLES", "BUNDLE_COMMANDS"):
        assert f"`{constant}`" in entry, f"the entry does not name {constant}"
    assert f"`{kit.BUNDLES_ENV}`" in entry
    assert f"`{kit.TOOL_REF_ENV}`" in entry
    assert "(profiles.md#bundles)" in entry, "the entry links what each bundle holds"


# ---------------------------------------------------------------------------
# docs/opencode.md and the README
# ---------------------------------------------------------------------------


def test_the_opencode_page_says_the_ssm_wrappers_need_the_aws_bundle() -> None:
    entry = _block_that(_OPENCODE, "`github`", "`azure-devops`", "`context7`", "aws ssm")

    assert "[`aws` bundle](profiles.md#bundles)" in entry
    assert "`azure` bundle" in entry, "the azure server's login needs the azure bundle"


def test_the_readme_says_where_a_profile_chooses_the_tools_and_the_release_of_its_image() -> None:
    entry = _block_that(_README, "`bundles`", "`tool_ref`", "choose")

    assert "(docs/profiles.md#bundles)" in entry
    assert "(docs/profiles.md#tool_ref)" in entry


def test_the_readme_layout_says_what_the_devcontainer_folder_holds_by_bundle() -> None:
    entry = _item_starting(_README, "- `.devcontainer/`:", after="## Layout")

    assert "bundle" in entry


def test_the_readme_leaves_what_a_bundle_holds_to_the_profile_reference() -> None:
    assert "node-extra" not in _text(_README), "the README repeats what docs/profiles.md holds"


# ---------------------------------------------------------------------------
# docs/environment-setup.md: the upgrade note quotes what the code prints
# ---------------------------------------------------------------------------


def test_the_upgrade_note_says_the_default_is_the_image_release_1_0_0_built() -> None:
    note = _section(_RUNBOOK, "## Upgrading from release 1.0.0")
    flat = collapse(note)

    assert "the four bundles that release 1.0.0 installed" in flat
    assert "(adr/0004-bundles-and-tool-ref.md)" in flat


# ---------------------------------------------------------------------------
# docs/profiles.md: what the guard does with a clone at a tag
# ---------------------------------------------------------------------------


def test_the_profile_reference_says_a_tag_that_no_branch_contains_needs_force_to_rebuild() -> None:
    section = collapse(_section(_PROFILES, "### `tool_ref`"))

    assert "A tag that no branch of origin contains" in section
    assert "`FORCE=1`" in section
    assert "(devcontainer.md#guarding-unpushed-work)" in section
    assert "tests/test_workspace_guard_pinned_clone.py" in section
    assert "every branch of origin" in section


def test_the_profile_reference_says_the_two_rules_only_a_build_checks() -> None:
    rules = _section(_PROFILES, "## Cross-field rules")
    flat = collapse(rules)

    assert "needs the `aws` bundle" in flat
    assert "predates bundles" in flat or "no bundle files" in flat
    assert "(adr/0004-bundles-and-tool-ref.md)" in flat


# ---------------------------------------------------------------------------
# the skills
# ---------------------------------------------------------------------------


def test_the_local_skill_no_longer_names_a_feature_list_the_static_file_holds() -> None:
    text = _flat(_LOCAL)

    assert "feature list `.devcontainer/devcontainer.json`" not in text
    assert "`.devcontainer/bundles`" in text
    assert "`make profile-diff PROFILE=<name>`" in text
    assert "`bundles` or `tool_ref`" in text


def test_the_lifecycle_skill_names_a_bundle_or_ref_change_as_a_reason_to_rebuild() -> None:
    entry = _block_that(_LIFECYCLE, "- Rebuild for a changed selection")
    flat = collapse(_text(_LIFECYCLE))

    assert "`make rebuild PROFILE=<name>`" in entry
    assert "`bundles` or `tool_ref`" in flat
    assert "`~ bundles (not recorded)`" in flat
    assert "records them once" in flat


def test_the_remote_skill_says_a_pinned_build_clones_origin_and_what_it_needs() -> None:
    entry = _block_that(_REMOTE, "`tool_ref`", "`DEV=1`", "`timeout`")
    flat = collapse(_text(_REMOTE))

    assert "origin" in entry
    assert "`gtimeout`" in entry
    assert "never set `DEV=1`" in flat, "the skill does not widen the gate on the operator's behalf"


def test_the_help_skill_names_the_pinned_build_dev_and_the_timeout_it_needs() -> None:
    entry = _block_that(_HELP, "`DEV=1`", "`tool_ref`", "`timeout`")

    assert "`gtimeout`" in entry


def test_the_variable_the_skills_name_for_a_pinned_build_is_a_row_of_make_help() -> None:
    snapshot = _text(_HELP_SNAPSHOT)

    assert re.search(r"^\s+DEV=1\s", snapshot, re.MULTILINE), "make help has no DEV=1 row"
    for relative in (_REMOTE, _HELP):
        assert "`DEV=1`" in _text(relative), f"{relative} does not name DEV=1"


# ---------------------------------------------------------------------------
# docs/adr/0004-bundles-and-tool-ref.md
# ---------------------------------------------------------------------------


def test_the_record_has_the_sections_of_a_record_in_order_and_is_accepted() -> None:
    text = _text(_ADR)

    assert text.startswith("# 0004: "), "a record opens with its number and title"
    positions = [text.index(f"\n{section}\n") for section in _ADR_SECTIONS]
    assert positions == sorted(positions)
    assert _section(_ADR, "## Status").strip().split("\n")[-1] == "Accepted."


def _decisions() -> list[tuple[str, tuple[str, ...]]]:
    """Each decision the record carries, with the words that show it is there.

    The words that name a value are read from the code, so a record that goes stale against it fails
    here: the names of the environment variables and the first release.
    """
    return [
        ("the override replaces the file", ("does not merge", "`features`")),
        ("core and bundle files", ("`.devcontainer/bundles/<name>.json`", "core")),
        ("the default", tuple(f"`{name}`" for name in kit.DEFAULT_BUNDLES) + ("`node-extra`",)),
        ("the legacy layout", ("no `bundles` folder", "not by the name of a release")),
        ("schema stays", (f"`schema` stays `{SCHEMA_VERSION}`", "optional")),
        ("environment variables", (f"`{kit.BUNDLES_ENV}`", f"`{kit.TOOL_REF_ENV}`")),
        ("the selection key", ("`TOOL_REF`", "`PROFILE_REF`")),
        ("the one rule", ("always the checkout", "what goes into the container")),
        ("DEV=1", ("`DEV=1`", "branch", "commit")),
        ("clones origin on every engine", ("every engine", "credential")),
        ("the floor", (f"`{SCHEMA_FIRST_RELEASE[SCHEMA_VERSION]}`", "`SCHEMA_FIRST_RELEASE`")),
        ("an ec2 engine needs aws", ("EC2", "`aws`", "never added")),
        ("not recorded", ("(not recorded)", "rebuild")),
        ("what is not done", ("moved tag", "not the commit")),
    ]


@pytest.mark.parametrize(("decision", "words"), _decisions(), ids=[d for d, _ in _decisions()])
def test_the_record_carries_each_decision(decision: str, words: tuple[str, ...]) -> None:
    text = _section(_ADR, "## Decision") + _section(_ADR, "## Consequences")
    flat = collapse(text)

    missing = [word for word in words if word not in flat]
    assert missing == [], f"the record does not carry {decision!r}: it lacks {missing}"


def test_the_record_links_the_documents_that_hold_the_detail_and_each_link_resolves() -> None:
    text = _text(_ADR)
    targets = re.findall(r"\]\(([^)\s]+)\)", text)

    assert "../profiles.md#bundles" in targets
    assert "../profiles.md#tool_ref" in targets
    assert "../devcontainer.md#a-pinned-tool_ref" in targets
    for target in targets:
        path, _, anchor = target.partition("#")
        document = (_ROOT / _ADR_DIRECTORY / path).resolve()
        assert document.is_file(), f"{_ADR} links {target}, which is not a file"
        if anchor:
            relative = document.relative_to(_ROOT).as_posix()
            assert anchor in _anchors(relative), f"{relative} has no heading for #{anchor}"


def test_the_record_repeats_no_message_or_grammar_the_documents_hold() -> None:
    text = _text(_ADR)

    for repeated in ("unknown key", "must be one of", "sso_start_url", "is not a git ref name"):
        assert repeated not in text, f"the record repeats {repeated!r}, which a document holds"


@pytest.mark.parametrize(
    "relative", [_README, _PROFILES, _CONTAINER_PAGE], ids=["README", "profiles", "devcontainer"]
)
def test_the_documents_link_the_record(relative: str) -> None:
    assert "adr/0004-bundles-and-tool-ref.md" in _text(relative)


def test_every_record_is_listed_where_the_readme_lists_the_records() -> None:
    entry = _block_that(_README, "`docs/adr/`")

    for record in sorted((_ROOT / _ADR_DIRECTORY).glob("*.md")):
        assert f"(docs/adr/{record.name})" in entry, f"the README does not list {record.name}"


def test_the_profile_record_no_longer_says_nothing_has_a_default() -> None:
    text = _flat(_PROFILE_ADR)

    assert "and nothing is given a default," not in text
    assert "(0004-bundles-and-tool-ref.md)" in text
