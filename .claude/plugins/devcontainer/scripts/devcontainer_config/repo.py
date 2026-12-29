"""Where private-file and container-workspace paths live, relative to the repo root.

Every other module in this package takes a root as an argument rather than
discovering one itself, so a test can point the whole package at a temporary
directory instead of the real checkout. Something has to know how to find
that root and how to derive paths beneath it in the first place; that is
this module, which is why it was the first to land. `repo_slug` (below)
reads `devcontainer_config.hostprobe.read_positive_seconds` for its
env-configurable timeout, the same shared reader `transport.py` uses, and
applies `devcontainer_config.tool_ref.parse_origin` to the URL of origin, the
one rule that every reader of origin in Python is held to. Those two are this
module's only intra-package dependencies.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from gd_kit import pathlook
from gd_kit.executables import ExecutableNotFoundError
from gd_kit.launch import TimeoutExpired, launch_bytes
from gd_kit.profile.model import CLAUDE_VOLUME_SUFFIX

from devcontainer_config import tool_ref
from devcontainer_config.hostprobe import HostProbeError, read_positive_seconds

# The project name, pinned (decision D16): every container, volume and label is named
# for it, so a container is the same on every machine whatever the folder its checkout
# sits in is called. This is the one definition. `profile-resolve` prints it for the
# shell scripts, which read it from there instead of deriving a name from the folder,
# and `workspace_name` returns it.
PROJECT_NAME = "general-dev"

# Where the container keeps Claude's state (decision D17): the place the profile's
# claude volume is mounted and the value of CLAUDE_CONFIG_DIR, one constant so the two
# cannot differ.
CLAUDE_STATE_DIR = "/home/vscode/.claude-state"

SHELL_ENV = "shell.env"
DEVCONTAINER_ENV_JSON = "devcontainer-environment-variables.json"

# The two gitignored files a fresh clone does not have (spec Section 1.7),
# ordered as a developer meets them: the shell environment and the devcontainer
# feature environment. The Makefile holds an independent copy of this same
# list in its PRIVATE_FILES variable (spec Section 3.3); that copy must be
# edited alongside this tuple whenever the private-file set changes.
# E1-F4-S1-T2 lands the assertion that keeps the two copies from drifting
# apart.
PRIVATE_FILES: tuple[str, ...] = (SHELL_ENV, DEVCONTAINER_ENV_JSON)

EXAMPLE_SUFFIX = ".example"

# Bounds how long `repo_slug` waits on `git config --get remote.origin.url`,
# a local, network-free read of the checkout's own `.git/config` file. Read
# fresh on every call through `hostprobe.read_positive_seconds`, the single
# shared reader this variable's name and default are resolved against.
# This module holds the single declaration of both names below.
GIT_REMOTE_TIMEOUT_ENV_VAR = "REPO_SLUG_GIT_TIMEOUT_SECONDS"
GIT_REMOTE_TIMEOUT_DEFAULT_SECONDS = 10.0


class RepoError(RuntimeError):
    """Raised when the repository state a caller needs is not there.

    A bare exception message would leave the operator guessing which path
    was probed or which prerequisite was missing; every raise site in this
    module names one or the other explicitly instead of a generic message.
    """


def example_for(relative_path: str) -> str:
    """The committed example a private file is rendered from (spec Section 5.2).

    `render` and `missing_examples` both need this mapping. Keeping the
    suffix here, and only here, is what makes it safe to change the naming
    convention in one place instead of wherever it happened to be repeated.
    """
    return f"{relative_path}{EXAMPLE_SUFFIX}"


def _git_missing(caller: str, task: str) -> RepoError:
    """The error for a `git` that `caller` needed in order to `task` and did not find on
    PATH.

    `gd_kit.launch` looks `git` up on PATH at the call and starts the path it found, so
    the program that runs is the one found, and never a bare name that a working
    directory of its own could resolve differently.
    """
    return RepoError(
        "ERROR: git is not installed\n"
        f"{caller} needs the git binary to {task} and none was found on PATH.\n"
        "Install git and ensure it is on PATH, then retry."
    )


def find_root(start: Path) -> Path:
    """The git repository root containing `start`.

    Asks git rather than walking upward for a `.git` directory, because a
    worktree has a `.git` file, not a directory, and a manual walk would
    resolve to the wrong place there. What git prints is a path, which is bytes of the
    file system and not always text of one encoding, so it is read with `os.fsdecode`.
    Git ends its answer with one newline, which is all that is removed, so a name that
    ends in white space is kept whole and `os.fsencode` of the result is the bytes git
    printed.

    Raises:
        RepoError: if the `git` binary is not on PATH, or if `start` is not
            inside any git repository.
    """
    try:
        completed = launch_bytes(
            ["git", "-C", str(start), "rev-parse", "--show-toplevel"]
        )
    except ExecutableNotFoundError as exc:
        raise _git_missing("find_root", "locate the repository root") from exc
    if completed.returncode != 0:
        raise RepoError(
            f"ERROR: {start} is not inside a git repository\n"
            f"find_root probed {start} with 'git rev-parse --show-toplevel' "
            "and git reported no repository there.\n"
            "Run this from inside a git checkout, or pass the checkout root "
            "explicitly instead of relying on discovery."
        )
    return Path(os.fsdecode(completed.stdout.removesuffix(b"\n")))


def _git_remote_timeout_seconds() -> float:
    """The deadline `repo_slug` gives its git-config read
    (`GIT_REMOTE_TIMEOUT_ENV_VAR`).

    Read fresh on every call, not cached at import time, so a caller that
    sets `REPO_SLUG_GIT_TIMEOUT_SECONDS` before calling `repo_slug` observes
    its own value. Delegates the parse and validation to
    `hostprobe.read_positive_seconds`, the single shared reader this
    variable's name and default are declared against, re-raising its
    `HostProbeError` as `RepoError` so no exception type foreign to this
    module crosses the `repo_slug` boundary.
    """
    try:
        return read_positive_seconds(
            GIT_REMOTE_TIMEOUT_ENV_VAR, GIT_REMOTE_TIMEOUT_DEFAULT_SECONDS
        )
    except HostProbeError as exc:
        raise RepoError(
            f"ERROR: {exc}\n"
            f"Set {GIT_REMOTE_TIMEOUT_ENV_VAR} to a positive number of seconds, "
            f"or unset it to use the default of "
            f"{GIT_REMOTE_TIMEOUT_DEFAULT_SECONDS:g}."
        ) from exc


def _path_of(url: str) -> str:
    """The path of the URL of origin, which is where its repository name is.

    A URL with a scheme has its authority, its query and its fragment taken off, so none
    of them is ever part of a name. An scp-like address (`user@host:path`) has the text
    after its first `:`, and a path is itself. The URL has been through
    `tool_ref.parse_origin`, which refuses white space and every other character that
    is not printable ASCII, so it holds none.
    """
    parts = urlsplit(url)
    if parts.scheme:
        return parts.path
    address, colon, path = url.partition(":")
    return path if colon and "/" not in address else url


def repo_slug(root: Path) -> str:
    """The name of the repository that origin names, which names every docker context.

    `git config --get remote.origin.url`, then the final `/`-delimited segment of the
    path of the URL, then a trailing `.git` removed: `https://host/org/repo.git`,
    `git@host:org/repo.git` and `/srv/git/repo` all name `repo`. The URL is read as
    every command that reads origin reads it, through `tool_ref.parse_origin`, so one
    that holds a password, a character that is not printable ASCII, or a port that is
    not a number, is refused with the message of that rule, which names no part of the
    URL.
    The authority is no part of a path, so an origin with no path is refused where the
    host and the user-info used to be the name.

    Derives the slug from the git remote only; there is no fallback to the
    checkout directory name and no default value on any path.

    Raises:
        RepoError: if the `git` binary is not on PATH, if `GIT_REMOTE_TIMEOUT_ENV_VAR`
            is set to a value `hostprobe.read_positive_seconds` rejects, if the read
            does not answer within the resolved deadline, if no `remote.origin.url` is
            configured for `root`, if the rule for the URL of origin refuses it, if the
            configured URL has no final path segment, or if that final path segment is
            only `.git` and therefore trims down to an empty slug.
        FileNotFoundError: if `root` is not a directory that exists. It is the error
            the system raises for the directory, which it names, and it is not a
            missing `git`, which is a `RepoError`. Every caller reads `root` from
            `find_root`, which fails with a `RepoError` for a start that is not in a
            repository, so `root` is a directory when it gets here.
    """
    timeout = _git_remote_timeout_seconds()
    try:
        completed = launch_bytes(
            ["git", "config", "--get", "remote.origin.url"], cwd=root, timeout=timeout
        )
    except ExecutableNotFoundError as exc:
        raise _git_missing("repo_slug", "read remote.origin.url") from exc
    except TimeoutExpired as exc:
        raise RepoError(
            f"ERROR: git config --get remote.origin.url on {root} did not "
            f"answer within {timeout:g}s\n"
            f"repo_slug bounds this local, network-free config read via "
            f"{GIT_REMOTE_TIMEOUT_ENV_VAR}.\n"
            "Investigate why a local git config read is unexpectedly slow "
            "(for example a stale index.lock or disk contention), or raise "
            f"{GIT_REMOTE_TIMEOUT_ENV_VAR}."
        ) from exc

    remote_url = os.fsdecode(completed.stdout).removesuffix("\n")
    if completed.returncode != 0 or not remote_url:
        raise RepoError(
            f"ERROR: no remote.origin.url is configured for {root}\n"
            "repo_slug derives the repository slug from 'git config --get "
            "remote.origin.url' and git reported no value.\n"
            "Configure a remote named 'origin' on this checkout, or pass "
            "the repository root that has one."
        )
    try:
        tool_ref.parse_origin(remote_url)
    except tool_ref.ToolRefError as exc:
        # The message of the rule names the problem and no part of the URL. What it was
        # raised from is left out of the traceback too, since urllib quotes the address
        # in some errors.
        raise RepoError(str(exc)) from None

    last_segment = _path_of(remote_url).rsplit("/", 1)[-1]
    if not last_segment:
        raise RepoError(
            f"ERROR: no final path segment in remote.origin.url configured "
            f"for {root}\n"
            "repo_slug could not derive a repository slug from the "
            "configured remote.origin.url.\n"
            "Fix the configured remote URL so it ends in a repository name."
        )

    slug = last_segment.removesuffix(".git")
    if not slug:
        raise RepoError(
            f"ERROR: remote.origin.url configured for {root} has no "
            "repository name once a trailing '.git' is removed\n"
            "repo_slug could not derive a non-empty repository slug from "
            "the configured remote.origin.url.\n"
            "Fix the configured remote URL so it ends in a repository name, "
            "not a bare '.git'."
        )
    return slug


def workspace_name(root: Path) -> str:
    """The name the container's workspace folder and project label carry:
    `PROJECT_NAME`.

    The workspace folder is /workspaces/<this name>, and BASH_ENV inside shell.env has
    to agree with it, or every non-interactive shell in the container sources nothing.
    The name does not come from `root`: a checkout in a folder with another name builds
    the same container. `root` stays a parameter so that every caller that names a path
    after the workspace reads the name through this one function, as
    `container_workspace` and `containers.project_label` do.
    """
    return PROJECT_NAME


def container_name(profile: str) -> str:
    """The name of the container built from `profile`: the project's name and the
    profile's."""
    return f"{PROJECT_NAME}-{profile}"


