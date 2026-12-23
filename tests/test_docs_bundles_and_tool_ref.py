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
from test_build_tools import _commands_a_pinned_reopen_asks_for

_ROOT = find_root(Path(__file__).resolve().parent)

_README = "README.md"
_KIT_PAGE = "docs/gd-kit.md"
_PROFILES = "docs/profiles.md"
_CONTAINER_PAGE = "docs/devcontainer.md"
_RUNBOOK = "docs/environment-setup.md"
_REMOTE_DOCKER_README = ".devcontainer/remote-docker/README.md"
_ADR_DIRECTORY = "docs/adr"
_ADR = f"{_ADR_DIRECTORY}/0004-bundles-and-tool-ref.md"
_PROFILE_ADR = f"{_ADR_DIRECTORY}/0003-profiles.md"
_REMOVAL_ADR = f"{_ADR_DIRECTORY}/0005-remove-opencode.md"
_SKILLS_REMOVAL_ADR = f"{_ADR_DIRECTORY}/0006-remove-the-skills-targets.md"
_SKILLS = ".agents/skills"
_LOCAL = f"{_SKILLS}/gd-container-local/SKILL.md"
_LIFECYCLE = f"{_SKILLS}/gd-container-lifecycle/SKILL.md"
_REMOTE = f"{_SKILLS}/gd-container-remote/SKILL.md"
_HELP = f"{_SKILLS}/gd-help/SKILL.md"
_HELP_SNAPSHOT = "tests/data/make-help.txt"
_CODE = ".claude/plugins/devcontainer/scripts/devcontainer_config"

_ADR_SECTIONS = ("## Status", "## Context", "## Decision", "## Consequences")

# The release that records bundles and removes the second agent, which the documents name where
# they say what a release before it did. It is written once here, so a sentence that names another
# number fails against it, and renumbering the release moves one line of this file and shows every
# sentence to reword.
_RELEASE = "2.0.0"

# The one release whose `skills-install` made the link in the skill folder of Claude Code. Every
# release from 0.2.0 on prints that Claude Code installs the roster from the plugin and makes
# nothing, so the record of the removal and the upgrade note name this release, and a sentence that
# names another one is wrong.
_RELEASE_OF_THE_CLAUDE_LINK = "0.1.0"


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


def _sentences_that_hold(text: str, anchor: str) -> list[str]:
    """Each sentence of `text`, read with its line breaks collapsed, that holds `anchor`."""
    return [s for s in re.split(r"(?<=[.!?])\s+", collapse(text)) if anchor in s]


def _sentence_that_holds(relative: str, anchor: str) -> str:
    """The one sentence of the file that holds `anchor`."""
    found = _sentences_that_hold(_text(relative), anchor)
    assert len(found) == 1, f"{relative} has {len(found)} sentences that hold {anchor!r}"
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


_UPGRADE = f"## Upgrading from a release before {_RELEASE}"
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


@pytest.mark.parametrize(
    "relative", [_README, _RUNBOOK, "docs/environment-files.md", _REMOTE_DOCKER_README]
)
def test_each_list_of_prerequisites_names_the_timeout_a_pinned_run_needs_and_links_the_home(
    relative: str,
) -> None:
    """The list names what to install and for whom, a profile that sets `tool_ref`, and links the
    page that says which runs make the call: a build, a rebuild, an `up` and a reopen all do, so a
    list that said "a build" or "a build or a reopen" would leave two of them out."""
    flat = _flat(relative)

    assert "`timeout`" in flat and "`gtimeout`" in flat
    assert "`brew install coreutils`" in flat
    assert "devcontainer.md#a-pinned-tool_ref)" in flat, "it does not link what a pinned build is"
    assert "a profile that sets `tool_ref`" in flat.lower(), "it does not say whom it is for"
    assert "a build of a profile that sets `tool_ref`" not in flat.lower(), (
        "the list still says that only a build needs it"
    )
    assert "a build or a reopen of a profile that sets `tool_ref`" not in flat.lower(), (
        "the list says again which runs make the call, which the container page says"
    )


