"""The documents and skills say what the bundles and the pinned tool ref do, and the
decision record carries the reasons once.

The profile reference, the container page and the runbook were written with the code of
bundles and `tool_ref`. These cases hold what was left for the last unit to the code it
describes, the way the other document tests do:

- `docs/gd-kit.md` names the `bundles` module and every name it exports, each read from
  the module;
- the README says the tools of a bundle are there by bundle and where a profile chooses
  them;
- the runbook's upgrade note is for every release before bundles were recorded, says
  what the one rebuild removes and what to run first, and quotes, exactly, what such a
  container prints, which `tests/test_documents_quote_what_profile_diff_prints.py` reads
  from the code;
- the profile reference quotes the two messages a `schema` value gets, which the
  validator prints;
- the profile reference states what the unpushed-work guard does with a clone at a tag,
  which `tests/test_workspace_guard_pinned_clone.py` proves;
- the container skills name a bundle or `tool_ref` change as a reason to rebuild, the
  pinned build, `DEV=1` and the coreutils `timeout` it needs, each of which `make help`
  and the build know;
- `docs/adr/0004-bundles-and-tool-ref.md` has the sections of a record, carries each
  decision, links the documents that hold the detail, and is linked from where the other
  records are, and no document sentence the earlier record held is left untrue by it.

The cases read files and run nothing but the code that holds the names.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from build_support import lib_constant
from devcontainer_config import override_config, tool_ref
from devcontainer_config.profile_checks import BundleCheck
from devcontainer_config.repo import find_root
from gd_kit.profile import bundles as kit
from gd_kit.profile.model import SCHEMA_VERSION, TOOL_REF_FLOOR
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
_SKILLS_REMOVAL_ADR = f"{_ADR_DIRECTORY}/0006-remove-the-skills-targets.md"
_SKILLS = ".agents/skills"
_LOCAL = f"{_SKILLS}/gd-container-local/SKILL.md"
_LIFECYCLE = f"{_SKILLS}/gd-container-lifecycle/SKILL.md"
_REMOTE = f"{_SKILLS}/gd-container-remote/SKILL.md"
_HELP = f"{_SKILLS}/gd-help/SKILL.md"
_HELP_SNAPSHOT = "tests/data/make-help.txt"
_CODE = ".claude/plugins/devcontainer/scripts/devcontainer_config"
_BUNDLE_FILES = ".devcontainer/bundles"

_ADR_SECTIONS = ("## Status", "## Context", "## Decision", "## Consequences")

# The release that records bundles, which the documents name where they say what a
# release before it did. It is written once here, so a sentence that names another
# number fails against it, and renumbering the release moves one line of this file and
# shows every sentence to reword.
_RELEASE = "2.0.0"

# The release that raised the floor of `tool_ref` to `_RELEASE`, so a config of an
# earlier release is refused. The upgrade note of the floor names it, and the README
# links that note.
_FLOOR_RELEASE = "3.0.0"

# The one release whose `skills-install` made the link in the skill folder of Claude
# Code. Every release from 0.2.0 on prints that Claude Code installs the roster from the
# plugin and makes nothing, so the record of the removal and the upgrade note name this
# release, and a sentence that names another one is wrong.
_RELEASE_OF_THE_CLAUDE_LINK = "0.1.0"


def _text(relative: str) -> str:
    path = _ROOT / relative
    assert path.is_file(), f"{relative} does not exist"
    return path.read_text(encoding="utf-8")


def _flat(relative: str) -> str:
    return collapse(_text(relative))


def _block_that(relative: str, *needles: str) -> str:
    """The one block of the document that holds every needle."""
    found = [
        block for block in blocks(_text(relative)) if all(n in block for n in needles)
    ]
    assert len(found) == 1, f"{relative} has {len(found)} blocks that hold {needles}"
    return found[0]


def _sentences_that_hold(text: str, anchor: str) -> list[str]:
    """Each sentence of `text`, read with its line breaks collapsed, that holds
    `anchor`."""
    return [s for s in re.split(r"(?<=[.!?])\s+", collapse(text)) if anchor in s]


def _sentence_that_holds(relative: str, anchor: str) -> str:
    """The one sentence of the file that holds `anchor`."""
    found = _sentences_that_hold(_text(relative), anchor)
    assert len(found) == 1, (
        f"{relative} has {len(found)} sentences that hold {anchor!r}"
    )
    return found[0]


def _item_starting(relative: str, start: str, after: str = "") -> str:
    """The one block of the document, after the heading `after`, that starts with
    `start`."""
    text = _text(relative)
    assert after in text, f"{relative} has no {after}"
    found = [b for b in blocks(text[text.index(after) :]) if b.startswith(start)]
    assert len(found) == 1, f"{relative} has {len(found)} blocks that start {start!r}"
    return found[0]


def _section(relative: str, heading: str) -> str:
    """The text of `heading`, up to the next heading of its own level or a higher
    one."""
    level = len(heading) - len(heading.lstrip("#"))
    text = _text(relative)
    assert f"\n{heading}\n" in text, f"{relative} has no heading {heading}"
    start = text.index(f"\n{heading}\n") + 1
    following = re.search(
        rf"^#{{1,{level}}} ", text[start + len(heading) :], re.MULTILINE
    )
    end = start + len(heading) + following.start() if following else len(text)
    return text[start:end]


def _anchor_of(heading: str) -> str:
    """The anchor GitHub gives `heading`, a line that starts with `#`."""
    title = heading.lstrip("#").strip().replace("`", "").lower()
    return re.sub(r"\s", "-", re.sub(r"[^a-z0-9 _-]", "", title))


def _anchors(relative: str) -> set[str]:
    """The anchor GitHub gives each heading of the document."""
    return {
        _anchor_of(line)
        for line in _text(relative).splitlines()
        if line.startswith("#")
    }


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


def test_the_readme_says_where_a_profile_chooses_tools_and_image_release() -> None:
    entry = _block_that(_README, "`bundles`", "`tool_ref`", "choose")

    assert "(docs/profiles.md#bundles)" in entry
    assert "(docs/profiles.md#tool_ref)" in entry


def test_the_readme_layout_says_what_the_devcontainer_folder_holds_by_bundle() -> None:
    entry = _item_starting(_README, "- `.devcontainer/`:", after="## Layout")

    assert "bundle" in entry


def test_the_readme_leaves_what_a_bundle_holds_to_the_profile_reference() -> None:
    readme = _text(_README)

    for command in kit.BUNDLE_COMMANDS["node"]:
        assert f"`{command}`" not in readme, (
            "the README repeats what docs/profiles.md holds"
        )


# ---------------------------------------------------------------------------
# docs/environment-setup.md: the upgrade note quotes what the code prints
# ---------------------------------------------------------------------------


_UPGRADE = f"## Upgrading from a release before {_RELEASE}"
_FLOOR_UPGRADE = f"## Upgrading from a release before {_FLOOR_RELEASE}"
_NOT_RECORDED = "### A container built before bundles were recorded"


def test_the_upgrade_note_is_for_every_release_before_bundles_were_recorded() -> None:
    flat = collapse(_section(_RUNBOOK, _UPGRADE))

    assert "1.0.0 and 1.0.1" in flat, (
        "a container of release 1.0.1 records no bundles either"
    )
    assert "(profiles.md#bundles)" in flat, (
        "the default four are stated once, in the reference"
    )


def test_the_upgrade_note_says_what_the_rebuild_removes_and_what_to_run_before_it() -> (
    None
):
    flat = collapse(_section(_RUNBOOK, _NOT_RECORDED))

    assert flat.index("`make check PROFILE=<name>`") < flat.index(
        "`make rebuild PROFILE=<name>`"
    )
    assert "container and its workspace volume" in flat
    assert "Claude state volume" in flat, "the login survives, which the note says"
    assert "`ALLOW_UNPUSHED=1`" in flat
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
def test_each_prerequisite_list_names_the_timeout_a_pinned_run_needs_and_links_the_home(
    relative: str,
) -> None:
    """The list names what to install and for whom, a profile that sets `tool_ref`, and
    links the page that says which runs make the call: a build, a rebuild, an `up` and a
    reopen all do, so a list that said "a build" or "a build or a reopen" would leave
    two of them out."""
    flat = _flat(relative)

    assert "`timeout`" in flat and "`gtimeout`" in flat
    assert "`brew install coreutils`" in flat
    assert "devcontainer.md#a-pinned-tool_ref)" in flat, (
        "it does not link what a pinned build is"
    )
    assert "a profile that sets `tool_ref`" in flat.lower(), (
        "it does not say whom it is for"
    )
    assert "a build of a profile that sets `tool_ref`" not in flat.lower(), (
        "the list still says that only a build needs it"
    )
    assert (
        "a build or a reopen of a profile that sets `tool_ref`" not in flat.lower()
    ), "the list says again which runs make the call, which the container page says"


def test_container_page_says_what_a_pinned_reopen_needs_as_the_code_asks() -> None:
    """The commands come from `rdc_require_tool_config`, which `rdc_reopen` calls, so
    the sentence cannot part from the code: git and python3 are asked for by name, and
    the resolver it runs is bounded by `timeout` or `gtimeout`."""
    entry = _item_starting(
        _CONTAINER_PAGE, "- The `reopen` target", "### A pinned `tool_ref`"
    )
    flat = collapse(entry)

    for command in _commands_a_pinned_reopen_asks_for():
        assert command in flat, (
            f"a pinned reopen asks for {command}, which the page does not say"
        )
    assert "`gtimeout`" in flat
    assert "needs origin to answer" in flat


def test_container_page_says_each_refusal_names_what_ran_and_what_dev_is() -> None:
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    assert "Each of those refusals names the command that ran" in flat
    assert "says to run the same command with `DEV=1`" in flat


@pytest.mark.parametrize("relative", [_CONTAINER_PAGE, _README, _LOCAL, _REMOTE])
def test_profile_built_with_dev_needs_it_on_each_later_up_and_reopen_is_said_where_read(
    relative: str,
) -> None:
    flat = _flat(relative)

    assert "needs `DEV=1` on every later `up` and `reopen`" in flat, (
        f"{relative} does not say that a run that resolves the ref again is given "
        "`DEV=1` too"
    )


def test_the_readme_says_up_and_reopen_need_git_and_python3_for_a_pinned_profile() -> (
    None
):
    flat = _flat(_README)

    assert "and `reopen` need git and python3 for it as a build does" in flat
    assert "also needs git and python3 here, as a build does" in _text(
        _HELP_SNAPSHOT
    ), "`make help` no longer says it, so the README is not saying what the code lists"


def test_local_skill_never_calls_pinned_reopen_usable_and_says_what_it_needs() -> None:
    flat = _flat(_LOCAL)
    entry = collapse(
        _item_starting(
            _LOCAL, "- A container exists, is running, and answers the stage 2 probe"
        )
    )

    assert "already usable" not in flat
    assert "git, python3, `timeout` and an origin that answers" in entry
    assert "It refuses a password in the URL of origin" in entry
    assert "name `make reopen PROFILE=<name>`" in entry
    assert "the resolver's own messages say what is wrong with the ref" in entry
    assert "Every refusal of the resolver" not in entry, (
        "the messages of the resolver name no make command, the call around it does"
    )
    assert _PINNED_BUILD_HOME in entry, (
        "it does not say where what a pinned run asks is"
    )
    assert "the remedy names the command that ran" in flat


def test_the_remote_skill_has_the_operator_run_what_ran_and_not_make_build() -> None:
    flat = _flat(_REMOTE)

    assert flat.count("re-run the command that ran") == 3, (
        "the remedies of a password in origin, of a credential helper that does not "
        "answer and of a ref are for a build, a rebuild, an `up` and a reopen alike"
    )


def test_every_link_to_the_upgrade_note_lands_on_a_heading_of_the_runbook() -> None:
    anchors = _anchors(_RUNBOOK)
    linked = {
        target.partition("#")[2]
        for relative in (_README, _PROFILES, _CONTAINER_PAGE, _ADR)
        for target in re.findall(
            r"\]\(([^)\s]*environment-setup\.md#[^)\s]*)\)", _text(relative)
        )
    }

    assert {
        "a-container-built-before-bundles-were-recorded",
        "a-token-revoked-by-release-100",
        _anchor_of(_FLOOR_UPGRADE),
    } <= linked, "no document links each part of the upgrade notes"
    assert linked <= anchors, (
        f"the runbook has no heading for {sorted(linked - anchors)}"
    )


def test_upgrade_note_says_what_a_release_asks_upgraders_and_links_each_home() -> None:
    """Three things break an upgrade that nobody was told of, and each is said where it
    is held."""
    note = _section(_RUNBOOK, _UPGRADE)
    asks = [b for b in blocks(note.split("\n### ", 1)[0]) if b.startswith("- ")]
    skills_record = f"adr/{Path(_SKILLS_REMOVAL_ADR).name}"

    assert f"Release {_RELEASE} is a breaking change" in collapse(note)
    assert len(asks) == 3, f"the note opens with {len(asks)} things it asks, not three"
    pin, claude_link, fewer_tools = asks
    assert "pin of gd-kit" in pin, (
        "the pin moves before a profile holds the two optional keys"
    )
    assert "(profiles.md#schema-reference)" in pin
    assert "`~/.claude/skills/general-dev-skills`" in claude_link
    assert "by hand" in claude_link
    assert f"({skills_record}#consequences)" in claude_link
    assert "(profiles.md#bundles)" in fewer_tools
    assert "built on Ubuntu 24.04 with Python 3.14 and Node 25" in collapse(fewer_tools)
    assert "(devcontainer.md#versions)" in fewer_tools
    held_by_a_bundle = {
        command for commands in kit.BUNDLE_COMMANDS.values() for command in commands
    }
    for gone in ("black", "flake8", "yapf", "pydocstyle", "pycodestyle", "pylint"):
        assert f"`{gone}`" in fewer_tools, f"the note does not say {gone} went"
        assert gone not in held_by_a_bundle, f"{gone} is in a bundle, so it did not go"
    assert {"bundles", "schema-reference"} <= _anchors(_PROFILES), (
        "the page has no heading to link"
    )
    assert "versions" in _anchors(_CONTAINER_PAGE), "the page has no heading to link"
    assert "consequences" in _anchors(_SKILLS_REMOVAL_ADR), (
        "the record has no heading to link to"
    )
    restated = [
        command
        for commands in kit.BUNDLE_COMMANDS.values()
        for command in commands
        if f"`{command}`" in "\n".join(asks)
    ]
    assert restated == [], (
        f"the note names {restated}, which the profile reference holds"
    )


def test_floor_note_names_the_floor_and_quotes_the_refusal_the_build_prints() -> None:
    """A profile below the floor is told what to pin and what a build says, as the code
    does."""
    note = _section(_RUNBOOK, _FLOOR_UPGRADE)
    flat = collapse(note)
    asks = [b for b in blocks(note) if b.startswith("- ")]
    floor = TOOL_REF_FLOOR[SCHEMA_VERSION]
    refusal = (
        str(tool_ref._older_than_the_floor("<ref>"))
        .splitlines()[0]
        .removeprefix("ERROR: ")
    )

    assert floor == f"{tool_ref.RELEASE_PREFIX}{_RELEASE}", (
        "the floor is the release of the notes"
    )
    assert f"Release {_FLOOR_RELEASE} is a breaking change" in flat
    assert "asks four things of you" in flat
    assert len(asks) == 4, f"the note opens with {len(asks)} things it asks, not four"
    pin, unknown, container, plugin_range = asks
    assert f"`{floor}`" in pin
    for refused in ("1.0.0", "1.0.1"):
        assert f"`{tool_ref.RELEASE_PREFIX}{refused}`" in pin
    assert f"`{refusal}`" in collapse(pin), (
        "the note does not quote the refusal of a build"
    )
    assert "(profiles.md#tool_ref)" in pin
    assert "(profiles.md#cross-field-rules)" in pin, (
        "the rule is linked and not restated"
    )
    assert "bundle files" not in pin, "the rule has its home in the profile reference"
    assert "unknown key" in unknown
    assert "(profiles.md#schema-reference)" in unknown
    assert "gd-kit before 2.0.0" in collapse(unknown), (
        "the note says which pin must move"
    )
    assert "same change" in unknown
    assert {"tool_ref", "schema-reference", "cross-field-rules"} <= _anchors(
        _PROFILES
    ), "the page has no heading to link"


def test_floor_note_says_what_happens_to_a_container_built_from_an_older_ref() -> None:
    """The four targets that resolve the ref refuse it, and verify-container fails the
    bundles."""
    note = _section(_RUNBOOK, _FLOOR_UPGRADE)
    container = collapse([b for b in blocks(note) if b.startswith("- ")][2])
    resolving = collapse(_text("tests/data/make-help.txt"))
    verify_line = f"FAIL {BundleCheck('<name>', (), False).item}"

    makefile = _text("Makefile")

    assert "build, rebuild, up and reopen each resolve the ref" in resolving
    for target in ("up", "reopen", "build", "rebuild", "verify-container", "check"):
        assert f"\n{target}:" in makefile, f"the Makefile has no target {target}"
    for target in ("up", "reopen", "build", "rebuild"):
        assert f"`{target}`" in container, f"the note does not name the target {target}"
    assert "The target `verify-container` does not resolve the ref" in container
    assert f"`{verify_line}`" in container
    assert container.index("`make check PROFILE=<name>`") < container.index(
        "`make rebuild PROFILE=<name>`"
    ), "the check comes before the rebuild"
    assert (
        "(environment-setup.md#a-container-built-before-bundles-were-recorded)"
        in container
    )
    assert _anchor_of(_NOT_RECORDED) in _anchors(_RUNBOOK), (
        "the runbook has no heading to link"
    )


def test_floor_note_tells_a_consumer_to_raise_the_range_and_links_the_rule() -> None:
    """The one place that says a new major does not arrive through a range is the skills
    page."""
    note = _section(_RUNBOOK, _FLOOR_UPGRADE)
    plugin_range = collapse([b for b in blocks(note) if b.startswith("- ")][3])
    major = f"{_FLOOR_RELEASE.split('.')[0]}.x"

    assert f"must raise the range to include {major}" in plugin_range
    assert "(skills.md#releasing-the-plugin)" in plugin_range
    assert "releasing-the-plugin" in _anchors("docs/skills.md")
    assert "a new major does not" in _flat("docs/skills.md"), (
        "the page no longer says it"
    )


# Each sentence that says which release a fact is about, by the file and a phrase of the
# sentence that is not the number. The phrase finds the sentence and the number is
# `_RELEASE`, so a sentence changed to another release, or one that is moved out from
# under its phrase, fails here. A phrase is words and not a line number, so a document
# that is reflowed around it keeps passing. The heading of the upgrade note is pinned by
# `_UPGRADE`.
_SENTENCES_THAT_NAME_THE_RELEASE = [
    (_README, "need one rebuild"),
    (_PROFILES, "both mean no ref"),
    (_PROFILES, "Not recorded: the variable is not there"),
    (_RUNBOOK, "pin of gd-kit"),
    (_RUNBOOK, "records no bundles and no `tool_ref`"),
    (_RUNBOOK, "or a later one sets in every container"),
    (_CONTAINER_PAGE, "has neither variable"),
    (_ADR, "(1.0.0 and 1.0.1), records no bundles"),
    (_SKILLS_REMOVAL_ADR, "This is a breaking change, released as"),
    (_SKILLS_REMOVAL_ADR, "three make targets"),
    (_LIFECYCLE, "records no bundles and prints"),
    (
        f"{_SKILLS}/gd-profile-apply/SKILL.md",
        "which is one built before bundles were recorded",
    ),
    (f"{_SKILLS}/gd-profile-create/SKILL.md", "which is one of any release"),
    (f"{_SKILLS}/gd-profile-doctor/SKILL.md", "A container that records no bundles"),
    (
        f"{_SKILLS}/gd-profile-doctor/SKILL.md",
        "or a line such as `FAIL no bundle azure",
    ),
    (
        f"{_CODE}/profile_verify.py",
        "is told the same, since only a rebuild records them",
    ),
]


@pytest.mark.parametrize(
    ("relative", "anchor"),
    _SENTENCES_THAT_NAME_THE_RELEASE,
    ids=[
        f"{relative}: {anchor}" for relative, anchor in _SENTENCES_THAT_NAME_THE_RELEASE
    ],
)
def test_each_sentence_that_names_the_release_names_the_one_release(
    relative: str, anchor: str
) -> None:
    sentence = _sentence_that_holds(relative, anchor)

    assert _RELEASE in sentence, (
        f"{relative} says {sentence!r}, which does not name {_RELEASE}"
    )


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
        f"{relative} says {sentence!r}, which does not name "
        f"{_RELEASE_OF_THE_CLAUDE_LINK}"
    )


def test_the_sentence_finder_tells_a_sentence_of_this_release_from_one_of_another() -> (
    None
):
    right = (
        f"One. A container built before bundles, by any release before {_RELEASE}, has "
        "none. End."
    )
    wrong = right.replace(_RELEASE, "9.9.9")

    (found,) = _sentences_that_hold(right, "A container built before bundles")
    (other,) = _sentences_that_hold(wrong, "A container built before bundles")

    assert _RELEASE in found and _RELEASE not in other
    assert _sentences_that_hold(right, "no such phrase") == []


# ---------------------------------------------------------------------------
# what a build clones: this checkout, unless the profile pins a tool_ref
# ---------------------------------------------------------------------------

# A statement of what the local engine clones: this checkout, with the commits of its
# checked-out branch in the container. A profile that pins a `tool_ref` clones origin at
# the ref on every engine, so a block that says it names the exception.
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
        *sorted(
            p.relative_to(_ROOT).as_posix()
            for p in (_ROOT / _SKILLS).glob("*/SKILL.md")
        ),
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
        f"{relative} says a build clones this checkout and does not say a profile that "
        "pins a "
        "`tool_ref` clones origin at the ref:\n" + "\n".join(unqualified)
    )


# ---------------------------------------------------------------------------
# docs/profiles.md: what a schema value gets
# ---------------------------------------------------------------------------


def test_the_profile_reference_quotes_what_a_schema_value_gets(tmp_path: Path) -> None:
    flat = collapse(_item_starting(_PROFILES, "- `schema`:"))
    newer = problems_of(
        tmp_path, changed(fixture_document(), (("schema",), SCHEMA_VERSION + 1))
    )
    wrong = problems_of(tmp_path, changed(fixture_document(), (("schema",), 0)))

    assert len(newer) == 1 and len(wrong) == 1
    assert f"`{newer[0]}`" in flat, (
        "the page does not quote the message of a newer schema"
    )
    assert f"`{wrong[0]}`" in flat, (
        "the page does not quote the message of any other value"
    )


# ---------------------------------------------------------------------------
# docs/profiles.md: what the guard does with a clone at a tag
# ---------------------------------------------------------------------------


def test_the_profile_reference_says_a_tag_in_no_branch_needs_allow_unpushed() -> None:
    section = collapse(_section(_PROFILES, "### `tool_ref`"))

    assert "A tag that no branch of origin contains" in section
    assert "`ALLOW_UNPUSHED=1`" in section
    assert "(devcontainer.md#guarding-unpushed-work)" in section
    assert "tests/test_workspace_guard_pinned_clone.py" in section
    assert "every branch of origin" in section


def test_the_profile_reference_says_which_refs_need_dev_and_how_a_commit_is_given() -> (
    None
):
    flat = collapse(_section(_PROFILES, "### `tool_ref`"))

    assert f"`{tool_ref.RELEASE_PREFIX}<major>.<minor>.<patch>`" in flat
    assert flat.count("`DEV=1`") >= 3, (
        "a branch, a commit and another tag each need DEV=1"
    )
    assert "40 or 64 lower-case hexadecimal digits" in flat
    assert "`make profile-check PROFILE_FILE=<path>`" in flat, (
        "the check that passes it"
    )
    assert "`make build PROFILE=<name>` then refuses" in flat, (
        "the build that refuses it"
    )
    assert "(devcontainer.md#a-pinned-tool_ref)" in flat, (
        "how DEV=1 is given is in one place"
    )


def test_the_container_page_names_each_bundle_and_each_key_a_bundle_file_may_hold() -> (
    None
):
    """A bundle holds features, pipx tools and the customizations of the editor, so the
    page that defines the container names each bundle by its file and each of the three
    keys."""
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
        assert f"`{path.stem}` is " in flat, (
            f"the page does not say what the {path.stem} bundle is"
        )


def test_container_page_says_python_feature_installs_the_bundles_pipx_tools() -> None:
    flat = _flat(_CONTAINER_PAGE)

    assert (
        "sets its `toolsToInstall` to the sorted union of the lists of the bundles"
        in flat
    )
    assert '`installTools` to `"true"`' in flat
    assert (
        "a key that two sources set to different values is refused naming both" in flat
    )


def test_the_cache_page_says_a_commit_is_fetched_on_every_resolve() -> None:
    entry = _item_starting(
        "docs/environment-files.md",
        "- An entry is verified every time",
        "### The tool cache",
    )
    flat = collapse(entry)

    assert "is not written again" in flat
    assert "every branch and tag of origin on every resolve" in flat, (
        "a commit pin fetches"
    )
    assert "without fetching again" not in flat


def test_the_container_page_holds_the_refusals_the_cache_page_does_not() -> None:
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    assert "a name that is both a tag and a branch on origin" in flat
    assert "a commit that no branch or tag of origin reaches" in flat
    assert f"origin has no tag {tool_ref.FLOOR}" in flat
    assert "says what the resolver checks" not in flat, (
        "the cache page says where, not what"
    )


def test_container_page_says_origin_password_is_refused_and_what_is_allowed() -> None:
    """The rule is said once, where origin is explained, and says what it leaves
    alone."""
    entry = _item_starting(
        _CONTAINER_PAGE,
        "- A password in the URL of origin is refused",
        "### A pinned `tool_ref`",
    )
    flat = collapse(entry)

    assert "a build and a rebuild, pinned or not, on every engine" in flat
    assert "a reopen of a pinned profile" in flat
    assert "exit code 1" in flat and "before the resolver is asked" in flat
    assert "`git remote set-url origin`" in flat, (
        "the fix is named, once, by its command"
    )
    assert "no part of the URL" in flat, "a message never shows the user-info"
    assert "text after the first `:` of the user-info" in flat
    assert "A user name alone" in flat
    assert "credential helper" in flat and "supply" in flat, (
        "what a user name alone needs"
    )
    assert "A token never belongs in the URL" in flat


def test_container_page_no_longer_says_origin_password_goes_to_a_private_file() -> None:
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    for gone in (
        "password in the URL of origin is read from a private file",
        "`user:token`",
        "password position",
        "a token goes in",
    ):
        assert gone not in flat, f"the page still says {gone!r}"


@pytest.mark.parametrize("relative", [_ADR, _LOCAL, _REMOTE])
def test_each_page_listing_build_refusals_names_an_origin_password_and_links_the_rule(
    relative: str,
) -> None:
    flat = _flat(relative)

    assert "holds a password" in flat or "holds no password" in flat, (
        f"{relative} lists what a build refuses and says nothing of a password in "
        "origin"
    )
    assert "devcontainer.md#a-pinned-tool_ref" in flat or _PINNED_BUILD_HOME in flat, (
        f"{relative} does not say where the rule is"
    )


def test_container_page_lists_docker_context_commands_among_those_that_refuse() -> None:
    """The page says that every command that reads origin refuses a password, and the
    name of the repository that a docker context carries is read from origin, so those
    commands are named in that list, with what makes the name
    (tests/test_origin_password_slug.py holds the behavior)."""
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    assert "every command that names the docker context of an instance" in flat
    assert "the last segment of the path of the URL" in flat
    assert "an origin with no path is refused too" in flat


def test_container_page_says_up_resolves_before_a_container_start_or_push() -> None:
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    assert (
        "`up` asks the resolver before it starts a container that exists or pushes"
        in flat
    )
    assert "so a refusal leaves both undone" in flat


def test_the_container_page_says_a_pinned_build_honors_the_lock_of_its_export() -> None:
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    assert "the lockfile the exported ref carries" in flat, (
        "the page does not say a pinned build honors the lock of its own ref"
    )
    assert "passes `--frozen-lockfile`" in flat
    assert "passes `--no-lockfile` instead" in flat, (
        "the page does not say which refs still skip the lock"
    )
    assert "writes no `devcontainer-lock.json` into the export" in flat
    assert "refuses an export that holds one as changed" in flat


def test_the_container_page_says_how_every_kind_of_ref_is_cloned_and_detached() -> None:
    """How the seed clones a pinned ref is said once, where a pinned build is, and the
    profile reference links it."""
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    assert "A tag or a branch is cloned with `git clone --branch <ref>`" in flat
    assert "a commit is cloned by no name" in flat
    assert "Each is then detached at the commit the resolver found" in flat


def test_profile_reference_says_the_clone_is_detached_and_links_how_its_made() -> None:
    flat = collapse(_section(_PROFILES, "### `tool_ref`"))

    assert "is a clone with `HEAD` detached and never on a branch" in flat, (
        "the guard's reading of the clone needs that said where the guard's "
        "consequence is"
    )
    assert "(devcontainer.md#a-pinned-tool_ref) says how a build clones it" in flat


def test_the_profile_reference_says_the_two_rules_only_a_build_checks() -> None:
    rules = _section(_PROFILES, "## Cross-field rules")
    flat = collapse(rules)

    assert "needs the `aws` bundle" in flat
    assert "A config with no `bundles` folder cannot be built" in flat
    assert "(adr/0004-bundles-and-tool-ref.md)" in flat


# Each fact below has one home, and every other page points at it. A page that states
# one in full again is a second place to keep true, and the copies of it had drifted
# before this was a rule.
_PAGES = (
    [_README, _REMOTE_DOCKER_README]
    + sorted(
        path.relative_to(_ROOT).as_posix() for path in (_ROOT / "docs").glob("*.md")
    )
    + sorted(
        path.relative_to(_ROOT).as_posix()
        for path in (_ROOT / _ADR_DIRECTORY).glob("*.md")
    )
    + sorted(
        path.relative_to(_ROOT).as_posix()
        for path in (_ROOT / _SKILLS).glob("*/SKILL.md")
    )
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
    "what release 1.0.x built on": (
        "built on Ubuntu 24.04 with Python 3.14 and Node 25",
        {_RUNBOOK},
    ),
    "what a plain devcontainer up installs": (
        "`devcontainer up` with no override installs neither",
        {_CONTAINER_PAGE},
    ),
    "the rule for a config with no bundles folder": (
        "a checkout must hold `.devcontainer/bundles`",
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


_ENGINE_REQUIREMENTS = (
    "ec2-requirements.md",
    "azure-requirements.md",
    "gcp-requirements.md",
)


def test_versions_section_ends_saying_engine_vm_ubuntu_is_not_the_containers() -> None:
    """The one sentence names no release, because the requirements pages hold the
    number."""
    own_text = _section(_CONTAINER_PAGE, "## Versions").split("\n### ", 1)[0]
    sentence = _sentence_that_holds(
        _CONTAINER_PAGE, "is independent of the container base image"
    )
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


def test_the_lifecycle_skill_names_a_bundle_or_ref_change_as_a_reason_to_rebuild() -> (
    None
):
    entry = _block_that(_LIFECYCLE, "- Rebuild for a changed selection")
    flat = collapse(_text(_LIFECYCLE))

    assert "`make rebuild PROFILE=<name>`" in entry
    assert "`bundles` or `tool_ref`" in flat
    assert "`~ bundles (not recorded)`" in flat
    assert "records them once" in flat


_PINNED_BUILD_HOME = "`docs/devcontainer.md`, A pinned `tool_ref`"


def test_remote_skill_says_pinned_builds_clone_origin_and_where_its_needs_are() -> None:
    entry = _block_that(_REMOTE, "`tool_ref`", "`DEV=1`", _PINNED_BUILD_HOME)
    flat = collapse(_text(_REMOTE))

    assert "origin" in entry
    assert "never set `DEV=1`" in flat, (
        "the skill does not widen the gate on the operator's behalf"
    )


def test_the_help_skill_names_the_pinned_build_and_dev_and_where_the_rest_is() -> None:
    entry = _block_that(_HELP, "`DEV=1`", "`tool_ref`", _PINNED_BUILD_HOME)

    assert "origin" in entry


@pytest.mark.parametrize("relative", [_LOCAL, _LIFECYCLE, _REMOTE, _HELP])
def test_no_skill_lists_what_a_pinned_build_asks_of_this_machine(relative: str) -> None:
    """The requirements are stated once, in the container page, and a skill points at
    them."""
    flat = _flat(relative)

    assert _PINNED_BUILD_HOME in flat, (
        f"{relative} does not point at where a pinned build is"
    )
    for restated in (
        "coreutils `timeout`",
        "(`gtimeout` on macOS)",
        "needs an `origin` remote",
    ):
        assert restated not in flat, f"{relative} restates what the container page says"


def test_the_variable_the_skills_name_for_a_pinned_build_is_a_row_of_make_help() -> (
    None
):
    snapshot = _text(_HELP_SNAPSHOT)

    assert re.search(r"^\s+DEV=1\s", snapshot, re.MULTILINE), (
        "make help has no DEV=1 row"
    )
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

    The words that name a value are read from the code, so a record that goes stale
    against it fails here: the names of the environment variables and `TOOL_REF_FLOOR`,
    the oldest release this tool builds from.
    """
    return [
        ("the override replaces the file", ("does not merge", "`features`")),
        ("core and bundle files", ("`.devcontainer/bundles/<name>.json`", "core")),
        (
            "the default and what is opt-in",
            ("leaves `bundles` out gets", "other bundles are opt-in"),
        ),
        (
            "a config with no bundles folder is refused",
            ("A config with no `bundles` folder is refused", "reads the bundle files"),
        ),
        ("schema stays", (f"`schema` stays `{SCHEMA_VERSION}`", "optional")),
        ("environment variables", (f"`{kit.BUNDLES_ENV}`", f"`{kit.TOOL_REF_ENV}`")),
        ("the selection key", ("`TOOL_REF`", "`PROFILE_REF`")),
        ("the one rule", ("always the checkout", "what the container is built from")),
        (
            "the trust boundary",
            (
                "`initializeCommand`",
                "`runArgs`",
                "`mounts`",
                "trusted exactly as",
                "not done",
            ),
        ),
        ("DEV=1", ("`DEV=1`", "branch", "commit")),
        (
            "the release tag grammar",
            (f"`{tool_ref.RELEASE_PREFIX}<major>.<minor>.<patch>`",),
        ),
        ("clones origin on every engine", ("every engine", "credential")),
        (
            "an https origin",
            ("an origin that is not an https URL is refused", "an ssh address"),
        ),
        (
            "resolved once, before anything exists",
            ("once per run", "before any volume exists"),
        ),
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
        (
            "the export and ambiguity refusals",
            ("symlink", "submodule", "both a tag and a branch"),
        ),
        ("the floor", (f"`{TOOL_REF_FLOOR[SCHEMA_VERSION]}`", "`TOOL_REF_FLOOR`")),
        ("an ec2 engine needs aws", ("EC2", "`aws`", "never added")),
        (
            "the order of features",
            ("as a mapping", "installation by dependency", "changes nothing"),
        ),
        ("not recorded", ("(not recorded)", "rebuild")),
        (
            "the record is what the profile says",
            (
                "records what the profile says",
                "default bundles explicitly",
                "not an oversight",
            ),
        ),
        ("what is not done", ("moved tag", "not the commit")),
        (
            "no feature tag is pinned",
            (
                "No feature tag is pinned, `node` included",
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
                "frozen content of a release",
                f"`TOOL_REF_FLOOR` still holds {_RELEASE}",
                f"origin has no tag {tool_ref.FLOOR}",
            ),
        ),
    ]