# What a ref is folded with when it becomes a docker tag. A tag holds letters, digits,
# dots, underscores and hyphens, so the slash, the one character of a ref a tag cannot
# hold, folds to a dot. A ref is a commit, or the tag `profiles/<name>/vX.Y.Z` of a
# profile folder, and a profile name follows the name grammar, so everything else in
# it is already a legal tag character.
REF_TAG_SEPARATOR = "."


def image_name(profile: str, profile_ref: str) -> str:
    """The image a build of `profile` is tagged with: the project, the profile and the
    ref its folder was at, with each slash of the ref folded to `REF_TAG_SEPARATOR`.

    The two inputs, the profile and the ref, are the whole of it: no folder enters, so
    two clones of one commit build the same tag whatever their folders are called, and
    two profiles never share a tag, so a clean of one never removes the tag another
    container was built from. The container's `devcontainer.profile.ref` label stays
    where the ref is read from and carries it as it is, slashes included; the tag
    agrees with it.
    """
    return f"{PROJECT_NAME}-{profile}:{profile_ref.replace('/', REF_TAG_SEPARATOR)}"


def workspace_volume(profile: str) -> str:
    """The volume that holds the workspace of the container built from `profile`."""
    return f"{PROJECT_NAME}-{profile}"


def claude_volume(profile: str) -> str:
    """The volume that holds Claude's state for `profile`, and that a rebuild keeps.

    Its name is the workspace volume's name and `CLAUDE_VOLUME_SUFFIX`, so no profile
    may be named to end in the suffix (decision D18):
    `gd_kit.profile.validate.name_problems` refuses one.
    """
    return f"{PROJECT_NAME}-{profile}{CLAUDE_VOLUME_SUFFIX}"


