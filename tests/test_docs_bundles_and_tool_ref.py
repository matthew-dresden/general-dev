"""The documents and skills say what the bundles and the pinned tool ref do, and the decision record
carries the reasons once.

The profile reference, the container page and the runbook were written with the code of bundles and
`tool_ref`. These cases hold what was left for the last unit to the code it describes, the way the
other document tests do:

- `docs/gd-kit.md` names the `bundles` module and every name it exports, each read from the module;
- the README says the tools of a bundle are there by bundle and where a profile chooses them;
- the runbook's upgrade note is for every release before bundles were recorded, says what the one
  rebuild removes and what to run first, and quotes, exactly, what such a container prints, which
  `tests/test_documents_quote_what_profile_diff_prints.py` reads from the code;
- the profile reference quotes the two messages a `schema` value gets, which the validator prints;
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

import json
import re
from pathlib import Path

import pytest
from devcontainer_config import tool_ref
from devcontainer_config.profile_checks import BundleCheck
from devcontainer_config.repo import find_root
from gd_kit.profile import bundles as kit
from gd_kit.profile.model import SCHEMA_FIRST_RELEASE, SCHEMA_VERSION
from markdown_blocks import blocks, collapse
from profile_support import changed, fixture_document, problems_of

_ROOT = find_root(Path(__file__).resolve().parent)

_README = "README.md"
_KIT_PAGE = "docs/gd-kit.md"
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
    for constant in (
        "CORE",
        "BUNDLES",
        "LEGACY_BUNDLES",
        "LEGACY_FEATURE_IDS",
        "DEFAULT_BUNDLES",
        "BUNDLE_COMMANDS",
        "DOCKERFILE_STEPS",
    ):
        assert f"`{constant}`" in entry, f"the entry does not name {constant}"
    assert f"`{kit.BUNDLES_ENV}`" in entry
    assert f"`{kit.TOOL_REF_ENV}`" in entry
    assert "(profiles.md#bundles)" in entry, "the entry links what each bundle holds"


# ---------------------------------------------------------------------------
# the README
# ---------------------------------------------------------------------------


def test_the_readme_says_where_a_profile_chooses_the_tools_and_the_release_of_its_image() -> None:
    entry = _block_that(_README, "`bundles`", "`tool_ref`", "choose")

    assert "(docs/profiles.md#bundles)" in entry
    assert "(docs/profiles.md#tool_ref)" in entry


def test_the_readme_layout_says_what_the_devcontainer_folder_holds_by_bundle() -> None:
    entry = _item_starting(_README, "- `.devcontainer/`:", after="## Layout")

    assert "bundle" in entry


def test_the_readme_leaves_what_a_bundle_holds_to_the_profile_reference() -> None:
    readme = _text(_README)

    for command in kit.BUNDLE_COMMANDS["node"]:
        assert f"`{command}`" not in readme, "the README repeats what docs/profiles.md holds"


# ---------------------------------------------------------------------------
# docs/environment-setup.md: the upgrade note quotes what the code prints
# ---------------------------------------------------------------------------


_UPGRADE = "## Upgrading from a release before 2.0.0"
_NOT_RECORDED = "### A container built before bundles were recorded"


def test_the_upgrade_note_is_for_every_release_before_bundles_were_recorded() -> None:
    flat = collapse(_section(_RUNBOOK, _UPGRADE))

    assert "1.0.0 and 1.0.1" in flat, "a container of release 1.0.1 records no bundles either"
    assert "(profiles.md#bundles)" in flat, "the default four are stated once, in the reference"


def test_the_upgrade_note_says_what_the_rebuild_removes_and_what_to_run_before_it() -> None:
    flat = collapse(_section(_RUNBOOK, _NOT_RECORDED))

    assert flat.index("`make check PROFILE=<name>`") < flat.index("`make rebuild PROFILE=<name>`")
    assert "container and its workspace volume" in flat
    assert "Claude state volume" in flat, "the login survives, which the note says"
    assert "`FORCE=1`" in flat
    assert "(devcontainer.md#guarding-unpushed-work)" in flat


def test_the_verification_step_names_the_probe_and_where_a_failure_is_sent() -> None:
    flat = collapse(_section(_RUNBOOK, "## 14. Verify the container"))

    for selected in (True, False):
        item = BundleCheck("<name>", (), selected).item
        assert f"`PASS {item}`" in flat, f"step 14 does not name the line of {item!r}"
    assert "`make push-creds PROFILE=<name>`" in flat
    assert "`make rebuild PROFILE=<name>`" in flat
    assert "`bundles (not recorded)`" in flat


@pytest.mark.parametrize("relative", [_README, _RUNBOOK, "docs/environment-files.md"])
def test_each_list_of_prerequisites_names_the_timeout_a_pinned_build_needs(relative: str) -> None:
    flat = _flat(relative)

    assert "`timeout`" in flat and "`gtimeout`" in flat
    assert "`brew install coreutils`" in flat
    assert "devcontainer.md#a-pinned-tool_ref)" in flat, "it does not link what a pinned build is"


def test_every_link_to_the_upgrade_note_lands_on_a_heading_of_the_runbook() -> None:
    anchors = _anchors(_RUNBOOK)
    linked = {
        target.partition("#")[2]
        for relative in (_README, _PROFILES, _CONTAINER_PAGE, _ADR)
        for target in re.findall(r"\]\(([^)\s]*environment-setup\.md#[^)\s]*)\)", _text(relative))
    }

    assert {"a-container-built-before-bundles-were-recorded", "a-token-revoked-by-release-100"} <= (
        linked
    ), "no document links either part of the upgrade note"
    assert linked <= anchors, f"the runbook has no heading for {sorted(linked - anchors)}"


# ---------------------------------------------------------------------------
# what a build clones: this checkout, unless the profile pins a tool_ref
# ---------------------------------------------------------------------------

# A statement of what the local engine clones: this checkout, with the commits of its checked-out
# branch in the container. A profile that pins a `tool_ref` clones origin at the ref on every
# engine, so a block that says it names the exception.
_CLONES_THIS_CHECKOUT = re.compile(
    r"clone of this checkout|clones? (?:the commits of )?this checkout"
    r"|(?:clones?|from) the Mac checkout"
    r"|carries the checked-out branch|reachable from (?:its |the )?checked-out branch",
    re.IGNORECASE,
)


def _documents_and_skills() -> list[str]:
    paths = [
        _README,
        ".devcontainer/remote-docker/README.md",
        *sorted(p.relative_to(_ROOT).as_posix() for p in (_ROOT / "docs").glob("*.md")),
        *sorted(p.relative_to(_ROOT).as_posix() for p in (_ROOT / _SKILLS).glob("*/SKILL.md")),
    ]
    assert len(paths) > 30, "the scan reads next to nothing"
    return paths


def test_the_scan_finds_a_statement_that_a_build_clones_this_checkout() -> None:
    for text in (
        "The local engine clones this checkout, and a remote one clones origin.",
        "The container works in a clone of this checkout.",
        "The commits reachable from the checked-out branch are in it.",
        "The local seed carries the checked-out branch only.",
        "from the Mac checkout on the local one",
    ):
        assert _CLONES_THIS_CHECKOUT.search(text), text
    assert not _CLONES_THIS_CHECKOUT.search("A remote engine clones origin at the ref.")


@pytest.mark.parametrize("relative", _documents_and_skills())
def test_a_statement_that_a_build_clones_this_checkout_names_the_pinned_exception(
    relative: str,
) -> None:
    unqualified = [
        block
        for block in blocks(_text(relative))
        if _CLONES_THIS_CHECKOUT.search(block) and "tool_ref" not in block
    ]

    assert unqualified == [], (
        f"{relative} says a build clones this checkout and does not say a profile that pins a "
        "`tool_ref` clones origin at the ref:\n" + "\n".join(unqualified)
    )


# ---------------------------------------------------------------------------
# docs/profiles.md: what a schema value gets
# ---------------------------------------------------------------------------


def test_the_profile_reference_quotes_what_a_schema_value_gets(tmp_path: Path) -> None:
    flat = collapse(_item_starting(_PROFILES, "- `schema`:"))
    newer = problems_of(tmp_path, changed(fixture_document(), (("schema",), SCHEMA_VERSION + 1)))
    wrong = problems_of(tmp_path, changed(fixture_document(), (("schema",), 0)))

    assert len(newer) == 1 and len(wrong) == 1
    assert f"`{newer[0]}`" in flat, "the page does not quote the message of a newer schema"
    assert f"`{wrong[0]}`" in flat, "the page does not quote the message of any other value"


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


def test_the_profile_reference_says_which_refs_need_dev_and_how_a_commit_is_given() -> None:
    flat = collapse(_section(_PROFILES, "### `tool_ref`"))

    assert f"`{tool_ref.RELEASE_PREFIX}<major>.<minor>.<patch>`" in flat
    assert flat.count("`DEV=1`") >= 3, "a branch, a commit and another tag each need DEV=1"
    assert "40 or 64 lower-case hexadecimal digits" in flat
    assert "`make profile-check PROFILE_FILE=<path>`" in flat, "the check that passes it"
    assert "`make build PROFILE=<name>` then refuses" in flat, "the build that refuses it"
    assert "(devcontainer.md#a-pinned-tool_ref)" in flat, "how DEV=1 is given is in one place"


def test_the_container_page_names_each_bundle_and_each_key_a_bundle_file_may_hold() -> None:
    """A bundle holds features, pipx tools and the customizations of the editor, so the page that
    defines the container names each bundle by its file and each of the three keys."""
    folder = _ROOT / ".devcontainer/bundles"
    keys = {
        key
        for path in sorted(folder.glob("*.json"))
        for key in json.loads(path.read_text(encoding="utf-8"))
    }
    flat = _flat(_CONTAINER_PAGE)

    assert keys == {"features", "pipx", "customizations"}
    for key in ("features", "pipx", "customizations.vscode"):
        assert f"`{key}`" in flat, f"the page does not name the key {key}"
    for path in sorted(folder.glob("*.json")):
        assert f"`{path.stem}` is " in flat, f"the page does not say what the {path.stem} bundle is"


def test_the_container_page_says_the_python_feature_installs_the_pipx_tools_of_the_bundles() -> (
    None
):
    flat = _flat(_CONTAINER_PAGE)

    assert "sets its `toolsToInstall` to the sorted union of the lists of the bundles" in flat
    assert '`installTools` to `"true"`' in flat
    assert "a key that two sources set to different values is refused naming both" in flat


def test_the_cache_page_says_a_commit_is_fetched_on_every_resolve() -> None:
    entry = _item_starting(
        "docs/environment-files.md", "- An entry is verified every time", "### The tool cache"
    )
    flat = collapse(entry)

    assert "is not written again" in flat
    assert "every branch and tag of origin on every resolve" in flat, "a commit pin fetches"
    assert "without fetching again" not in flat


def test_the_container_page_holds_the_refusals_the_cache_page_does_not() -> None:
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    assert "a name that is both a tag and a branch on origin" in flat
    assert "a commit that no branch or tag of origin reaches" in flat
    assert f"origin has no tag {tool_ref.FLOOR}" in flat
    assert "says what the resolver checks" not in flat, "the cache page says where, not what"


def test_the_profile_reference_says_every_kind_of_ref_is_detached_at_the_resolved_commit() -> None:
    flat = collapse(_section(_PROFILES, "### `tool_ref`"))

    assert "detaches the clone at the commit the resolver found" in flat
    assert "whether the ref is a tag, a branch or a commit" in flat


def test_the_profile_reference_says_the_two_rules_only_a_build_checks() -> None:
    rules = _section(_PROFILES, "## Cross-field rules")
    flat = collapse(rules)

    assert "needs the `aws` bundle" in flat
    assert "predates bundles" in flat or "no bundle files" in flat
    assert "(adr/0004-bundles-and-tool-ref.md)" in flat


# Four facts each have one home, and every other page points at it. A page that states one in full
# again is a second place to keep true, and the copies of it had drifted before this was a rule.
_PAGES = (
    [_README, ".devcontainer/remote-docker/README.md"]
    + sorted(path.relative_to(_ROOT).as_posix() for path in (_ROOT / "docs").glob("*.md"))
    + sorted(path.relative_to(_ROOT).as_posix() for path in (_ROOT / _ADR_DIRECTORY).glob("*.md"))
    + sorted(path.relative_to(_ROOT).as_posix() for path in (_ROOT / _SKILLS).glob("*/SKILL.md"))
)

# fact: (what states it in full, the pages that may hold it)
_ONE_HOME = {
    "the default bundles": (
        "`aws`, `azure`, `k8s` and `terraform`",
        {_PROFILES},
    ),
    "what a profile that leaves the bundles out does not get": (
        "no Python tool, no TypeScript and no ESLint",
        {_PROFILES},
    ),
    "what a plain devcontainer up installs": (
        "`devcontainer up` with no override installs neither",
        {_CONTAINER_PAGE},
    ),
    "the rule for a config with no bundles folder": (
        "lacks a feature that",
        {_PROFILES},
    ),
    "the rule for an EC2 engine": (
        "on an EC2 engine needs the `aws` bundle",
        {_PROFILES},
    ),
    "what a pinned build asks of this machine": (
        "the credential the seed writes for the clone is an https one",
        {_CONTAINER_PAGE},
    ),
}


@pytest.mark.parametrize("fact", sorted(_ONE_HOME))
def test_each_fact_the_bundle_and_pinned_build_documents_share_is_stated_in_one_page(
    fact: str,
) -> None:
    statement, homes = _ONE_HOME[fact]

    holders = {relative for relative in _PAGES if statement in _flat(relative)}

    assert holders == homes, (
        f"{fact!r} is stated in {sorted(holders)}, and its home is {sorted(homes)}"
    )


@pytest.mark.parametrize("relative", [_CONTAINER_PAGE, _ADR])
def test_the_pages_that_meet_the_two_build_rules_link_the_reference_that_holds_them(
    relative: str,
) -> None:
    assert "profiles.md#cross-field-rules" in _flat(relative)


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


_PINNED_BUILD_HOME = "`docs/devcontainer.md`, A pinned `tool_ref`"


def test_the_remote_skill_says_a_pinned_build_clones_origin_and_where_what_it_needs_is() -> None:
    entry = _block_that(_REMOTE, "`tool_ref`", "`DEV=1`", _PINNED_BUILD_HOME)
    flat = collapse(_text(_REMOTE))

    assert "origin" in entry
    assert "never set `DEV=1`" in flat, "the skill does not widen the gate on the operator's behalf"


def test_the_help_skill_names_the_pinned_build_and_dev_and_where_the_rest_is() -> None:
    entry = _block_that(_HELP, "`DEV=1`", "`tool_ref`", _PINNED_BUILD_HOME)

    assert "origin" in entry


@pytest.mark.parametrize("relative", [_LOCAL, _LIFECYCLE, _REMOTE, _HELP])
def test_no_skill_lists_what_a_pinned_build_asks_of_this_machine(relative: str) -> None:
    """The requirements are stated once, in the container page, and a skill points at them."""
    flat = _flat(relative)

    assert _PINNED_BUILD_HOME in flat, f"{relative} does not point at where a pinned build is"
    for restated in ("coreutils `timeout`", "(`gtimeout` on macOS)", "needs an `origin` remote"):
        assert restated not in flat, f"{relative} restates what the container page says"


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
        (
            "the default is what release 1.0.0 installed",
            (
                f"release `{tool_ref.FLOOR}` installed in every container",
                "other bundles are opt-in",
            ),
        ),
        ("the legacy layout", ("no `bundles` folder", "not by the name of a release")),
        ("schema stays", (f"`schema` stays `{SCHEMA_VERSION}`", "optional")),
        ("environment variables", (f"`{kit.BUNDLES_ENV}`", f"`{kit.TOOL_REF_ENV}`")),
        ("the selection key", ("`TOOL_REF`", "`PROFILE_REF`")),
        ("the one rule", ("always the checkout", "what the container is built from")),
        (
            "the trust boundary",
            ("`initializeCommand`", "`runArgs`", "`mounts`", "trusted exactly as", "not done"),
        ),
        ("DEV=1", ("`DEV=1`", "branch", "commit")),
        ("the release tag grammar", (f"`{tool_ref.RELEASE_PREFIX}<major>.<minor>.<patch>`",)),
        ("clones origin on every engine", ("every engine", "credential")),
        ("an https origin", ("an origin that is not an https URL is refused", "an ssh address")),
        ("resolved once, before anything exists", ("once per run", "before any volume exists")),
        (
            "the cache",
            (
                "keyed by the commit",
                "verified against the tree of its commit on every use",
                f"`{tool_ref.PARTIAL_PREFIX}<commit>`",
                f"`{tool_ref.LOCK_FILE}`",
                "`0700`",
            ),
        ),
        ("the export and ambiguity refusals", ("symlink", "submodule", "both a tag and a branch")),
        ("the floor", (f"`{SCHEMA_FIRST_RELEASE[SCHEMA_VERSION]}`", "`SCHEMA_FIRST_RELEASE`")),
        ("an ec2 engine needs aws", ("EC2", "`aws`", "never added")),
        (
            "the order of features",
            ("as a mapping", "installation by dependency", "changes nothing"),
        ),
        ("not recorded", ("(not recorded)", "rebuild")),
        (
            "the record is what the profile says",
            ("records what the profile says", "default bundles explicitly", "not an oversight"),
        ),
        ("what is not done", ("moved tag", "not the commit")),
        (
            "nothing pins a feature",
            (
                "Nothing pins a feature, `node` included",
                "each of its two features and each npm package is at `latest`",
                "pins the definition of the container and not the image",
            ),
        ),
        (
            "the base is the latest Ubuntu LTS",
            (
                "`mcr.microsoft.com/devcontainers/base:ubuntu`",
                "the latest Ubuntu LTS",
                "latest at build time",
                "(../devcontainer.md#versions)",
            ),
        ),
        (
            "npm is the one exception",
            (
                "`npmVersion`",
                "the npm that ships with Node",
                "to be revisited",
                "(../devcontainer.md#npm-is-the-one-that-ships-with-node)",
            ),
        ),
        (
            "a setting stays only if it is read",
            (
                "registered with a scope the machine settings honor",
                "a key the audit calls dead or ineffective",
                "(../devcontainer.md#audit-of-the-settings)",
            ),
        ),
        (
            "ci-pinned is frozen",
            (
                "`ci-pinned`",
                "frozen content of release 1.0.0",
                f"origin has no tag {tool_ref.FLOOR}",
            ),
        ),
    ]


@pytest.mark.parametrize(("decision", "words"), _decisions(), ids=[d for d, _ in _decisions()])
def test_the_record_carries_each_decision(decision: str, words: tuple[str, ...]) -> None:
    text = _section(_ADR, "## Decision") + _section(_ADR, "## Consequences")
    flat = collapse(text)

    missing = [word for word in words if word not in flat]
    assert missing == [], f"the record does not carry {decision!r}: it lacks {missing}"


# What a pinned ref is trusted with: the override carries every key of its devcontainer.json, so the
# host-side keys run on this machine. A page that says the ref controls only what goes into the
# container, or that a pinned build changes in "these ways and no others", says what is not so.
_TRUST_CLAIMS = ("controls only what goes into the container", "in these ways and no others")


@pytest.mark.parametrize("relative", [_ADR, _CONTAINER_PAGE, _PROFILES, _README])
@pytest.mark.parametrize("claim", _TRUST_CLAIMS)
def test_no_page_says_a_ref_controls_only_what_goes_into_the_container(
    relative: str, claim: str
) -> None:
    assert claim not in _flat(relative), f"{relative} says {claim!r}, which the override refutes"


def test_the_container_page_names_the_host_side_keys_a_pinned_ref_is_trusted_with() -> None:
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    for key in ("`initializeCommand`", "`runArgs`", "`mounts`"):
        assert key in flat, (
            f"the container page does not name {key} among what a ref is trusted with"
        )
    assert "trusted exactly as this checkout's own `.devcontainer/` is" in flat
    assert "(adr/0004-bundles-and-tool-ref.md)" in flat, "the page does not link the decision"


def test_the_container_page_says_the_node_bundle_is_at_latest_and_pins_nothing() -> None:
    flat = _flat(_CONTAINER_PAGE)

    assert "pinned to an exact release" not in flat, "no feature is pinned to a release"
    assert "each feature and each npm package at `latest` ([Versions](#versions))" in flat


def test_the_profile_reference_names_the_two_tools_of_the_node_bundle_and_no_third() -> None:
    (item,) = [
        block
        for block in blocks(_section(_PROFILES, "### `bundles`"))
        if block.startswith("- `node`:")
    ]
    flat = collapse(item)

    assert "TypeScript and ESLint, as `tsc` and `eslint`" in flat
    assert kit.BUNDLE_COMMANDS["node"] == ("tsc", "eslint"), "the probe looks for these two"


def test_the_profile_reference_splits_the_two_build_rules_and_links_the_frozen_check() -> None:
    rules = collapse(_section(_PROFILES, "## Cross-field rules"))
    ci_pinned = collapse(_item_starting(_PROFILES, "- `ci-pinned`", "## Building a profile in CI"))

    assert "A container on an EC2 engine needs the `aws` bundle" in rules
    assert "A config with no `bundles` folder predates bundles" in rules
    assert "the ids without their version tags" in rules
    assert "frozen content of that release" in ci_pinned
    assert "adr/0004-bundles-and-tool-ref.md#consequences" in ci_pinned
    assert "(#cross-field-rules)" in ci_pinned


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