def test_the_container_page_says_what_a_pinned_reopen_needs_as_the_code_asks_for_it() -> None:
    """The commands come from `rdc_require_tool_config`, which `rdc_reopen` calls, so the sentence
    cannot part from the code: git and python3 are asked for by name, and the resolver it runs is
    bounded by `timeout` or `gtimeout`."""
    entry = _item_starting(_CONTAINER_PAGE, "- The `reopen` target", "### A pinned `tool_ref`")
    flat = collapse(entry)

    for command in _commands_a_pinned_reopen_asks_for():
        assert command in flat, f"a pinned reopen asks for {command}, which the page does not say"
    assert "`gtimeout`" in flat
    assert "needs origin to answer" in flat


def test_the_container_page_says_each_refusal_names_the_command_that_ran_and_what_dev_is() -> None:
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    assert "Each of those refusals names the command that ran" in flat
    assert "says to run the same command with `DEV=1`" in flat


@pytest.mark.parametrize("relative", [_CONTAINER_PAGE, _README, _LOCAL, _REMOTE])
def test_a_profile_built_with_dev_needs_it_on_every_later_up_and_reopen_is_said_where_it_is_read(
    relative: str,
) -> None:
    flat = _flat(relative)

    assert "needs `DEV=1` on every later `up` and `reopen`" in flat, (
        f"{relative} does not say that a run that resolves the ref again is given `DEV=1` too"
    )


def test_the_readme_says_up_and_reopen_need_git_and_python3_for_a_pinned_profile() -> None:
    flat = _flat(_README)

    assert "and `reopen` need git and python3 for it as a build does" in flat
    assert "also needs git and python3 here, as a build does" in _text(_HELP_SNAPSHOT), (
        "`make help` no longer says it, so the README is not saying what the code lists"
    )


def test_the_local_skill_does_not_call_a_pinned_reopen_usable_and_says_what_it_needs() -> None:
    flat = _flat(_LOCAL)
    entry = collapse(
        _item_starting(_LOCAL, "- A container exists, is running, and answers the stage 2 probe")
    )

    assert "already usable" not in flat
    assert "git, python3, `timeout` and an origin that answers" in entry
    assert "It refuses a password in the URL of origin" in entry
    assert "names `make reopen PROFILE=<name>`" in entry
    assert _PINNED_BUILD_HOME in entry, "it does not say where what a pinned run asks is"
    assert "the remedy names the command that ran" in flat


def test_the_remote_skill_has_the_operator_run_the_command_that_ran_and_not_make_build() -> None:
    flat = _flat(_REMOTE)

    assert flat.count("re-run the command that ran") == 2, (
        "the remedies of a password in origin and of a ref are for a build, a rebuild, an `up` "
        "and a reopen alike"
    )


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


def test_the_upgrade_note_says_what_the_release_asks_of_an_upgrader_and_links_each_home() -> None:
    """Four things break an upgrade that nobody was told of, and each is said where it is held."""
    note = _section(_RUNBOOK, _UPGRADE)
    asks = [b for b in blocks(note.split("\n### ", 1)[0]) if b.startswith("- ")]
    record = f"adr/{Path(_REMOVAL_ADR).name}"
    skills_record = f"adr/{Path(_SKILLS_REMOVAL_ADR).name}"

    assert len(asks) == 4, f"the note opens with {len(asks)} things it asks, not four"
    removed_section, old_link, claude_link, fewer_tools = asks
    assert f"({record}#consequences)" in removed_section
    assert "pin of gd-kit" in removed_section, "the pin moves in the same change as the edit"
    assert f"({record}#decision)" in old_link
    assert "by hand" in old_link
    assert "`~/.claude/skills/general-dev-skills`" in claude_link
    assert "by hand" in claude_link
    assert f"({skills_record}#consequences)" in claude_link
    assert "(profiles.md#bundles)" in fewer_tools
    anchors = _anchors(_REMOVAL_ADR)
    assert {"consequences", "decision"} <= anchors, "the record has no heading to link to"
    assert "consequences" in _anchors(_SKILLS_REMOVAL_ADR), "the record has no heading to link to"
    restated = [
        command
        for commands in kit.BUNDLE_COMMANDS.values()
        for command in commands
        if f"`{command}`" in "\n".join(asks)
    ]
    assert restated == [], f"the note names {restated}, which the profile reference holds"


