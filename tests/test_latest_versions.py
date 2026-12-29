"""The container takes every tool at its latest release, and nothing in the repository
pins one.

The base image is the latest Ubuntu LTS, every feature of the core and of each bundle is
at its `latest` tag, and every option that picks a release says `latest` (`lts` for
Node, `none` where the option installs nothing or means what the runtime ships). Two
tools are not taken at their latest release. The npm of Node LTS is used and not the
latest, which `docs/devcontainer.md` records with its evidence, and that exception is
pinned here as `npmVersion: "none"` so it cannot drift either way unseen. The Python
feature installs a line below the first one it cannot verify, and the tests hold its
`version` to its shape, to that bound and to the floor `requires-python` gives.

- The base image is named in two places that must agree: the Dockerfile builds from it,
  and the remote scripts clone a workspace into a volume with it (`CLONE_IMAGE`). Both
  are read from the files, so a test holds no copy of the name that the files could
  drift from.
- `tests/pins_support.py` holds the rule that a feature id ends in `latest` and no
  option names a release. The first half of this file runs it on the real files, and the
  second half runs it on features made for the case, so that each way to pin is seen to
  fail.
- `tests/data/core-features.json` is the committed copy of the `features` block of the
  core, ids and options, so a change to what every container installs shows in a diff of
  that file.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from build_support import (
    REPO_CONFIG_DIR,
    bundle_features,
    core_golden_features,
    feature_basename,
    static_features,
)
from gd_kit.profile.bundles import BUNDLES
from markdown_blocks import collapse
from pins_support import LATEST, names_a_release, pin_problems, tag_of
from python_version_support import (
    FIRST_LINE_THE_FEATURE_CANNOT_VERIFY,
    interpreter_line,
    requires_python_floor,
)

_ROOT = Path(__file__).resolve().parents[1]
_DOCKERFILE = REPO_CONFIG_DIR / "Dockerfile"
_CONTAINER_SCRIPT = REPO_CONFIG_DIR / "remote-docker" / "container.sh"
_PAGE = _ROOT / "docs" / "devcontainer.md"

_FROM = re.compile(r"^FROM\s+(\S+)\s*$", re.MULTILINE)
_CLONE_IMAGE = re.compile(r'^: "\$\{CLONE_IMAGE:=([^}"]+)\}"$', re.MULTILINE)

# The registry's unversioned tag of the Ubuntu base: it moves to each new LTS, which a
# codename or a version number would not.
_BASE_NAME = "mcr.microsoft.com/devcontainers/base"
_BASE_TAG = "ubuntu"

# What rewrites the golden of the core, as `docs/devcontainer.md` names it. It reads the
# core's features and writes them where the golden is, so the file is never edited by
# hand.
_REGENERATE = (
    "jq .features .devcontainer/devcontainer.json > tests/data/core-features.json"
)


def _dockerfile_image() -> str:
    found = [
        match.group(1)
        for match in _FROM.finditer(_DOCKERFILE.read_text(encoding="utf-8"))
    ]
    assert len(found) == 1, f"{_DOCKERFILE} must have one FROM line, and it has {found}"
    return found[0]


def _clone_image_default() -> str:
    text = _CONTAINER_SCRIPT.read_text(encoding="utf-8")
    found = [match.group(1) for match in _CLONE_IMAGE.finditer(text)]
    assert len(found) == 1, (
        f"{_CONTAINER_SCRIPT} must default CLONE_IMAGE once, and it has {found}"
    )
    return found[0]


def _core_options(basename: str) -> dict[str, object]:
    (options,) = [
        options
        for feature_id, options in static_features().items()
        if feature_basename(feature_id) == basename
    ]
    assert isinstance(options, dict), (
        f"the options of the {basename} feature are not an object"
    )
    return {str(name): value for name, value in options.items()}


# ---------------------------------------------------------------------------
# the repository's own files
# ---------------------------------------------------------------------------


def test_the_remote_scripts_clone_with_the_image_the_dockerfile_builds_from() -> None:
    assert _clone_image_default() == _dockerfile_image(), (
        "the image that seeds a workspace volume is the one the container is built "
        "from, and the two files must name the same one"
    )


def test_base_image_is_the_unversioned_ubuntu_tag_that_moves_to_each_lts() -> None:
    name, _, tag = _dockerfile_image().rpartition(":")

    assert name == _BASE_NAME
    assert tag == _BASE_TAG, (
        f"the base is {_BASE_NAME}:{_BASE_TAG}, the latest Ubuntu LTS on arm64 and "
        "x86_64, and not a codename or a version number, which stays on one release"
    )


# The id of the Python feature in `.devcontainer/devcontainer.json`, without its tag.
_PYTHON_FEATURE = "ghcr.io/devcontainers/features/python"

_PYTHON_VERSION_SOURCE = "the version option of the Python feature of the core"


def _python_line() -> tuple[int, int]:
    """The interpreter line the Python feature of the core installs, as the major and
    the minor number of its `version` option. An option that is not written as
    `major.minor` fails here, with what it holds, and not in a build."""
    version = _core_options("python")["version"]
    assert isinstance(version, str), (
        f"{_PYTHON_VERSION_SOURCE} is {version!r}, which is not text"
    )
    return interpreter_line(version, _PYTHON_VERSION_SOURCE)


def test_every_feature_of_the_core_is_at_latest_and_no_option_names_a_release() -> None:
    """The one pin is the `version` of the Python feature, named by the id the core
    gives it, without its tag. The pin rule finds that the option is set and that no
    other option or feature names a release, and what the value may be is held by the
    three tests that follow."""
    allowed = {_PYTHON_FEATURE: {"version": str(_core_options("python")["version"])}}

    assert pin_problems(static_features(), allowed=allowed) == []


@pytest.mark.parametrize("name", BUNDLES)
def test_every_feature_of_a_bundle_is_at_latest_and_no_option_names_a_release(
    name: str,
) -> None:
    assert pin_problems(bundle_features(name)) == []


def test_node_is_the_lts_release_and_not_the_latest() -> None:
    assert _core_options("node")["version"] == "lts"


def test_npm_is_the_one_from_node_lts_because_latest_npm_broke_claude_code() -> None:
    assert _core_options("node")["npmVersion"] == "none", (
        "the latest npm (12.2.3 on the day it was tested) left Claude Code without its "
        "native binary after `npm i -g`, and the npm that Node LTS ships worked; "
        "docs/devcontainer.md records the evidence and says to revisit it"
    )


def test_the_node_feature_names_where_each_package_manager_comes_from() -> None:
    """pnpm and yarn are tools of the core, so the file says which release of pnpm and
    whether yarn comes from apt, and does not leave either to the feature's default."""
    node = _core_options("node")

    assert node["pnpmVersion"] == LATEST
    assert node["installYarnUsingApt"] is False