# The two directories of the container user's home that hold the editor's state, and
# that the override mounts the profile's own two VS Code volumes over (issue #108). The
# image makes both owned by the container user, and docker fills an empty volume from
# what the image holds at its mount point when the container is created, so a volume
# the build makes is handed to that user the way the shared pair always was, and no
# chown runs for either one.
VSCODE_SERVER_DIR = "/home/vscode/.vscode-server/bin"
VSCODE_EXTENSIONS_CACHE_DIR = "/home/vscode/.vscode-server/extensionsCache"


def vscode_server_volume(profile: str) -> str:
    """The volume that holds the VS Code server builds of the container built from
    `profile`.

    Its name is the volume the whole engine once shared with the profile after it, so
    the server one window installs is the one that profile's windows run: two profiles
    never share one, and a clean of one profile never takes the server another
    profile's container runs from.
    """
    return f"vscode-server-{PROJECT_NAME}-{profile}"


def vscode_extensions_volume(profile: str) -> str:
    """The volume that holds the extension packages the editor of the container built
    from `profile` caches, named for that profile the way the server volume is."""
    return f"vscode-extensions-cache-{PROJECT_NAME}-{profile}"


def profile_volumes(profile: str) -> tuple[str, str, str, str]:
    """The four volumes the container built from `profile` mounts, in the order
    `profile-list` names them."""
    return (
        workspace_volume(profile),
        claude_volume(profile),
        vscode_server_volume(profile),
        vscode_extensions_volume(profile),
    )