# Each sentence that says which release a fact is about, by the file and a phrase of the sentence
# that is not the number. The phrase finds the sentence and the number is `_RELEASE`, so a sentence
# changed to another release, or one that is moved out from under its phrase, fails here. A phrase
# is words and not a line number, so a document that is reflowed around it keeps passing. The
# heading of the upgrade note is pinned by `_UPGRADE`.
_SENTENCES_THAT_NAME_THE_RELEASE = [
    (_README, "need one rebuild"),
    (_PROFILES, "a `tool_ref` older than release"),
    (_PROFILES, "both mean no ref"),
    (_PROFILES, "Not recorded: the variable is not there"),
    (_RUNBOOK, "is a breaking change"),
    (_RUNBOOK, "pin of gd-kit"),
    (_RUNBOOK, "records no bundles and no `tool_ref`"),
    (_RUNBOOK, "or a later one sets in every container"),
    (_CONTAINER_PAGE, "has neither variable"),
    (_ADR, "(1.0.0 and 1.0.1), records no bundles"),
    (_REMOVAL_ADR, "every container held two coding agents"),
    (_REMOVAL_ADR, "This is a breaking change, released as"),
    (_SKILLS_REMOVAL_ADR, "This is a breaking change, released as"),
    (_SKILLS_REMOVAL_ADR, "three make targets"),
    (_LIFECYCLE, "records no bundles and prints"),
    (f"{_SKILLS}/gd-profile-apply/SKILL.md", "which is one built before bundles were recorded"),
    (f"{_SKILLS}/gd-profile-create/SKILL.md", "which is one of any release"),
    (f"{_SKILLS}/gd-profile-doctor/SKILL.md", "A container that records no bundles"),
    (f"{_SKILLS}/gd-profile-doctor/SKILL.md", "or a line such as `FAIL no bundle azure"),
    (f"{_CODE}/profile_state.py", "which the state holds as None"),
    (f"{_CODE}/profile_verify.py", "is told the same, since only a rebuild records them"),
]


@pytest.mark.parametrize(
    ("relative", "anchor"),
    _SENTENCES_THAT_NAME_THE_RELEASE,
    ids=[f"{relative}: {anchor}" for relative, anchor in _SENTENCES_THAT_NAME_THE_RELEASE],
)
def test_each_sentence_that_names_the_release_names_the_one_release(
    relative: str, anchor: str
) -> None:
    sentence = _sentence_that_holds(relative, anchor)

    assert _RELEASE in sentence, f"{relative} says {sentence!r}, which does not name {_RELEASE}"


_SENTENCES_THAT_NAME_THE_RELEASE_OF_THE_CLAUDE_LINK = [
    (_SKILLS_REMOVAL_ADR, "made a link in the skill folder of Claude Code"),
    (_RUNBOOK, "made it for Claude Code"),
]


@pytest.mark.parametrize(
    ("relative", "anchor"),
    _SENTENCES_THAT_NAME_THE_RELEASE_OF_THE_CLAUDE_LINK,
    ids=[
        f"{relative}: {anchor}"
        for relative, anchor in _SENTENCES_THAT_NAME_THE_RELEASE_OF_THE_CLAUDE_LINK
    ],
)
def test_each_sentence_that_says_which_release_made_the_claude_link_names_that_release(
    relative: str, anchor: str
) -> None:
    sentence = _sentence_that_holds(relative, anchor)

    assert _RELEASE_OF_THE_CLAUDE_LINK in sentence, (
        f"{relative} says {sentence!r}, which does not name {_RELEASE_OF_THE_CLAUDE_LINK}"
    )