def test_python_is_given_an_interpreter_line_written_as_major_and_minor() -> None:
    """The image installs a line and never `latest`: the newest release is one the
    feature cannot verify, which it installs without verifying and the build then
    refuses. `.python-version` is the line `uv` uses for the developer's own
    environment and is not read here."""
    assert _core_options("python")["version"] != LATEST, (
        "the Python feature is not given `latest`"
    )
    _python_line()


def test_python_is_below_the_first_line_the_feature_cannot_verify() -> None:
    first = ".".join(map(str, FIRST_LINE_THE_FEATURE_CANNOT_VERIFY))

    assert _python_line() < FIRST_LINE_THE_FEATURE_CANNOT_VERIFY, (
        f"{_PYTHON_VERSION_SOURCE} names a line the feature cannot verify: for {first} "
        "and later it asks python.org for a certificate file that python.org does not "
        "publish, so it installs the interpreter without verifying it and the build "
        "is refused (`FIRST_LINE_THE_FEATURE_CANNOT_VERIFY` in "
        "tests/python_version_support.py says how that was measured)"
    )


def test_python_is_not_below_the_floor_requires_python_gives() -> None:
    assert _python_line() >= requires_python_floor(), (
        f"{_PYTHON_VERSION_SOURCE} names a line below the oldest one `requires-python` "
        "in pyproject.toml allows"
    )


# What the Python feature printed in the logs of real builds that installed an
# interpreter without verifying it, one file for each release, named by it.
_REAL_LOGS = sorted(
    (_ROOT / "tests" / "data").glob("python-feature-unverified-install-*.txt")
)
_UNVERIFIED_INSTALL = re.compile(
    r"WARNING: Installing Python (\d+)\.(\d+)\.(\d+) without signature verification"
)