def container_workspace(root: Path, workspaces_root: str = "/workspaces") -> str:
    """The in-container path of the checkout.

    `workspaces_root` is a parameter with this documented default -- matching
    devcontainer.json's workspaceFolder root (spec Section 1.10) -- rather
    than the literal being embedded at each call site that needs it, so
    `render` and `verify` share one definition of where it comes from.
    """
    return f"{workspaces_root}/{workspace_name(root)}"


def private_paths(root: Path) -> dict[str, Path]:
    """Absolute path of every private file under root, keyed by its relative name.

    `render` writes to these paths and `verify` reads them; both need the
    same mapping from the repository-relative name to an absolute location,
    so it is derived here once from PRIVATE_FILES instead of recomputed by
    each caller.
    """
    return {relative: root / relative for relative in PRIVATE_FILES}


def missing_examples(root: Path) -> list[str]:
    """Example paths, under root, that are absent for a private file.

    `render` must refuse before writing either private file if
    even one committed example is missing, rather than leaving a partially
    rendered configuration behind; this is what lets it check that up front.

    Raises:
        OSError: an example's path is one the disk refuses to look up (a folder this
            user may not search, a name too long). That is not an absent example, so
            it is not listed as one.
    """
    return [
        example_for(relative)
        for relative in PRIVATE_FILES
        if not pathlook.is_file(root / example_for(relative))
    ]