def test_the_sentence_finder_tells_a_sentence_of_this_release_from_one_of_another() -> None:
    right = (
        f"One. A container built before bundles, by any release before {_RELEASE}, has none. End."
    )
    wrong = right.replace(_RELEASE, "9.9.9")

    (found,) = _sentences_that_hold(right, "A container built before bundles")
    (other,) = _sentences_that_hold(wrong, "A container built before bundles")

    assert _RELEASE in found and _RELEASE not in other
    assert _sentences_that_hold(right, "no such phrase") == []


# ---------------------------------------------------------------------------
# docs/profiles.md: what the default leaves out of what release 1.0.x installed
# ---------------------------------------------------------------------------

_RELEASE_1_FEATURES = "tests/data/devcontainer-v1.0.0-features.json"
_BUNDLE_FILES = ".devcontainer/bundles"


def _release_1_options(feature: str) -> dict[str, object]:
    """The options release 1.0.0 gave the feature `feature`, named without its tag."""
    golden: object = json.loads(_text(_RELEASE_1_FEATURES))
    assert isinstance(golden, dict)
    found = [value for key, value in golden.items() if key.rpartition(":")[0] == feature]
    assert len(found) == 1, f"release 1.0.0 holds {len(found)} features named {feature}"
    assert isinstance(found[0], dict)
    return found[0]


def _bundled_pipx_tools() -> set[str]:
    tools: set[str] = set()
    for path in sorted((_ROOT / _BUNDLE_FILES).glob("*.json")):
        pipx = json.loads(path.read_text(encoding="utf-8")).get("pipx", [])
        tools.update(str(tool) for tool in pipx)
    return tools


def test_the_profile_reference_says_what_the_default_does_not_carry_over() -> None:
    """The default is the four bundles of release 1.0.0, which is not all that release installed.

    The tools and the versions are read from the golden of that release, and from the bundle files
    for the bundles they went to, so a tool that moves, or a bundle that gains one, fails here."""
    flat = collapse(_section(_PROFILES, "### `bundles`"))
    python = _release_1_options("ghcr.io/devcontainers/features/python")
    node = _release_1_options("ghcr.io/devcontainers/features/node")
    installed = str(python["toolsToInstall"]).split(",")
    bundled = _bundled_pipx_tools()
    replaced = [tool for tool in installed if tool not in bundled]
    carried = [tool for tool in installed if tool in bundled]

    assert kit.BUNDLE_COMMANDS["gcp"] == ("gcloud",), "the carried tool is the one the bundle holds"
    assert "That release and 1.0.1 installed more in every container: `gcloud`" in flat
    assert "`gcloud` is in the `gcp` bundle." in flat
    for tool in installed:
        assert f"`{tool}`" in flat, f"the reference does not name {tool}, which release 1.0.0 held"
    assert "ruff" in bundled and "adds `ruff`, which replaces" in flat
    after = flat.split("which replaces", 1)[1].split(". ", 1)[0]
    assert all(f"`{tool}`" in after for tool in replaced), f"{replaced} are in no bundle now"
    assert not any(f"`{tool}`" in after for tool in carried), f"{carried} are in a bundle"
    assert f"Python {python['version']}" not in flat, (
        "the reference page leaves history to the note"
    )
    upgrade = collapse(_section(_RUNBOOK, _UPGRADE))
    assert f"Python {python['version']}" in upgrade and f"Node {node['version']}" in upgrade


def _tools_the_kit_records_for_release_1() -> set[str]:
    """The tools that the comment above `LEGACY_LAYOUT_COMMANDS` in `gd_kit.profile.bundles` says
    the Python feature of release 1.0.0 installs in every container, as `installs <list> in every
    container`."""
    lines = Path(kit.__file__).read_text(encoding="utf-8").splitlines()
    end = next(i for i, line in enumerate(lines) if line.startswith("LEGACY_LAYOUT_COMMANDS"))
    start = end
    while start > 0 and lines[start - 1].startswith("#"):
        start -= 1
    comment = collapse(" ".join(line.lstrip("#") for line in lines[start:end]))
    found = re.search(r"Python feature installs (.+?) in every container", comment)
    assert found is not None, f"the comment above LEGACY_LAYOUT_COMMANDS says {comment!r}"
    return set(re.split(r", | and ", found.group(1)))