def _warned_release(path: Path) -> tuple[int, int, int]:
    """The release the one warning of a real log says was installed without
    verification."""
    warned = [
        match
        for line in path.read_text(encoding="utf-8").splitlines()
        if (match := _UNVERIFIED_INSTALL.search(line))
    ]
    assert len(warned) == 1, f"{path.name} holds {len(warned)} lines that warn"
    major, minor, patch = (int(number) for number in warned[0].groups())
    return major, minor, patch


def test_there_is_a_real_log_to_hold_the_first_unverifiable_line_to() -> None:
    assert _REAL_LOGS != [], "tests/data holds no real log of a build that warned"


@pytest.mark.parametrize("path", _REAL_LOGS, ids=lambda path: path.name)
def test_each_real_log_is_named_by_the_release_its_warning_says(path: Path) -> None:
    release = ".".join(map(str, _warned_release(path)))

    assert path.name == f"python-feature-unverified-install-{release}.txt"


def test_the_first_unverifiable_line_is_the_lowest_a_real_build_warned_for() -> None:
    """The constant the tests bound the image's line with is held to evidence: a real
    log of a build of that line warned, and none of a lower line did."""
    warned = {_warned_release(path)[:2] for path in _REAL_LOGS}

    assert min(warned) == FIRST_LINE_THE_FEATURE_CANNOT_VERIFY


def test_common_utils_feature_gets_no_version_because_its_manifest_has_none() -> None:
    """The manifest of the feature (2.7.2) declares no option named `version`: it
    installs Zsh and Oh My Zsh and has no release to pick. The devcontainer CLI does not
    refuse an option the manifest lacks, and prints it after the declared ones, so the
    build did not show the mistake."""
    options = _core_options("common-utils")

    assert "version" not in options
    assert {"installZsh", "installOhMyZsh", "installOhMyZshConfig"} <= set(options)


def test_the_core_features_are_the_committed_golden_ids_and_options_in_order() -> None:
    assert json.dumps(static_features(), indent=2) == json.dumps(
        core_golden_features(), indent=2
    ), (
        "the core's `features` differ from tests/data/core-features.json; after "
        f"reviewing the change, rewrite the golden with: {_REGENERATE}"
    )


def test_the_page_names_the_command_that_rewrites_the_golden() -> None:
    assert _REGENERATE in _PAGE.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# what the documents say
# ---------------------------------------------------------------------------

_VERSIONS_HEADING = "## Versions"

# The folders that hold prose a person reads, and the files at the root.
_PROSE_ROOTS = ("docs", ".agents", ".devcontainer", "packages")
_PROSE_FILES = ("README.md", "CLAUDE.md", "AGENTS.md")


def _versions_section() -> str:
    page = _PAGE.read_text(encoding="utf-8")
    assert f"\n{_VERSIONS_HEADING}\n" in page, (
        f"{_PAGE} has no section {_VERSIONS_HEADING!r}"
    )
    return page.split(f"\n{_VERSIONS_HEADING}\n", 1)[1].split("\n## ", 1)[0]


def _prose_files() -> list[Path]:
    found = [_ROOT / name for name in _PROSE_FILES]
    for root in _PROSE_ROOTS:
        found.extend(sorted((_ROOT / root).rglob("*.md")))
    return found


def test_the_page_says_base_is_latest_ubuntu_lts_and_every_version_is_latest() -> None:
    section = _versions_section()

    assert f"{_BASE_NAME}:{_BASE_TAG}" in section
    assert "latest Ubuntu LTS" in section
    assert "arm64" in section and "x86_64" in section
    assert "latest at build time" in section


def test_page_records_the_npm_exception_once_with_evidence_and_a_revisit_note() -> None:
    page = _PAGE.read_text(encoding="utf-8")
    section = _versions_section()

    assert page.count("native binary") == 1, (
        "the evidence is stated once, in the versions section"
    )
    assert "native binary" in section
    assert "`npmVersion`" in section
    assert "revisit" in section
    assert re.search(r"\d{4}-\d{2}-\d{2}", section) is None, "the section names no date"
    assert "%" not in section, "the section names no percentage"


