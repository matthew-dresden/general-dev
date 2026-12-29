"""Shared helpers for the profile selection suites: a profiles repository, a fake git, a
CLI run.

`devcontainer_config.profile_select` turns `PROFILE`, `GD_PROFILES_DIR` and `ENGINE`
into the keys a build needs, so its suites need three things: a real profiles repository
to point `GD_PROFILES_DIR` at, a fake `git` runner that answers the decision logic
without a repository, and a way to run `python3 -m devcontainer_config.cli
profile-resolve` the way make will, in a child process with a controlled environment.

`select_module` imports the module when a case runs and `pytest.fail`s naming the module
while it does not exist, which the suites written before the module did still rely on.
`select_with` calls the module imported at the top of this file, so the selection it
returns has its own type.

The profiles written here are the C1a fixture profile with its engine changed, so each
one is valid and names the single thing a case is about. Every git repository is built
under `tmp_path` through the shared git fixtures, which run git with its configuration
set by the repository alone.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType

import pytest
from devcontainer_config import profile_select
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.executables import resolve_executable
from gitfixtures import commit_text, generated_root, init_repo
from profile_support import changed, fixture_document

_MODULE = "devcontainer_config.profile_select"

# The one literal the plan pins: every container, volume and label is named for it.
PINNED_PROJECT_NAME = "general-dev"

# The profile most cases are about, and the variable that says where the profiles
# repository is.
PROFILE = "demo"
PROFILES_VARIABLE = "GD_PROFILES_DIR"

# The variables `profile-resolve` reads, and the one the container script reads that a
# selection must not inherit. A child process starts without any of them, so a run says
# only what its case sets.
SELECTION_VARIABLES = (
    "PROFILE",
    "GD_PROFILES_DIR",
    "ENGINE",
    "ALLOW_UNSAVED",
    "ALLOW_UNPUSHED",
)

# The keys `profile-resolve` prints, in the order it prints them.
RESOLVE_KEYS = (
    "PROJECT_NAME",
    "PROFILE",
    "PROFILE_FILE",
    "PROFILE_REF",
    "TOOL_REF",
    "ENGINE",
    "INSTANCE",
    "CONTAINER_NAME",
    "WORKSPACE_VOLUME",
    "CLAUDE_VOLUME",
    "VSCODE_SERVER_VOLUME",
    "VSCODE_EXTENSIONS_VOLUME",
)

_TIMEOUT_ENV_VAR = "PROFILE_SELECT_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0


def subprocess_timeout() -> float:
    """The seconds one git or child process of a case may take, read from the
    environment.

    Every subprocess a case in the profile and guard suites starts is given this bound,
    so a command that hangs fails the case instead of the run.
    """
    return read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)


_ROOT = Path(__file__).resolve().parents[1]
_SOURCE_TREES = (
    _ROOT / ".claude" / "plugins" / "devcontainer" / "scripts",
    _ROOT / "packages" / "gd-kit" / "src",
)

# git's exit status for a command that cannot run where it was told to.
GIT_FATAL = 128


def select_module() -> ModuleType:
    """`devcontainer_config.profile_select`, imported now; the case fails naming it
    until then."""
    try:
        return importlib.import_module(_MODULE)
    except ModuleNotFoundError as error:
        if error.name != _MODULE:
            raise
        pytest.fail(f"{_MODULE} does not exist yet", pytrace=False)


# ---------------------------------------------------------------------------
# a profiles repository
# ---------------------------------------------------------------------------


def valid_documents(*names: str, engine: object = "local") -> dict[str, object]:
    """A valid profile document for each of `names`, all running on `engine`."""
    return {name: changed(fixture_document(), (("engine",), engine)) for name in names}


def profile_file(root: Path, name: str = PROFILE) -> Path:
    """Where `profiles_repo` put the profile called `name`."""
    return root / "profiles" / name / "profile.json"


def git(root: Path, *args: str) -> str:
    """`git -C <root> <args>`, which must succeed; its stdout."""
    done = subprocess.run(
        [resolve_executable("git"), "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=subprocess_timeout(),
    )
    return done.stdout


def profiles_repo(
    tmp_path: Path, documents: Mapping[str, object], folder: str = ""
) -> Path:
    """A git repository with a committed `<folder>/profiles/<name>/profile.json` per
    document.

    `folder` is where `GD_PROFILES_DIR` points inside the repository; empty is the
    repository root. The first commit holds a README alone, so a repository with no
    profile still has a HEAD.
    """
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "README.md", "profiles\n", "seed")
    for name, document in documents.items():
        relative = "/".join(
            part for part in (folder, "profiles", name, "profile.json") if part
        )
        commit_text(
            root, relative, json.dumps(document, indent=2) + "\n", f"add {name}"
        )
    return root


def pushed(root: Path) -> Path:
    """`root` with a bare `origin` that holds every commit and is the branch's
    upstream."""
    origin = root.parent / f"origin-{uuid.uuid4().hex}.git"
    subprocess.run(
        [resolve_executable("git"), "init", "--bare", str(origin)],
        check=True,
        capture_output=True,
        timeout=subprocess_timeout(),
    )
    git(root, "remote", "add", "origin", str(origin))
    git(root, "push", "--set-upstream", "origin", "HEAD")
    return root


def select_with(
    root: Path | str,
    runner: FakeGit,
    *,
    profile: str | None = PROFILE,
    engine: str | None = None,
    allow_unsaved: bool = False,
) -> profile_select.Selection:
    """`resolve` of the selection with the fake git."""
    return profile_select.resolve(
        profiles_dir=str(root),
        profile=profile,
        engine=engine,
        allow_unsaved=allow_unsaved,
        runner=runner,
    )


# ---------------------------------------------------------------------------
# a run of the command
# ---------------------------------------------------------------------------


def child_environment(selection: Mapping[str, str]) -> dict[str, str]:
    """The session's environment without the selection variables, with `selection` set.

    The session environment is already free of every variable that points git at a
    repository (the conftest makes it so), and the child keeps it that way.
    """
    environment = {
        name: value
        for name, value in os.environ.items()
        if name not in SELECTION_VARIABLES
    }
    environment["PYTHONPATH"] = os.pathsep.join(str(tree) for tree in _SOURCE_TREES)
    environment.update(selection)
    return environment


def run_module(
    args: Sequence[str], selection: Mapping[str, str], cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """`python3 -m devcontainer_config.cli <args>` in a child process that sees only
    `selection`.

    `cwd` is where the child runs, for a case about a relative path.
    """
    return subprocess.run(
        [sys.executable, "-m", "devcontainer_config.cli", *args],
        capture_output=True,
        text=True,
        env=child_environment(selection),
        cwd=cwd,
        check=False,
        timeout=subprocess_timeout(),
    )


def resolve(**selection: str) -> subprocess.CompletedProcess[str]:
    """`profile-resolve` over the selection the keyword arguments name."""
    return run_module(["profile-resolve"], selection)


def resolve_in(cwd: Path, **selection: str) -> subprocess.CompletedProcess[str]:
    """`profile-resolve` run from the directory `cwd`, for a case about a relative
    path."""
    return run_module(["profile-resolve"], selection, cwd)


def keys_of(stdout: str) -> dict[str, str]:
    """The `KEY=VALUE` lines of `stdout`, in the order printed; a line without `=`
    fails."""
    keys: dict[str, str] = {}
    for line in stdout.splitlines():
        key, separator, value = line.partition("=")
        assert separator, f"not a KEY=VALUE line: {line!r}"
        keys[key] = value
    return keys


# ---------------------------------------------------------------------------
# a fake git
# ---------------------------------------------------------------------------


def completed(
    stdout: str = "", returncode: int = 0, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


# What the fake answers for the blob of the profile file, both as HEAD holds it and as
# the work tree does, so by default the file is the committed one.
BLOB = f"{'e' * 40}\n"


class FakeGit:
    """A `Runner` that answers the git commands the selection runs, and records every
    one.

    Each command is `git -C <profiles dir> <words>`. The answer is chosen by the first
    word, and for `rev-parse` and `log` by the second, so a case sets only what it is
    about: `ahead` is the `log` of the commits that are not pushed, and `commit` the
    `rev-list -1` that names the last commit of the profile's folder. A command with no
    answer, or one that does not start `git -C`, is a test-authoring bug and fails the
    case instead of being answered with a default. `calls` holds the words after the
    directory, in order.
    """

    def __init__(
        self,
        *,
        toplevel: subprocess.CompletedProcess[str] | None = None,
        status: subprocess.CompletedProcess[str] | None = None,
        ahead: subprocess.CompletedProcess[str] | None = None,
        tags: subprocess.CompletedProcess[str] | None = None,
        commit: subprocess.CompletedProcess[str] | None = None,
        committed: subprocess.CompletedProcess[str] | None = None,
        held: subprocess.CompletedProcess[str] | None = None,
        branch: subprocess.CompletedProcess[str] | None = None,
    ) -> None:
        self.directories: list[str] = []
        self.calls: list[tuple[str, ...]] = []
        self._answers: dict[str, subprocess.CompletedProcess[str]] = {
            "rev-parse --show-toplevel": toplevel or completed("/repository\n"),
            "rev-parse --verify": committed or completed(BLOB),
            "hash-object": held or completed(BLOB),
            "status": status or completed(""),
            "log --oneline": ahead or completed(""),
            "rev-list": commit or completed(f"{'a' * 40}\n"),
            "tag": tags or completed(""),
            "symbolic-ref": branch or completed("refs/heads/main\n"),
        }

    def __call__(
        self, argv: Sequence[str], stdin: str | None
    ) -> subprocess.CompletedProcess[str]:
        assert argv[:2] == ["git", "-C"], f"not a git -C command: {list(argv)!r}"
        assert stdin is None, "the selection never feeds git a standard input"
        words = tuple(argv[3:])
        self.directories.append(argv[2])
        self.calls.append(words)
        key = " ".join(words[:2]) if words[0] in ("rev-parse", "log") else words[0]
        assert key in self._answers, f"no answer for git {' '.join(words)}"
        return self._answers[key]

    def ran(self, subcommand: str) -> list[tuple[str, ...]]:
        """The recorded commands that start with `subcommand`."""
        return [words for words in self.calls if words[0] == subcommand]