@pytest.mark.parametrize(
    ("decision", "words"), _decisions(), ids=[d for d, _ in _decisions()]
)
def test_the_record_carries_each_decision(
    decision: str, words: tuple[str, ...]
) -> None:
    text = _section(_ADR, "## Decision") + _section(_ADR, "## Consequences")
    flat = collapse(text)

    missing = [word for word in words if word not in flat]
    assert missing == [], f"the record does not carry {decision!r}: it lacks {missing}"


# What a pinned ref is trusted with: the override carries every key of its
# devcontainer.json, so the host-side keys run on this machine. A page that says the ref
# controls only what goes into the container, or that a pinned build changes in "these
# ways and no others", says what is not so.
_TRUST_CLAIMS = (
    "controls only what goes into the container",
    "in these ways and no others",
)


@pytest.mark.parametrize("relative", [_ADR, _CONTAINER_PAGE, _PROFILES, _README])
@pytest.mark.parametrize("claim", _TRUST_CLAIMS)
def test_no_page_says_a_ref_controls_only_what_goes_into_the_container(
    relative: str, claim: str
) -> None:
    assert claim not in _flat(relative), (
        f"{relative} says {claim!r}, which the override refutes"
    )


def test_the_container_page_names_the_host_side_keys_a_pinned_ref_is_trusted_with() -> (
    None
):
    flat = collapse(_section(_CONTAINER_PAGE, "### A pinned `tool_ref`"))

    for key in ("`initializeCommand`", "`runArgs`", "`mounts`"):
        assert key in flat, (
            f"the container page does not name {key} among what a ref is trusted with"
        )
    assert "trusted exactly as this checkout's own `.devcontainer/` is" in flat
    assert "(adr/0004-bundles-and-tool-ref.md)" in flat, (
        "the page does not link the decision"
    )


