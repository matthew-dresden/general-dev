"""The hostcreds manifest, its `git` source and the git-creds commands are gone, with all consumers.

A profile declares the secrets, the AWS sessions and the git accounts a container is given, and the
push reads them from it (`tests/test_profile_push_*.py`). The manifest the profile replaces, the
source that resolved a git credential for it, the fragment writer that served `make push-creds`, and
the commands that seeded and checked `~/.git-credentials` from the manifest's git entries were
removed in the same change as everything that named them. Each case here reads the repository as it
is, so a name that comes back, in code, in a script, in the Makefile or in a document, fails one.

This file is the one place the removed names are written, so it is not among the files it reads.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from devcontainer_config import gitcreds, hostcreds
from gitfixtures import run_cli
from push_wire_support import ROOT

# The names the manifest path was made of. Each is specific enough that it names that path and
# nothing else in the repository, when it is read as a whole name: the engine manifest has its own
# `ENGINE_MANIFEST_FILENAME`, which holds `MANIFEST_FILENAME` as a part and is not this one.
REMOVED_NAMES = (
    "MANIFEST_FILENAME",
    "MANIFEST_EXAMPLE_FILENAME",
    "load_manifest",
    "SOURCE_GIT",
    "resolve_git",
    "write_fragment",
    "creds-fragments",
    "git-creds-seed",
    "git-creds-verify",
    "hostcreds.map",
    "hostcreds manifest",
    "PRIVATE_FILES_AND_MANIFEST",
    "rdc_push_creds",
    "rdc_seed_git_credentials",
    "rdc_verify_one",
    "username_rules",
    "UsernameRule",
    "SeedResult",
)

# What the modules that survive no longer have.
REMOVED_ATTRIBUTES = {
    hostcreds: (
        "MANIFEST_FILENAME",
        "MANIFEST_EXAMPLE_FILENAME",
        "SOURCE_GIT",
        "ManifestError",
        "manifest_path",
        "load_manifest",
        "resolve_git",
        "write_fragment",
    ),
    gitcreds: (
        "username_rules",
        "UsernameRule",
        "resolve_accounts",
        "SeedResult",
        "seed",
        "verify",
    ),
}


def tracked_files() -> list[Path]:
    """Every file git tracks outside `tests/`, which is where a removal is asserted."""
    listed = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"], check=True, capture_output=True, text=True
    ).stdout
    paths = [Path(name) for name in listed.split("\0") if name]
    return [path for path in paths if path.parts[0] != "tests" and (ROOT / path).is_file()]


def names_it(name: str, content: bytes) -> bool:
    """Whether `content` holds `name` as a whole name, not as the tail or head of a longer one."""
    return (
        re.search(rb"(?<![A-Za-z0-9_])" + re.escape(name.encode()) + rb"(?![A-Za-z0-9_])", content)
        is not None
    )


@pytest.mark.parametrize("name", REMOVED_NAMES)
def test_a_removed_name_is_in_no_tracked_file_outside_the_tests(name: str) -> None:
    holders = [str(path) for path in tracked_files() if names_it(name, (ROOT / path).read_bytes())]

    assert holders == [], f"{name} is still named in: {holders}"


def test_no_tracked_file_is_the_manifest_or_its_example() -> None:
    names = [str(path) for path in tracked_files() if "hostcreds.map" in path.name]

    assert names == []


@pytest.mark.parametrize(
    ("module", "name"),
    [(module, name) for module, names in REMOVED_ATTRIBUTES.items() for name in names],
    ids=lambda value: getattr(value, "__name__", value),
)
def test_a_removed_name_is_not_in_the_module_that_had_it(module: object, name: str) -> None:
    assert not hasattr(module, name), f"{getattr(module, '__name__', module)}.{name} is back"


@pytest.mark.parametrize("command", ["creds-fragments", "git-creds-seed", "git-creds-verify"])
def test_a_removed_command_is_not_one_the_cli_has(
    command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run_cli(monkeypatch, ROOT, [command])

    assert code == 2
    assert f"invalid choice: '{command}'" in capsys.readouterr().err
