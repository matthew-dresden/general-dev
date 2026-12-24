"""A throwaway git repository whose origin names a fixed repository.

A docker context is named `<repo-slug>-<instance>`, and `repo.repo_slug(root)` reads the
URL of `remote.origin` of the checkout it is given. A test that handed such a function
the checkout the suite runs from would expect a name that depends on where its developer
cloned from, and would fail in a clone made from a folder with another name, in a fork
and behind a renamed remote.

A test takes its root from `origin_repo`, or enters one with `enter_origin_repo` when
the code under test finds its root from the working directory
(`repo.find_root(Path.cwd())`), and writes the expected name with `context_name`, so
the expectation follows `ORIGIN_SLUG` and never the real checkout.
`tests/test_origin_independence.py` fails when a test hands the real checkout to a
function that derives such a name.

The slug is the pinned project name. The project may settle on naming a context from the
origin of the checkout or from the pinned name, and a root made here gives the same name
either way, so a test that follows this module holds whichever way that is settled.

Git runs under `gitfixtures.hermetic_git_env`, so neither a machine's git configuration
nor the repository that runs the tests is read, and no command touches a network. The
repository is never committed to, so it carries no identity. Every process is given the
deadline `REPO_ORIGIN_TEST_TIMEOUT_SECONDS` sets.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from devcontainer_config import repo
from devcontainer_config.hostprobe import read_positive_seconds
from gitfixtures import generated_root, hermetic_git_env

_TIMEOUT_ENV_VAR = "REPO_ORIGIN_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

# The repository name the origin of every root made here names, and so the prefix of
# every context name `context_name` returns. Pinned to the project name on purpose, see
# the module docstring.
ORIGIN_SLUG = repo.PROJECT_NAME

# What every context name `context_name` returns starts with.
CONTEXT_PREFIX = f"{ORIGIN_SLUG}-"

# An address no network can serve (RFC 2606), so nothing that reads it can reach a host.
ORIGIN_URL = f"https://example.invalid/org/{ORIGIN_SLUG}.git"


def context_name(instance: str) -> str:
    """The docker context name of `instance` in a root made by `origin_repo`."""
    return f"{CONTEXT_PREFIX}{instance}"


def _git(root: Path, *arguments: str) -> None:
    """`git -C root <arguments>`, failing with what git said when it exits non-zero."""
    command = ["git", "-C", str(root), *arguments]
    done = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
        env=hermetic_git_env(os.environ),
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    if done.returncode != 0:
        raise RuntimeError(
            f"`{' '.join(command)}` exited with status {done.returncode}: "
            f"{done.stderr.strip()}"
        )


def origin_repo(parent: Path) -> Path:
    """A new git repository under `parent` whose `remote.origin.url` is `ORIGIN_URL`.

    The folder has a generated name, so it names nothing a test could take for the slug,
    and `repo.repo_slug` of it is `ORIGIN_SLUG`. `parent` is the caller's, normally a
    test's `tmp_path`.
    """
    root = generated_root(parent)
    _git(root, "init", "--quiet")
    _git(root, "remote", "add", "origin", ORIGIN_URL)
    return root


def enter_origin_repo(parent: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`origin_repo(parent)`, made the working directory until the test ends.

    For code that finds its root from the working directory, as every `main` of the
    transport modules does with `repo.find_root(Path.cwd())`. Without it that code
    reads the checkout the suite was started from.
    """
    root = origin_repo(parent)
    monkeypatch.chdir(root)
    return root