def test_the_container_page_says_the_node_bundle_is_at_latest_and_pins_nothing() -> (
    None
):
    flat = _flat(_CONTAINER_PAGE)

    assert "pinned to an exact release" not in flat, "no feature is pinned to a release"
    assert (
        "each feature and each npm package at `latest` ([Versions](#versions))" in flat
    )


def test_versions_section_says_feature_tools_have_no_signature_check() -> None:
    """The Dockerfile steps check what they install, and a feature's tools are
    installed by the feature, so this repository's code checks none of them."""
    versions = _section(_CONTAINER_PAGE, "## Versions").split("\n### ", 1)[0]
    dockerfile = (_ROOT / ".devcontainer/Dockerfile").read_text(encoding="utf-8")
    found = _sentences_that_hold(versions, "not checked against a signature")
    assert len(found) == 1, f"the section has {len(found)} sentences that say it"
    sentence = found[0]

    for tool in ("eslint", "typescript"):
        assert f"`{tool}`" in sentence, f"the sentence does not name {tool}"
        assert tool not in dockerfile.lower(), (
            f"a step of the Dockerfile installs {tool}"
        )
    assert "gws" not in sentence, (
        "the gws the Dockerfile installs is checked, and the sentence says which "
        "tools are not"
    )
    assert "by this repository's code" in sentence
    assert "gpg --batch --verify" in dockerfile and "signed-by=" in dockerfile
    assert "sha256sum -c" in dockerfile and ".sha256" in dockerfile, (
        "the gws step checks the archive against the checksum its release publishes"
    )
    assert "the Dockerfile steps above" in sentence, "it says which steps check one"