def test_the_page_says_a_tool_ref_pins_the_definition_and_its_versions() -> None:
    """A pinned release gives the files of one release and the versions those files
    resolve to, which the release's own lockfile records. The page must not say it
    gives the same image again."""
    section = collapse(_versions_section())

    assert "pins the definition" in section
    assert "the versions those files resolve to" in section, (
        "the page does not say the pinned release carries the versions its own "
        "lockfile records"
    )
    assert "same image again" not in section, (
        "a pinned release does not give the image again"
    )


def test_the_page_names_no_resolved_version_outside_the_npm_exception() -> None:
    """A version that a build resolved drifts and nothing guarantees it, so the section
    that says everything is the latest names none, and only the evidence of the
    exception names two."""
    section = _versions_section()
    before_the_subsections = section.split("\n### ", 1)[0]

    assert re.search(r"\d+\.\d+", before_the_subsections) is None


def test_the_page_says_python_is_the_newest_line_its_feature_can_verify() -> None:
    """The page says it without a number, so the section before its subsections names no
    version, and points at the section that says what bounds the option and what
    `.python-version` is for, without saying either again."""
    section = _versions_section()
    first_bullets = section.split("\n### ", 1)[0]

    bullets = collapse(first_bullets)
    assert "the newest line its feature can verify" in bullets
    assert (
        "The Python feature installs the line its `version` option names and not "
        "`latest`"
    ) in bullets
    assert (
        "[The Python line section]"
        "(#the-python-line-is-the-newest-one-its-feature-verifies) says what bounds "
        "the option"
    ) in bullets, "the bullet points at the section that holds the bounds"
    assert "major.minor" not in bullets, "the bounds are said in the section only"
    assert "`.python-version`" not in bullets, (
        "what the file is for is said in the section only"
    )
    assert "The Python feature installs the `latest` release" not in section, (
        "the page no longer says the Python feature is at latest"
    )


_PYTHON_HEADING = "### The Python line is the newest one its feature verifies"


def _python_section() -> str:
    page = _PAGE.read_text(encoding="utf-8")
    assert f"\n{_PYTHON_HEADING}\n" in page, (
        f"{_PAGE} has no section {_PYTHON_HEADING!r}"
    )
    return collapse(page.split(f"\n{_PYTHON_HEADING}\n", 1)[1].split("\n## ", 1)[0])


def test_the_section_on_the_python_line_names_the_line_the_feature_is_given() -> None:
    line = ".".join(map(str, _python_line()))
    first = ".".join(map(str, FIRST_LINE_THE_FEATURE_CANNOT_VERIFY))

    section = _python_section()
    assert f"installs the {line} line, the newest the feature verifies" in section, (
        "the section names the line the core gives the feature"
    )
    assert (
        "fails unless the `version` is written as `major.minor`, is below the first "
        f"line the feature cannot verify, {first}, and is not below the floor of "
        "`requires-python` in `pyproject.toml`"
    ) in section, "the section says what bounds the option"
    assert "`.python-version` is the line `uv` uses" in section
    assert "is unrelated to the image's interpreter" in section
    assert "an excerpt of its log is kept as a fixture" in section, (
        "the fixture is lines of a log and not the log"
    )


def test_the_bounds_and_what_the_version_file_is_for_are_said_once() -> None:
    """Each is a fact that a change of the check would have to edit, so the page says it
    in the section on the Python line and nowhere else, and the other places link."""
    page = collapse(_PAGE.read_text(encoding="utf-8"))
    said_once = [
        "is below the first line the feature cannot verify",
        "`.python-version` is the line `uv` uses",
        "is unrelated to the image's interpreter",
    ]

    counts = {phrase: page.count(phrase) for phrase in said_once}
    assert counts == dict.fromkeys(said_once, 1), f"the page says these: {counts}"
    assert "does not name the image's interpreter" not in page, (
        "the second wording of what the file is for is gone"
    )


