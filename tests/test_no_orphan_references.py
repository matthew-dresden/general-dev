"""What the bundles and the pinned tool ref superseded is gone from every tracked file,
and none of it comes back.

Before bundles, `.devcontainer/devcontainer.json` held every feature of the image, and a
document could say so. Now it holds the core, each bundle is a file of its own under
`.devcontainer/bundles`, and the override of a build sets the features of the container.
Before the rebuild-only entries of a container were one family, one function listed the
provider toggles that a push cannot change. Now `rebuild_entries` lists the bundles and
the ref. And `PROFILE_REF`, which names the commit of a profile's own folder, has a
neighbour, `TOOL_REF`, which names the release of this repository a container is built
from, and the two are never the same thing.

A container of release 1.0.1 records no bundles either, so no sentence names release
1.0.0 alone as the one that built a container that records none.

Six scans over what `git ls-files` lists keep that true:

- no document or skill says that `devcontainer.json` holds every feature, or lists its
  features without saying they are the core, and a sentence that says where the rest is
  says bundle or override;
- no tracked file outside the tests says that `terraform` is in `devcontainer.json`: the
  terraform feature is the file `.devcontainer/bundles/terraform.json`, and a sentence
  that names both says bundle;
- no tracked file holds the name of the helper, the marker or the heading that the one
  family of rebuild-only entries replaced. The names are written in two parts here, so
  this file is not a hit of itself;
- `PROFILE_REF` is read as the commit of the profile's own folder wherever it is used:
  no line of code sets it from a tool ref, every document that names it says commit, and
  the label a build records is made from it alone;
- no tracked file says a container was built by release 1.0.0 as the one that records no
  bundles: it is any container built before bundles were recorded, which is every
  release before 2.0.0;
- no tracked file names the framework whose CLI the `node` bundle dropped: the bundle is
  TypeScript and ESLint, and the framework's name, the feature, the package, the command
  and the editor extension for its templates that the core listed are gone from every
  file. They are written in two parts here, so this file is not a hit of itself.

The scans are tested on text planted in them first, so a pass is not a scan that read
nothing.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import tracked_files
from markdown_blocks import blocks, collapse

_ROOT = find_root(Path(__file__).resolve().parent)
_TIMEOUT_ENV_VAR = "ORPHAN_REFERENCES_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

# A scan that read next to nothing passes on nothing, so each is held to a floor well
# under what the repository has.
_FLOOR_OF_FILES = 100
_FLOOR_OF_DOCUMENTS = 20

_OVERRIDE = "override_config.py"
_SELECTION = "profile_select.py"


@cache
def _tracked() -> tuple[str, ...]:
    timeout = read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    return tuple(tracked_files(_ROOT, timeout=timeout))


@cache
def _texts() -> tuple[tuple[str, str], ...]:
    """The `(path, text)` of every tracked file that is UTF-8 text.

    An image has no sentence to find, and a symlink or a submodule is not a file of this
    repository, so each is passed over.
    """
    texts: list[tuple[str, str]] = []
    for name in _tracked():
        path = _ROOT / name
        if path.is_symlink() or not path.is_file():
            continue
        try:
            texts.append((name, path.read_text(encoding="utf-8")))
        except UnicodeDecodeError:
            continue
    return tuple(texts)


def _documents() -> list[tuple[str, str]]:
    """Every tracked Markdown file: the documents and the skills."""
    return [(name, text) for name, text in _texts() if name.endswith(".md")]


def _outside_the_tests() -> list[tuple[str, str]]:
    return [(name, text) for name, text in _texts() if not name.startswith("tests/")]


# ---------------------------------------------------------------------------
# sentences: what the scans read
# ---------------------------------------------------------------------------

# The mark that opens a line of a comment, a quotation or a list item. It is taken off
# so a comment wrapped over several lines reads as the sentence it is.
_LINE_MARK = re.compile(r"^[ \t]*(?:#|//|\*|>|-|\d+\.)[ \t]?", re.MULTILINE)
_SENTENCE_END = re.compile(r"(?<=[.!?:;]) ")


def sentences(text: str) -> list[str]:
    """The sentences of `text`, wrapped lines and line marks undone."""
    return _SENTENCE_END.split(collapse(_LINE_MARK.sub("", text)))


# A statement of what a file lists, and the words that mean it is no longer the whole
# list.
_WHOLE_LIST = re.compile(
    r"\b(?:every|all)(?: of)?(?: the)? features?\b|\bfeature (?:list|set)\b",
    re.IGNORECASE,
)
_WHERE_THE_REST_IS = re.compile(r"\b(?:core|bundles?|override)\b", re.IGNORECASE)
_BUNDLE = re.compile(r"\bbundles?\b", re.IGNORECASE)
_STATIC_FILE = "devcontainer.json"


def says_the_file_holds_every_feature(text: str) -> list[str]:
    """Each sentence that names devcontainer.json and its whole list of features, and
    does not say that list is the core or where the rest is."""
    return [
        sentence
        for sentence in sentences(text)
        if _STATIC_FILE in sentence
        and _WHOLE_LIST.search(sentence)
        and not _WHERE_THE_REST_IS.search(sentence)
    ]


def names_terraform_in_the_static_file(text: str) -> list[str]:
    """Each sentence that names terraform and devcontainer.json and does not say
    bundle."""
    return [
        sentence
        for sentence in sentences(text)
        if _STATIC_FILE in sentence
        and re.search(r"terraform", sentence, re.IGNORECASE)
        and not _BUNDLE.search(sentence)
    ]


# ---------------------------------------------------------------------------
# the scans, on planted text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            "`.devcontainer/devcontainer.json` holds every feature.", id="holds-every"
        ),
        pytest.param(
            "devcontainer.json lists all the features of the image.", id="lists-all"
        ),
        pytest.param(
            "The Dockerfile or feature list `.devcontainer/devcontainer.json` names "
            "changed.",
            id="the-feature-list",
        ),
        pytest.param(
            "- `devcontainer.json` is the one\n  place that holds every feature.",
            id="wrapped",
        ),
        pytest.param("# devcontainer.json holds all features\n", id="comment"),
    ],
)
def test_the_scan_finds_a_sentence_that_says_the_file_holds_every_feature(
    text: str,
) -> None:
    assert says_the_file_holds_every_feature(text) != []


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("`devcontainer.json` holds the core features.", id="core"),
        pytest.param(
            "devcontainer.json lists every feature of the core.", id="every-of-core"
        ),
        pytest.param(
            "The override sets every feature, and devcontainer.json holds none of "
            "them.",
            id="override",
        ),
        pytest.param(
            "Every feature of the image is installed at build time.", id="no-file"
        ),
        pytest.param(
            "A feature put a key in devcontainer.json settings.", id="no-claim"
        ),
    ],
)
def test_the_scan_leaves_a_sentence_that_says_where_the_rest_is_or_names_no_file(
    text: str,
) -> None:
    assert says_the_file_holds_every_feature(text) == []


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            "terraform is installed by .devcontainer/devcontainer.json.", id="installed"
        ),
        pytest.param(
            "The terraform feature in devcontainer.json pins the version.", id="feature"
        ),
        pytest.param(
            "# the terraform feature in\n# .devcontainer/devcontainer.json",
            id="wrapped",
        ),
    ],
)
def test_the_scan_finds_a_sentence_that_puts_terraform_in_the_static_file(
    text: str,
) -> None:
    assert names_terraform_in_the_static_file(text) != []


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            "The terraform bundle is a file, and devcontainer.json is the core."
        ),
        pytest.param(
            "terraform is in .devcontainer/bundles/terraform.json, not "
            "devcontainer.json"
        ),
        pytest.param("terraform installs the CLI."),
        pytest.param("devcontainer.json holds the core."),
    ],
)
def test_the_scan_leaves_a_sentence_that_says_bundle_or_names_one_name_only(
    text: str,
) -> None:
    assert names_terraform_in_the_static_file(text) == []


def test_the_scans_read_the_repository_and_not_nothing() -> None:
    names = {name for name, _ in _texts()}
    documents = {name for name, _ in _documents()}

    assert len(names) >= _FLOOR_OF_FILES, f"only {len(names)} files were read"
    assert len(documents) >= _FLOOR_OF_DOCUMENTS, (
        f"only {len(documents)} documents were read"
    )
    assert {
        "README.md",
        "docs/devcontainer.md",
        ".devcontainer/devcontainer.json",
    } <= names
    assert ".agents/skills/gd-container-local/SKILL.md" in documents
    assert "remote-instances/root.hcl" in names


# ---------------------------------------------------------------------------
# no document says devcontainer.json holds every feature
# ---------------------------------------------------------------------------


def test_no_document_or_skill_says_devcontainer_json_holds_every_feature() -> None:
    hits = [
        f"{name}: {sentence}"
        for name, text in _documents()
        for sentence in says_the_file_holds_every_feature(text)
    ]

    assert hits == [], (
        "a document says the static devcontainer.json holds every feature. It holds "
        "the core, and each bundle is a file under .devcontainer/bundles that a "
        "profile's bundles add:\n" + "\n".join(hits)
    )


def test_no_file_outside_the_tests_puts_terraform_in_devcontainer_json() -> None:
    hits = [
        f"{name}: {sentence}"
        for name, text in _outside_the_tests()
        for sentence in names_terraform_in_the_static_file(text)
    ]

    assert hits == [], (
        "a file says terraform is in devcontainer.json. The terraform feature is the "
        "file .devcontainer/bundles/terraform.json:\n" + "\n".join(hits)
    )


# ---------------------------------------------------------------------------
# the names the one family of rebuild-only entries replaced
# ---------------------------------------------------------------------------

# Each is written in two parts, so that this file does not hold what it looks for.
_REPLACED = (
    "_".join(("rebuild", "toggles")),
    "_".join(("TOGGLE", "DIFFERS")),
    " ".join(("Toggles", "that", "need")),
)


@pytest.mark.parametrize("name", _REPLACED)
def test_no_tracked_file_holds_a_name_the_rebuild_entries_replaced(name: str) -> None:
    hits = [
        f"{path}:{number}: {line.strip()[:120]}"
        for path, text in _texts()
        for number, line in enumerate(text.splitlines(), start=1)
        if name in line
    ]

    assert hits == [], f"{len(hits)} line(s) hold {name!r}:\n" + "\n".join(hits)


def test_no_tracked_path_is_named_for_a_name_the_rebuild_entries_replaced() -> None:
    offenders = [
        (path, name) for path in _tracked() for name in _REPLACED if name in path
    ]

    assert offenders == []


# ---------------------------------------------------------------------------
# PROFILE_REF names the commit of the profile's own folder, and only that
# ---------------------------------------------------------------------------

_PROFILE_REF = re.compile(r"(?<![A-Za-z0-9_])PROFILE_REF(?![A-Za-z0-9_])")
# An assignment, a dictionary entry or a pair whose name is PROFILE_REF and whose value
# is made from a tool ref. A sentence that names both, as a comment does, is not one.
_FROM_A_TOOL_REF = re.compile(
    r"(?:[\"']PROFILE_REF[\"']\s*[:,]|(?<![A-Za-z0-9_])PROFILE_REF\s*=)"
    r"\s*[^#\n]*(?:tool_ref|TOOL_REF|TOOL_COMMIT|TOOL_KIND|RDC_TOOL)",
    re.IGNORECASE,
)


def test_no_line_of_code_sets_profile_ref_from_a_tool_ref() -> None:
    hits = [
        f"{name}:{number}: {line.strip()[:120]}"
        for name, text in _outside_the_tests()
        if not name.endswith(".md")
        for number, line in enumerate(text.splitlines(), start=1)
        if _FROM_A_TOOL_REF.search(line)
    ]

    assert hits == [], (
        "PROFILE_REF is the profile's own commit, and a tool ref is not:\n"
        + ("\n".join(hits))
    )


def test_code_scan_finds_profile_ref_set_from_a_tool_ref_and_leaves_the_pair() -> None:
    assert _FROM_A_TOOL_REF.search('PROFILE_REF="${TOOL_REF}"')
    assert _FROM_A_TOOL_REF.search("PROFILE_REF = tool_ref")
    assert _FROM_A_TOOL_REF.search('PROFILE_REF=$(printf %s "$RDC_TOOL_COMMIT")')
    assert _FROM_A_TOOL_REF.search('("PROFILE_REF", self.tool_ref)')
    assert _FROM_A_TOOL_REF.search('{"PROFILE_REF": tool_ref}')
    assert not _FROM_A_TOOL_REF.search('("PROFILE_REF", self.profile_ref)')
    assert not _FROM_A_TOOL_REF.search('("TOOL_REF", self.tool_ref)')
    assert not _FROM_A_TOOL_REF.search(
        "selection holds TOOL_REF beside PROFILE_REF: the profile's"
    )


def test_every_document_block_that_names_profile_ref_says_it_is_a_commit() -> None:
    named = [
        (name, block)
        for name, text in _documents()
        for block in blocks(text)
        if _PROFILE_REF.search(block)
    ]

    assert named, "no document names PROFILE_REF, so this reads nothing"
    hits = [
        f"{name}: {block}" for name, block in named if "commit" not in block.lower()
    ]
    assert hits == [], (
        "a document names PROFILE_REF and does not say it is a commit:\n"
        + ("\n".join(hits))
    )


def _source_of(filename: str) -> str:
    matches = [text for name, text in _texts() if name.endswith(f"/{filename}")]
    assert len(matches) == 1, f"{len(matches)} tracked files are named {filename}"
    return matches[0]


def test_selection_hands_profile_ref_the_profiles_commit_and_tool_ref_its_ref() -> None:
    selection = _source_of(_SELECTION)

    assert '("PROFILE_REF", self.profile_ref)' in selection
    assert '("TOOL_REF", self.tool_ref)' in selection


def test_the_label_a_build_records_is_made_from_the_profiles_commit_alone() -> None:
    override = _source_of(_OVERRIDE)

    assert "(containers.PROFILE_REF_LABEL, profile_ref)" in override
    assert "profile_ref=given[PROFILE_REF]" in override
    assert "PROFILE_REF_LABEL, tool_ref" not in override


# ---------------------------------------------------------------------------
# a container that records no bundles is not one release's
# ---------------------------------------------------------------------------

# A sentence that scopes the container to release 1.0.0 alone: "built by release 1.0.0",
# "built by `devcontainer--v1.0.0`" and "that release 1.0.0 built". Release 1.0.1 built
# containers that record nothing too. The pattern holds regular-expression syntax, so
# this file is not a hit of itself.
_BUILT_BY_ONE_RELEASE = re.compile(
    r"built by (?:release )?`?(?:devcontainer--v)?1\.0\.0\b"
    r"|release `?(?:devcontainer--v)?1\.0\.0`? built\b"
)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            "A container built by release 1.0.0 records no bundles.", id="by-release"
        ),
        pytest.param("a container built by 1.0.0 holds the four", id="by-number"),
        pytest.param("one built by release `devcontainer--v1.0.0` is", id="by-tag"),
        pytest.param(
            "A container that release 1.0.0 built records nothing.", id="that-built"
        ),
        pytest.param("a container built by release\n1.0.0 records none", id="wrapped"),
    ],
)
def test_the_scan_finds_a_container_scoped_to_release_1_0_0_alone(text: str) -> None:
    assert _BUILT_BY_ONE_RELEASE.search(collapse(text))


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            "a container built before bundles were recorded", id="before-bundles"
        ),
        pytest.param(
            "a container of any release before 2.0.0 records none", id="before-2-0-0"
        ),
        pytest.param("a push of release 1.0.0 revoked a token", id="the-token"),
        pytest.param("a container built from the 1.0.0 content", id="from-content"),
        pytest.param("built by 1.0.1 and 1.0.0", id="other-release-first"),
    ],
)
def test_the_scan_leaves_a_sentence_that_names_a_release_for_another_reason(
    text: str,
) -> None:
    assert not _BUILT_BY_ONE_RELEASE.search(collapse(text))


def test_no_tracked_file_scopes_a_no_bundles_container_to_release_1_0_0() -> None:
    this_file = Path(__file__).resolve().relative_to(_ROOT).as_posix()
    hits = [
        f"{name}: {match.group(0)}"
        for name, text in _texts()
        if name != this_file
        for match in _BUILT_BY_ONE_RELEASE.finditer(collapse(text))
    ]

    assert hits == [], (
        "a file names release 1.0.0 alone as the builder of a container that records "
        "no bundles. A container of release 1.0.1 records none either, so say built "
        "before bundles were recorded, or any release before 2.0.0:\n" + "\n".join(hits)
    )


# ---------------------------------------------------------------------------
# the node bundle is TypeScript and ESLint, and the framework it once held is in no file
# ---------------------------------------------------------------------------

# What names the framework whose CLI the `node` bundle dropped: its name in any file,
# the feature, the package, the command it put on the path and the editor extension for
# its templates that the core listed. The framework and the command are written in two
# parts, so this file is not a hit of itself.
_FRAMEWORK = "ang" + "ular"
_COMMAND = "n" + "g"
_DROPPED = re.compile(
    rf"{_FRAMEWORK}|{_COMMAND}-template|[`'\"]{_COMMAND}[`'\"]",
    re.IGNORECASE,
)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            f"ghcr.io/devcontainers-extra/features/{_FRAMEWORK}-cli:2.0.16",
            id="feature",
        ),
        pytest.param(f'"package": "@{_FRAMEWORK}/cli"', id="package"),
        pytest.param(
            f"TypeScript, ESLint and the {_FRAMEWORK.capitalize()} CLI", id="name"
        ),
        pytest.param(f"the {_FRAMEWORK.capitalize()}\nCLI of the bundle", id="wrapped"),
        pytest.param(f"as `tsc`, `eslint` and `{_COMMAND}`", id="command-in-prose"),
        pytest.param(f'"node": ("tsc", "eslint", "{_COMMAND}")', id="command-in-code"),
        pytest.param(
            f'"{_FRAMEWORK.capitalize()}.{_COMMAND}-template",', id="editor-extension"
        ),
        pytest.param(f"a project built on {_FRAMEWORK.capitalize()}", id="name-alone"),
    ],
)
def test_the_scan_finds_a_mention_of_the_dropped_framework(text: str) -> None:
    assert _DROPPED.search(collapse(text))


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("as `tsc` and `eslint`", id="the-two-commands"),
        pytest.param('"dbaeumer.vscode-eslint",', id="the-eslint-extension"),
        pytest.param("the string is long enough", id="a-word-that-ends-in-the-command"),
        pytest.param(f"a {_COMMAND}-container tag", id="a-tag-name"),
    ],
)
def test_the_scan_leaves_what_is_not_the_dropped_framework(text: str) -> None:
    assert not _DROPPED.search(collapse(text))


def test_no_tracked_file_names_the_framework_node_extra_dropped() -> None:
    hits = [
        f"{name}: {match.group(0)}"
        for name, text in _texts()
        for match in _DROPPED.finditer(collapse(text))
    ]

    assert hits == [], (
        "a file names the framework whose CLI the `node` bundle no longer installs, "
        "and whose editor extension the core no longer lists: the bundle is TypeScript "
        "and ESLint, as `tsc` and `eslint`:\n" + "\n".join(hits)
    )


# ---------------------------------------------------------------------------
# the README says the tools of a bundle are there by bundle
# ---------------------------------------------------------------------------


def test_the_readme_says_the_image_holds_kubectl_and_helm_by_bundle() -> None:
    readme = dict(_texts())["README.md"]
    statements = [block for block in blocks(readme) if "kubectl" in block]

    assert statements, "the README no longer says what the image holds of kubernetes"
    for block in statements:
        assert re.search(r"\bby\s+bundles?\b", block), (
            f"the README names kubectl without saying it is there by bundle: {block}"
        )