def test_the_tools_the_profile_reference_names_for_release_1_are_the_ones_it_installed() -> None:
    """The sentence names the tools by backticks, each of which a mutation can drop without any
    other sentence of the section noticing, since the `python` bundle names several of them too.
    They are read against the golden of release 1.0.0 and against the list the kit records."""
    python = _release_1_options("ghcr.io/devcontainers/features/python")
    installed = set(str(python["toolsToInstall"]).split(","))
    sentence = _sentence_that_holds(_PROFILES, "installed more in every container")

    assert set(re.findall(r"`([^`]+)`", sentence)) == {"gcloud", *installed}
    assert _tools_the_kit_records_for_release_1() == installed


def test_the_comment_of_the_kit_is_read_for_the_tools_it_records() -> None:
    assert {"flake8", "pylint", "aws-sso-util"} <= _tools_the_kit_records_for_release_1()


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


def test_the_container_page_says_a_password_in_origin_is_refused_and_what_is_allowed() -> None:
    """The rule is said once, where origin is explained, and says what it leaves alone."""
    entry = _item_starting(
        _CONTAINER_PAGE,
        "- A password in the URL of origin is refused",
        "### A pinned `tool_ref`",
    )
    flat = collapse(entry)

    assert "a build and a rebuild, pinned or not, on every engine" in flat
    assert "a reopen of a pinned profile" in flat
    assert "exit code 1" in flat and "before the resolver is asked" in flat
    assert "`git remote set-url origin`" in flat, "the fix is named, once, by its command"
    assert "no part of the URL" in flat, "a message never shows the user-info"
    assert "text after the first `:` of the user-info" in flat
    assert "A user name alone" in flat
    assert "credential helper" in flat and "supply" in flat, "what a user name alone needs"
    assert "A token never belongs in the URL" in flat


def test_the_container_page_no_longer_says_a_password_in_origin_goes_to_a_private_file() -> None:
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    for gone in (
        "password in the URL of origin is read from a private file",
        "`user:token`",
        "password position",
        "a token goes in",
    ):
        assert gone not in flat, f"the page still says {gone!r}"


@pytest.mark.parametrize("relative", [_ADR, _LOCAL, _REMOTE])
def test_each_page_that_lists_what_a_build_refuses_names_a_password_in_origin_and_links_the_rule(
    relative: str,
) -> None:
    flat = _flat(relative)

    assert "holds a password" in flat or "holds no password" in flat, (
        f"{relative} lists what a build refuses and says nothing of a password in origin"
    )
    assert "devcontainer.md#a-pinned-tool_ref" in flat or _PINNED_BUILD_HOME in flat, (
        f"{relative} does not say where the rule is"
    )


def test_the_container_page_lists_the_docker_context_commands_among_those_that_refuse() -> None:
    """The page says that every command that reads origin refuses a password, and the name of the
    repository that a docker context carries is read from origin, so those commands are named in
    that list, with what makes the name (tests/test_origin_password_slug.py holds the behavior)."""
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    assert "every command that names the docker context of an instance" in flat
    assert "the last segment of the path of the URL" in flat
    assert "an origin with no path is refused too" in flat


def test_the_container_page_says_up_resolves_before_it_starts_a_container_or_pushes() -> None:
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    assert "`up` asks the resolver before it starts a container that exists or pushes" in flat
    assert "so a refusal leaves both undone" in flat


def test_the_container_page_says_a_pinned_build_asks_for_no_lockfile_and_why() -> None:
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    assert "passes `--no-lockfile` to `devcontainer up`" in flat
    assert "writes no `devcontainer-lock.json` into the export" in flat
    assert "refuses an export that holds one as changed" in flat