def test_the_section_on_the_python_line_gives_what_was_measured_once() -> None:
    """The files the feature asks python.org for, and the releases python.org was asked
    about, are the evidence of the bound, and they are said once, in that section."""
    measured = (
        "HEAD requests to python.org answered 200 for a `.sig`, a `.crt` and a "
        "`.sigstore` and 404 for the `.pem` of every release that was checked, "
        "3.13.0, 3.13.9, 3.14.0, 3.14.4, 3.14.11 and 3.15.3"
    )

    assert measured in _python_section()
    assert "`Python-<release>.tgz.pem`" in _python_section()
    said = [
        str(path.relative_to(_ROOT))
        for path in _prose_files()
        if "3.14.4, 3.14.11 and 3.15.3" in collapse(path.read_text(encoding="utf-8"))
    ]
    assert said == ["docs/devcontainer.md"], f"the measurements are said in {said}"


def test_no_document_names_the_codename_base_the_image_was_built_on_before() -> None:
    named = sorted(
        str(path.relative_to(_ROOT))
        for path in _prose_files()
        if "base:noble" in path.read_text(encoding="utf-8")
    )

    assert named == [], f"these documents name the old base image: {named}"


# The pages that say what a build installs. Python is the one tool a build does not take
# at its latest release besides npm, so each of them says that and links to the section
# that gives the reason, which is the one place that says why (`The Python line is the
# newest one its feature verifies`). A page that says every tool is the latest, or that
# nothing pins a feature, says what is not so.
_THE_REASON = "devcontainer.md#the-python-line-is-the-newest-one-its-feature-verifies)"

_PAGES_THAT_NAME_THE_PYTHON_LINE = [
    pytest.param(
        "README.md",
        "except Python, which is the newest line its feature can verify",
        id="the readme",
    ),
    pytest.param(
        "docs/environment-setup.md",
        "the newest Python line its feature can verify",
        id="the setup page",
    ),
    pytest.param(
        "docs/devcontainer.md",
        "the Python feature's `version` option is the one pin",
        id="the lock file item of the container page",
    ),
    pytest.param(
        "docs/devcontainer.md",
        "except that Python is the newest line its feature can verify",
        id="the features item of the container page",
    ),
    pytest.param(
        "docs/devcontainer.md",
        "and that Python is the newest line its feature can verify",
        id="the versions section",
    ),
    pytest.param(
        "docs/devcontainer.md",
        "Besides Python, which is the newest line its feature can verify "
        "([the Python line section]"
        "(#the-python-line-is-the-newest-one-its-feature-verifies) says why)",
        id="the npm section",
    ),
    pytest.param(
        "docs/adr/0004-bundles-and-tool-ref.md",
        "the one option that names a release is the `version` of the Python feature",
        id="the decision of the record",
    ),
    pytest.param(
        "docs/adr/0004-bundles-and-tool-ref.md",
        "which names the newest line the feature can verify",
        id="the line the record names",
    ),
    pytest.param(
        "docs/adr/0004-bundles-and-tool-ref.md",
        "The golden copy of the core's features, which a test holds equal to the "
        "core, repeats that option, and no other file of this repository names a "
        "version for the image",
        id="the record names the golden copy",
    ),
    pytest.param(
        "docs/adr/0004-bundles-and-tool-ref.md",
        "No feature tag is pinned, `node` included",
        id="the consequence of the record",
    ),
    pytest.param(
        "docs/adr/0004-bundles-and-tool-ref.md",
        _THE_REASON,
        id="the record links the reason",
    ),
    pytest.param(
        "docs/adr/0004-bundles-and-tool-ref.md",
        "The npm that ships with Node is an exception of its own, besides Python",
        id="the npm bullet of the record",
    ),
]