# How the build refuses a TOOL_RESOLVE_TIMEOUT: the one pattern a value has to match,
# which `rdc_require_whole_seconds` applies to the variable it is given the name of.
_TIMEOUT_PATTERN = re.compile(r'"\$value" =~ (\S+) \]\]')


def test_container_page_lists_only_resolve_timeout_values_the_script_refuses() -> None:
    script = (_ROOT / ".devcontainer/remote-docker/container.sh").read_text(
        encoding="utf-8"
    )
    found = _TIMEOUT_PATTERN.findall(script)
    assert len(found) == 1, f"the script holds {len(found)} patterns for a timeout"
    (pattern,) = found
    item = collapse(
        _item_starting(
            _CONTAINER_PAGE, "- `TOOL_RESOLVE_TIMEOUT`", "### A pinned `tool_ref`"
        )
    )
    (refused,) = re.findall(r"any other value \(([^)]*)\)", item)
    values = re.findall(r"`([^`]+)`", refused)

    assert "no leading zero" in item, (
        "the script refuses a number that starts with a zero"
    )
    width = re.search(r"\{0,(\d+)\}", pattern)
    assert width is not None, f"the pattern {pattern} does not bound the digits"
    assert f"at most {1 + int(width.group(1))} digits" in item, (
        "the page says how many digits the script accepts, which is one more than the "
        "pattern repeats the digit class after the first"
    )
    assert "010" in values and len(values) >= 3
    assert all(re.fullmatch(pattern[1:-1], value) is None for value in values), values
    assert re.fullmatch(pattern[1:-1], "120"), "and the default is one it accepts"