def test_the_container_page_says_how_every_kind_of_ref_is_cloned_and_detached() -> None:
    """How the seed clones a pinned ref is said once, where a pinned build is, and the profile
    reference links it."""
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    assert "A tag or a branch is cloned with `git clone --branch <ref>`" in flat
    assert "a commit is cloned by no name" in flat
    assert "Each is then detached at the commit the resolver found" in flat


def test_the_profile_reference_says_the_clone_is_detached_and_links_how_it_is_made() -> None:
    flat = collapse(_section(_PROFILES, "### `tool_ref`"))

    assert "is a clone with `HEAD` detached and never on a branch" in flat, (
        "the guard's reading of the clone needs that said where the guard's consequence is"
    )
    assert "(devcontainer.md#a-pinned-tool_ref) says how a build clones it" in flat


def test_the_profile_reference_says_the_two_rules_only_a_build_checks() -> None:
    rules = _section(_PROFILES, "## Cross-field rules")
    flat = collapse(rules)

    assert "needs the `aws` bundle" in flat
    assert "predates bundles" in flat or "no bundle files" in flat
    assert "(adr/0004-bundles-and-tool-ref.md)" in flat


# Four facts each have one home, and every other page points at it. A page that states one in full
# again is a second place to keep true, and the copies of it had drifted before this was a rule.
_PAGES = (
    [_README, _REMOTE_DOCKER_README]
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
        "none of the tools of the `python` bundle, no TypeScript and no ESLint",
        {_PROFILES},
    ),
    "what the default does not carry over from release 1.0.x": (
        "adds `ruff`, which replaces",
        {_PROFILES},
    ),
    "what release 1.0.x built on": (
        "built on Ubuntu 24.04 with Python 3.14 and Node 25",
        {_RUNBOOK},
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
    "what a reopen of a pinned profile needs": (
        "The call needs origin to answer, and git, python3 and",
        {_CONTAINER_PAGE},
    ),
    "which runs of a pinned profile need the timeout": (
        "all make the call, so all four need it",
        {_CONTAINER_PAGE},
    ),
    "that a password in the URL of origin is refused": (
        "A password in the URL of origin is refused by every command that reads origin",
        {_CONTAINER_PAGE},
    ),
    "that a token never belongs in the URL of origin": (
        "A token never belongs in the URL",
        {_CONTAINER_PAGE},
    ),
    "that the engine VM's Ubuntu is not the container's": (
        "is independent of the container base image",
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


_ENGINE_REQUIREMENTS = ("ec2-requirements.md", "azure-requirements.md", "gcp-requirements.md")


def test_the_versions_section_ends_by_saying_the_engine_vms_ubuntu_is_not_the_containers() -> None:
    """The one sentence names no release, because the requirements pages hold the number."""
    own_text = _section(_CONTAINER_PAGE, "## Versions").split("\n### ", 1)[0]
    sentence = _sentence_that_holds(_CONTAINER_PAGE, "is independent of the container base image")
    visible = re.sub(r"\]\([^)]*\)", "]", sentence)

    assert sentence in blocks(own_text)[-1], "it is not the last item of the section"
    for page in _ENGINE_REQUIREMENTS:
        assert f"({page})" in sentence, f"the sentence does not link {page}"
        assert (_ROOT / "docs" / page).is_file(), f"docs/{page} does not exist"
    assert "newer Ubuntu runs on an older host" in sentence
    assert re.search(r"\b\d+(?:\.\d+)*\b", visible) is None, (
        f"the sentence names a number: {visible}"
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


def test_the_versions_section_says_feature_tools_are_not_checked_against_a_signature() -> None:
    """The two Dockerfile steps check a signature against a key they pin, and a feature's tools are
    installed by the feature, so this repository's code checks none of them."""
    versions = _section(_CONTAINER_PAGE, "## Versions").split("\n### ", 1)[0]
    dockerfile = (_ROOT / ".devcontainer/Dockerfile").read_text(encoding="utf-8")
    found = _sentences_that_hold(versions, "not checked against a signature")
    assert len(found) == 1, f"the section has {len(found)} sentences that say it"
    sentence = found[0]

    for tool in ("gws", "eslint", "typescript"):
        assert f"`{tool}`" in sentence, f"the sentence does not name {tool}"
        assert tool not in dockerfile.lower(), f"a step of the Dockerfile installs {tool}"
    assert "by this repository's code" in sentence
    assert "gpg --batch --verify" in dockerfile and "signed-by=" in dockerfile
    assert "the two Dockerfile steps above" in sentence, "it says which two steps check one"


# How the build refuses a TOOL_RESOLVE_TIMEOUT: the one pattern a value has to match.
_TIMEOUT_PATTERN = re.compile(r'"\$\{TOOL_RESOLVE_TIMEOUT:-\}" =~ (\S+) \]\]')


def test_the_container_page_lists_only_values_of_the_resolve_timeout_the_script_refuses() -> None:
    script = (_ROOT / ".devcontainer/remote-docker/container.sh").read_text(encoding="utf-8")
    (pattern,) = _TIMEOUT_PATTERN.findall(script)
    item = collapse(
        _item_starting(_CONTAINER_PAGE, "- `TOOL_RESOLVE_TIMEOUT`", "### A pinned `tool_ref`")
    )
    (refused,) = re.findall(r"any other value \(([^)]*)\)", item)
    values = re.findall(r"`([^`]+)`", refused)

    assert "no leading zero" in item, "the script refuses a number that starts with a zero"
    assert "010" in values and len(values) >= 3
    assert all(re.fullmatch(pattern[1:-1], value) is None for value in values), values
    assert re.fullmatch(pattern[1:-1], "120"), "and the default is one it accepts"


def test_the_container_page_gives_each_meaning_of_none_by_option() -> None:
    """`none` means two things: npm is left as Node ships it, and minikube is not installed."""
    flat = _flat(_CONTAINER_PAGE)
    k8s = json.loads(_text(f"{_BUNDLE_FILES}/k8s.json"))["features"]
    (options,) = [value for key, value in k8s.items() if "kubectl-helm-minikube" in key]

    assert options["minikube"] == "none"
    assert "`none` marks an option that adds nothing: for `npmVersion` it leaves npm as" in flat
    assert "and for `minikube` it skips minikube" in flat


def test_the_feature_contents_golden_records_only_extensions_that_a_source_excludes() -> None:
    """The golden says which extensions a feature adds only where a source excludes one, so the
    sentence that describes it says that and not that it records every extension a feature adds."""
    recorded = {
        extension
        for extensions in json.loads(_text("tests/data/feature-contents.json"))[
            "extensions"
        ].values()
        for extension in extensions
    }
    excluded: set[str] = set()
    sources = [".devcontainer/devcontainer.json"] + [
        path.relative_to(_ROOT).as_posix()
        for path in sorted((_ROOT / _BUNDLE_FILES).glob("*.json"))
    ]
    for source in sources:
        vscode = json.loads(_text(source)).get("customizations", {}).get("vscode", {})
        excluded.update(e.removeprefix("-") for e in vscode.get("extensions", []) if e[:1] == "-")

    assert recorded <= excluded, f"{sorted(recorded - excluded)} are not excluded by any source"
    assert "the extensions it adds that a source excludes" in _flat(_CONTAINER_PAGE)


def test_the_record_says_what_a_config_from_before_bundles_builds_and_what_it_refuses() -> None:
    flat = collapse(_section(_ADR, "## Consequences"))

    assert "A config from before bundles, which is that of release 1.0.0 or 1.0.1" in flat
    assert "has no bundle files and no gated step" in flat
    assert "(../profiles.md#bundles)" in flat, "what those releases installed is said there"
    assert "refuses every other selection, `aws` alone, `gcp` alone and `[]` included" in flat
    assert "No release is such a config" in flat, "a bundles folder with an ungated Dockerfile"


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
