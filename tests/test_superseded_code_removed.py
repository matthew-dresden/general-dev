"""The code that moved into `gd_kit` is gone from `devcontainer_config`, and nothing
refers to it.

A function that moved is replaced in one change: every caller, test and document points
at the new home, and the old definition is deleted rather than kept as a second copy
that could drift. These cases are that rule made executable, in four parts:

- the modules that moved whole no longer exist under `devcontainer_config`;
- the modules that moved in part no longer define what moved;
- no tracked file outside this one names a moved module or function by its old address;
- no tracked file outside this one names a removed name at all, bare or qualified, in
  code, a docstring, a comment or a document.

This file is excluded from its own scan, so it names what it checks.
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gd_kit.executables import resolve_executable

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "SUPERSEDED_CODE_REMOVED_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

_PACKAGE = "devcontainer_config"
_SCRIPTS = Path(".claude") / "plugins" / "devcontainer" / "scripts" / _PACKAGE
_KIT = Path("packages") / "gd-kit" / "src" / "gd_kit"

# Moved whole: the module file is the unit.
_MOVED_WHOLE = ("conventional", "githooks")

# Moved in part: the names the old module no longer defines.
_MOVED_IN_PART = {
    "plugin_release": (
        "PluginRelease",
        "INITIAL_VERSION",
        "Version",
        "bump",
        "latest_release",
        "next_release",
    ),
    "secrets": (
        "PatternDetector",
        "Detector",
        "Finding",
        "ScanSources",
        "SecretScanError",
        "SAMPLE_PREFIXES",
        "PATTERNS",
        "DETECTORS_BY_ID",
        "build_registry",
        "scan_lines",
        "render_finding",
        "run_git",
        "staged_paths",
        "staged_blob",
        "StagedFinding",
        "added_lines",
        "commits_in_range",
        "empty_tree_object_id",
        "RangeFinding",
    ),
    # The rules for a secret entry moved to `gd_kit.profile.secret_entry`, which a
    # profile's `secrets` reads too: the name grammar, the reserved names, the label
    # rule, the AWS variable names the reserved set holds, and the messages built from
    # them.
    "hostcreds": (
        "_CREDENTIAL_NAME_PATTERN",
        "_RESERVED_CREDENTIAL_NAMES",
        "_UNSAFE_LABEL_CHARACTERS",
        "_AWS_ENVIRONMENT_VARS",
        "_invalid_name_problem",
        "_reserved_name_problem",
        "_non_string_label_problem",
        "_unsafe_label_problem",
    ),
}


# Names the move deleted outright: no module defines any of them now, so a bare mention
# anywhere is a reference to something that does not exist. Each is checked below
# against the modules that could define it, so the list cannot go stale silently. This
# file is excluded from its own scan (see `_tracked_text_files`), so it may spell them
# out.
_REMOVED_NAMES = (
    "ScanSources",
    "_scan_sources",
    "DETECTORS_BY_ID",
    "PATTERNS",
    "PluginRelease",
)


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _defined_names(relative: Path) -> set[str]:
    """Every module-level name a file defines, whether by def, class or assignment."""
    tree = ast.parse((_root() / relative).read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _tracked_text_files() -> list[Path]:
    done = subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(_root()),
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    files: list[Path] = []
    for name in done.stdout.splitlines():
        path = _root() / name
        if (
            not path.is_file()
            or path.is_symlink()
            or Path(name) == Path(__file__).relative_to(_root())
        ):
            continue
        try:
            path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        files.append(Path(name))
    return files


@pytest.mark.parametrize("module", _MOVED_WHOLE)
def test_a_module_that_moved_whole_is_gone_from_the_old_package(module: str) -> None:
    assert not (_root() / _SCRIPTS / f"{module}.py").exists()
    assert (_root() / _KIT / f"{module}.py").is_file()


@pytest.mark.parametrize(("module", "names"), sorted(_MOVED_IN_PART.items()))
def test_a_module_that_moved_in_part_no_longer_defines_what_moved(
    module: str, names: tuple[str, ...]
) -> None:
    defined = _defined_names(_SCRIPTS / f"{module}.py")

    assert sorted(defined & set(names)) == []


# The one place an old address survives on purpose: the marker line an earlier release
# wrote into every hook it installed. This repository's `make hooks-install` gives that
# exact line to `gd_kit.githooks` as an earlier marker so that it upgrades the hook, so
# the line quotes the old module name as text a hook file holds, not as an import.
_LEGACY_MARKER_LEAD = "# Written by "


def test_no_file_names_a_moved_module_by_its_old_address() -> None:
    old_addresses = [
        rf"(?<!{re.escape(_LEGACY_MARKER_LEAD)})"
        + re.escape(f"{_PACKAGE}.{module}")
        + r"\b"
        for module in _MOVED_WHOLE
    ] + [rf"from {_PACKAGE} import [^\n]*\b{module}\b" for module in _MOVED_WHOLE]
    pattern = re.compile("|".join(old_addresses))
    offenders: list[str] = []
    for relative in _tracked_text_files():
        for number, line in enumerate(
            (_root() / relative).read_text(encoding="utf-8").splitlines(), 1
        ):
            if pattern.search(line):
                offenders.append(f"{relative}:{number}: {line.strip()[:120]}")

    assert offenders == []


def test_no_file_reads_a_moved_function_from_the_modules_it_left() -> None:
    """`secrets.run_git` is an old address; `gd_kit.gitcmd.run_git` and `secrets_scan.X`
    are not."""
    attribute_forms = [
        rf"(?:(?<![\w.])|(?<={_PACKAGE}\.)){module}\.{name}\b"
        for module, names in _MOVED_IN_PART.items()
        for name in names
    ]
    pattern = re.compile("|".join(attribute_forms))
    offenders: list[str] = []
    for relative in _tracked_text_files():
        for number, line in enumerate(
            (_root() / relative).read_text(encoding="utf-8").splitlines(), start=1
        ):
            offenders.extend(
                f"{relative}:{number}: {hit}" for hit in pattern.findall(line)
            )

    assert offenders == []


def _module_files() -> list[Path]:
    """Every module of the kit and of `devcontainer_config`, relative to the root."""
    return [
        path.relative_to(_root())
        for directory in (_KIT, _SCRIPTS)
        for path in sorted((_root() / directory).glob("*.py"))
    ]


@pytest.mark.parametrize("name", _REMOVED_NAMES)
def test_a_removed_name_is_defined_nowhere(name: str) -> None:
    """The list above only means something while it names things that really are
    gone."""
    definers = [
        str(relative)
        for relative in _module_files()
        if name in _defined_names(relative)
    ]

    assert definers == []


def test_no_file_mentions_a_removed_name() -> None:
    """A docstring that cites a deleted class sends the reader looking for it."""
    pattern = re.compile(
        r"(?<![\w.])(?:" + "|".join(map(re.escape, _REMOVED_NAMES)) + r")(?![\w])"
    )
    offenders: list[str] = []
    for relative in _tracked_text_files():
        for number, line in enumerate(
            (_root() / relative).read_text(encoding="utf-8").splitlines(), start=1
        ):
            offenders.extend(
                f"{relative}:{number}: {hit}" for hit in pattern.findall(line)
            )

    assert offenders == []