def test_the_container_page_gives_each_meaning_of_none_by_option() -> None:
    """`none` means two things: npm is left as Node ships it, and minikube is not
    installed."""
    flat = _flat(_CONTAINER_PAGE)
    k8s = json.loads(_text(f"{_BUNDLE_FILES}/k8s.json"))["features"]
    (options,) = [value for key, value in k8s.items() if "kubectl-helm-minikube" in key]

    assert options["minikube"] == "none"
    assert (
        "`none` marks an option that adds nothing: for `npmVersion` it leaves npm as"
        in flat
    )
    assert "and for `minikube` it skips minikube" in flat


def test_feature_contents_golden_records_only_extensions_a_source_excludes() -> None:
    """The golden says which extensions a feature adds only where a source excludes one,
    so the sentence that describes it says that and not that it records every extension
    a feature adds."""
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
        excluded.update(
            e.removeprefix("-") for e in vscode.get("extensions", []) if e[:1] == "-"
        )

    assert recorded <= excluded, (
        f"{sorted(recorded - excluded)} are not excluded by any source"
    )
    assert "the extensions it adds that a source excludes" in _flat(_CONTAINER_PAGE)


def test_record_says_what_no_bundles_folder_is_refused_for_and_a_gate_needs() -> None:
    flat = collapse(_section(_ADR, "## Consequences"))

    assert (
        "A config with no `bundles` folder is refused whatever the profile lists"
        in flat
    )
    assert "naming the config folder" in flat
    assert "No release is such a config" in flat, (
        "a bundles folder with an ungated Dockerfile"
    )