_SENTENCES_THAT_SAY_PYTHON_IS_THE_LATEST = [
    pytest.param(
        "README.md",
        "and each is the latest at build time",
        id="the readme",
    ),
    pytest.param(
        "docs/environment-setup.md",
        "the latest Ubuntu LTS, Python and Node LTS",
        id="the setup page",
    ),
    pytest.param(
        "docs/devcontainer.md",
        "Nothing pins a feature in that file or in this one",
        id="the lock file item of the container page",
    ),
    pytest.param(
        "docs/devcontainer.md",
        "Nothing in this repository pins a version",
        id="the versions section",
    ),
    pytest.param(
        "docs/devcontainer.md",
        "The Python feature installs the `latest` release",
        id="the versions item for Python",
    ),
    pytest.param(
        "docs/devcontainer.md",
        "Apart from the base image and Node, which are the latest LTS, it is the one "
        "tool that is not the latest.",
        id="the npm section",
    ),
    pytest.param(
        "docs/adr/0004-bundles-and-tool-ref.md",
        "Nothing pins a feature",
        id="the consequence of the record",
    ),
    pytest.param(
        "docs/adr/0004-bundles-and-tool-ref.md",
        "no file of this repository names a version",
        id="the decision of the record",
    ),
    pytest.param(
        "docs/adr/0004-bundles-and-tool-ref.md",
        "can verify. No other file of this repository names a version for the image",
        id="the record leaves out the golden copy",
    ),
    pytest.param(
        "docs/adr/0004-bundles-and-tool-ref.md",
        "The npm that ships with Node is the one exception.",
        id="the npm bullet of the record",
    ),
]

# Wordings that would tie the image's interpreter to `.python-version`, which is the
# line `uv` uses for the developer's own environment and which the image does not read.
_WORDINGS_THAT_TIE_THE_IMAGE_TO_THE_PYTHON_VERSION_FILE = [
    "the interpreter line `.python-version` names",
    "the interpreter line that `.python-version` names",
    "the Python line `.python-version` names",
    "the line `.python-version` names",
    "which `.python-version` pins",
]


def _flat_page(relative: str) -> str:
    return collapse((_ROOT / relative).read_text(encoding="utf-8"))


@pytest.mark.parametrize(("relative", "phrase"), _PAGES_THAT_NAME_THE_PYTHON_LINE)
def test_a_page_that_says_what_a_build_installs_names_the_python_line(
    relative: str, phrase: str
) -> None:
    assert phrase in _flat_page(relative), f"{relative} does not say: {phrase}"


@pytest.mark.parametrize(
    ("relative", "phrase"), _SENTENCES_THAT_SAY_PYTHON_IS_THE_LATEST
)
def test_no_page_says_python_is_the_latest_or_that_nothing_is_pinned(
    relative: str, phrase: str
) -> None:
    assert phrase not in _flat_page(relative), f"{relative} still says: {phrase}"


@pytest.mark.parametrize(
    "phrase", _WORDINGS_THAT_TIE_THE_IMAGE_TO_THE_PYTHON_VERSION_FILE
)
def test_no_page_says_the_image_follows_the_python_version_file(phrase: str) -> None:
    said = [
        str(path.relative_to(_ROOT))
        for path in _prose_files()
        if phrase in collapse(path.read_text(encoding="utf-8"))
    ]

    assert said == [], f"{said} say: {phrase}"


# ---------------------------------------------------------------------------
# the rule, on features made for the case
# ---------------------------------------------------------------------------

_FEATURE = "ghcr.io/example/features/tool"


@pytest.mark.parametrize(
    ("feature_id", "tag"),
    [
        (f"{_FEATURE}:latest", "latest"),
        (f"{_FEATURE}:1", "1"),
        (f"{_FEATURE}:3.0.1", "3.0.1"),
        (_FEATURE, None),
        (f"{_FEATURE}@sha256:abc", "sha256:abc"),
        ("localhost:5000/features/tool", None),
        ("localhost:5000/features/tool:2", "2"),
    ],
)
def test_the_tag_of_a_feature_id_follows_the_colon_after_the_last_slash(
    feature_id: str, tag: str | None
) -> None:
    assert tag_of(feature_id) == tag


@pytest.mark.parametrize(
    "value", ["3.14", "10.17.0", "v1.2.3", "^11.0.0", "~5", ">=5.0.0", "25", 3, 3.5, 0]
)
def test_an_option_that_picks_a_release_is_found(value: object) -> None:
    assert names_a_release(value)


@pytest.mark.parametrize(
    "value",
    [
        "latest",
        "lts",
        "none",
        "",
        "tmux,vim,jq",
        "googleworkspace/cli",
        "eslint",
        "false",
    ],
)
def test_an_option_that_names_no_release_is_not(value: str) -> None:
    assert not names_a_release(value)


@pytest.mark.parametrize(
    "value", [True, False, None, [], {}, ["3.14"], {"version": "3.14"}]
)
def test_a_switch_and_a_value_that_is_not_text_or_a_number_names_no_release(
    value: object,
) -> None:
    assert not names_a_release(value)