def test_profile_reference_names_the_two_node_bundle_tools_and_no_third() -> None:
    (item,) = [
        block
        for block in blocks(_section(_PROFILES, "### `bundles`"))
        if block.startswith("- `node`:")
    ]
    flat = collapse(item)

    assert "TypeScript and ESLint, as `tsc` and `eslint`" in flat
    assert kit.BUNDLE_COMMANDS["node"] == ("tsc", "eslint"), (
        "the probe looks for these two"
    )


def test_the_record_names_the_release_ci_pinned_pins() -> None:
    first = lib_constant("RD_FIRST_RELEASE_WITH_THE_PIN")
    decision = collapse(_item_starting(_ADR, "- `ci-pinned`"))

    assert (
        f"`{first}`, the first release whose Python feature names a line the feature "
        "verifies"
    ) in decision
    assert "release 2.0.0" not in decision, "the profile no longer pins the floor"


def test_profile_reference_splits_the_two_build_rules_and_links_frozen_check() -> None:
    rules = collapse(_section(_PROFILES, "## Cross-field rules"))
    ci_pinned = collapse(
        _item_starting(_PROFILES, "- `ci-pinned`", "## Building a profile in CI")
    )

    assert "A container on an EC2 engine needs the `aws` bundle" in rules
    assert "A config with no `bundles` folder cannot be built" in rules
    assert "frozen content of that release" in ci_pinned
    assert "adr/0004-bundles-and-tool-ref.md#consequences" in ci_pinned
    assert (
        f'"tool_ref": "{lib_constant("RD_FIRST_RELEASE_WITH_THE_PIN")}"' in ci_pinned
    ), (
        "the page names the release the profile pins, which is the first one that "
        "carries the Python pin"
    )
    assert "the oldest release" not in ci_pinned, "it pins no longer the floor"