def test_features_at_latest_with_latest_lts_and_none_options_have_no_problem() -> None:
    features = {
        f"{_FEATURE}:latest": {
            "version": "latest",
            "node": "lts",
            "minikube": "none",
            "on": True,
        },
        f"{_FEATURE}-two:latest": {},
        f"{_FEATURE}-three:latest": "not an object",
    }

    assert pin_problems(features) == []


@pytest.mark.parametrize(
    ("feature_id", "options", "fragment"),
    [
        (f"{_FEATURE}:1", {}, "the tag is '1'"),
        (f"{_FEATURE}:1.0.5", {}, "the tag is '1.0.5'"),
        (_FEATURE, {}, "the tag is None"),
        (f"{_FEATURE}@sha256:abc", {}, "the tag is 'sha256:abc'"),
        (f"{_FEATURE}:latest", {"version": "3.14"}, "the option version is '3.14'"),
        (f"{_FEATURE}:latest", {"npmVersion": "^11.0.0"}, "the option npmVersion"),
        (f"{_FEATURE}:latest", {"version": 25}, "the option version is 25"),
        (f"{_FEATURE}:latest", {"helm": "v3.1.0"}, "the option helm"),
    ],
)
def test_a_feature_that_pins_is_a_problem_naming_it_and_what_pins_it(
    feature_id: str, options: object, fragment: str
) -> None:
    problems = pin_problems({feature_id: options})

    assert len(problems) == 1
    assert feature_id in problems[0] and fragment in problems[0]


def test_every_pin_of_every_feature_is_found_in_the_order_the_features_are_given() -> (
    None
):
    features = {
        f"{_FEATURE}-a:1": {"version": "2"},
        f"{_FEATURE}-b:latest": {"version": "3"},
    }

    problems = pin_problems(features)

    assert [problem.partition(":")[0].rpartition("/")[2] for problem in problems] == [
        "tool-a",
        "tool-a",
        "tool-b",
    ]


_PIN = {_FEATURE: {"version": "3.14"}}


def test_a_pin_the_caller_names_is_no_problem_when_the_option_holds_it() -> None:
    features = {f"{_FEATURE}:latest": {"version": "3.14", "other": "latest"}}

    assert pin_problems(features, allowed=_PIN) == []


@pytest.mark.parametrize("value", ["latest", "3.13", "3.14.1", "", 3.14])
def test_an_option_the_caller_pins_is_a_problem_holding_anything_else(
    value: object,
) -> None:
    features = {f"{_FEATURE}:latest": {"version": value}}

    problems = pin_problems(features, allowed=_PIN)

    assert len(problems) == 1
    assert "the option version" in problems[0] and "pins '3.14'" in problems[0]


def test_an_option_the_caller_pins_is_a_problem_when_the_feature_does_not_set_it() -> (
    None
):
    problems = pin_problems({f"{_FEATURE}:latest": {}}, allowed=_PIN)

    assert len(problems) == 1
    assert "the pinned option version is not set" in problems[0]


def test_a_pin_allows_nothing_to_the_other_features_or_the_other_options() -> None:
    features = {
        f"{_FEATURE}:latest": {"version": "3.14", "helm": "v3.1.0"},
        f"{_FEATURE}-two:latest": {"version": "3.14"},
    }

    problems = pin_problems(features, allowed=_PIN)

    assert [problem for problem in problems if "the option helm" in problem] != []
    assert [problem for problem in problems if "tool-two" in problem] != [], (
        "the pin is for the one feature it names"
    )
    assert len(problems) == 2


@pytest.mark.parametrize(
    "other",
    [
        "ghcr.io/other/features/tool:latest",
        "registry.example/features/tool:latest",
        "ghcr.io/example/other/tool:latest",
    ],
    ids=["another namespace", "another registry", "another path"],
)
def test_a_pin_is_for_the_id_it_names_and_not_for_a_feature_that_ends_in_the_same_name(
    other: str,
) -> None:
    problems = pin_problems({other: {"version": "3.14"}}, allowed=_PIN)

    assert len(problems) == 1
    assert other in problems[0]
    assert "the option version is '3.14', a release" in problems[0]