def test_profile_reference_says_what_each_no_bundles_folder_refusal_asks() -> None:
    """The refusal asks a checkout of a profile that pins nothing, and names the ref and
    what a ref must be for one that pins a `tool_ref`; the page says each, as the code
    words it."""
    rules = collapse(_section(_PROFILES, "## Cross-field rules"))
    unpinned = override_config._no_bundles_folder("<folder>", None)
    pinned = override_config._no_bundles_folder("<folder>", "<ref>")
    floor = tool_ref.FLOOR

    assert "a checkout must hold .devcontainer/bundles" in unpinned
    assert "a checkout must hold `.devcontainer/bundles`" in rules
    assert "tool_ref" not in unpinned
    assert (
        f"this profile's tool_ref is '<ref>', and a tool_ref must be {floor}, a later "
        "release" in (pinned)
    )
    assert (
        f"a `tool_ref` must be `{floor}`, a later release, or a branch or commit that "
        "contains" in (rules)
    )


def test_record_links_the_documents_holding_the_detail_and_each_link_resolves() -> None:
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
            assert anchor in _anchors(relative), (
                f"{relative} has no heading for #{anchor}"
            )


def test_the_record_repeats_no_message_or_grammar_the_documents_hold() -> None:
    text = _text(_ADR)

    for repeated in (
        "unknown key",
        "must be one of",
        "sso_start_url",
        "is not a git ref name",
    ):
        assert repeated not in text, (
            f"the record repeats {repeated!r}, which a document holds"
        )


@pytest.mark.parametrize(
    "relative",
    [_README, _PROFILES, _CONTAINER_PAGE],
    ids=["README", "profiles", "devcontainer"],
)
def test_the_documents_link_the_record(relative: str) -> None:
    assert "adr/0004-bundles-and-tool-ref.md" in _text(relative)


def test_every_record_is_listed_where_the_readme_lists_the_records() -> None:
    entry = _block_that(_README, "`docs/adr/`")

    for record in sorted((_ROOT / _ADR_DIRECTORY).glob("*.md")):
        assert f"(docs/adr/{record.name})" in entry, (
            f"the README does not list {record.name}"
        )


def test_the_profile_record_no_longer_says_nothing_has_a_default() -> None:
    text = _flat(_PROFILE_ADR)

    assert "and nothing is given a default," not in text
    assert "(0004-bundles-and-tool-ref.md)" in text
