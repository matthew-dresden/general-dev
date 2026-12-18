"""Release the plugin after every merge, at the version the merged pull request titles call for.

Claude Code installs this repository's plugin from its git repository and finds a release by the
tag `<name>--v<version>`. A consumer that declares a semver range on the plugin gets the highest tag
inside the range, so the tag is the plugin's version and the only one: the root manifest,
`.claude-plugin/plugin.json`, carries `name` and no `version`, because a `version` there is only a
label Claude Code displays, and one that disagreed with the tag would mislabel the release.

A pull request merges by squash with its title as the commit's subject, so the subjects on `main`
since the last release tag are the titles merged since then. `devcontainer_config.conventional`
reads them, and this module releases at the highest level among them:

- a subject with `!` makes a major release, `feat` a minor one, and every other approved type a
  patch; a subject without an approved prefix is not a release;
- with no release tag yet, the first release is `INITIAL_VERSION`;
- the new tag is created annotated on the commit being built and pushed, then its GitHub Release is
  created with generated notes;
- when the newest tag has no GitHub Release, which happens when a run pushed the tag and then
  failed, it is created, so running again heals that run;
- a run with nothing merged since the last release changes nothing.

Every git and gh call goes through an injected `Runner`, the shape
`devcontainer_config.instance_ops` defines, so the unit suite drives the decisions with a fake and
one case drives real git against a local remote. Nothing is hard-coded about the repository: the
remote is an argument, and the repository gh acts on comes from `GITHUB_REPOSITORY`, which GitHub
Actions sets, else from the checkout gh runs in. Nothing here waits or retries: any failure raises
`ReleaseError`, which `main` reports on stderr with exit status 1.

Run it from the repository root, the way `.github/workflows/release.yml` does:

    PYTHONPATH=.claude/plugins/devcontainer/scripts python3 -m devcontainer_config.plugin_release
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from devcontainer_config.conventional import Level, release_level
from devcontainer_config.instance_ops import Runner, subprocess_runner

MANIFEST_RELATIVE = ".claude-plugin/plugin.json"

# The environment variable GitHub Actions sets to `owner/name`.
REPOSITORY_ENV_VAR = "GITHUB_REPOSITORY"

Version = tuple[int, int, int]

INITIAL_VERSION: Version = (0, 1, 0)

_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_VERSION = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


class ReleaseError(RuntimeError):
    """Raised when the release cannot proceed; the message names the cause and the remedy."""


@dataclass(frozen=True)
class PluginRelease:
    """One release of the plugin."""

    name: str
    numbers: Version

    @property
    def version(self) -> str:
        return ".".join(map(str, self.numbers))

    @property
    def tag(self) -> str:
        """The tag Claude Code resolves a plugin version range against."""
        return f"{self.name}--v{self.version}"


def _version_of(text: str) -> Version | None:
    match = _VERSION.match(text)
    return None if match is None else (int(match[1]), int(match[2]), int(match[3]))


def bump(numbers: Version, level: Level) -> Version:
    """The version after `numbers` at `level`."""
    major, minor, patch = numbers
    if level is Level.MAJOR:
        return (major + 1, 0, 0)
    if level is Level.MINOR:
        return (major, minor + 1, 0)
    return (major, minor, patch + 1)


def read_name(manifest: Path) -> str:
    """The plugin name the manifest at `manifest` declares.

    Raises:
        ReleaseError: the file is missing or unreadable, is not a JSON object, its `name` is not a
            lowercase hyphenated name, or it carries a `version`, which the release tag replaces.
    """
    try:
        parsed = json.loads(manifest.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ReleaseError(f"ERROR: cannot read {manifest} ({exc})") from exc
    except json.JSONDecodeError as exc:
        raise ReleaseError(f"ERROR: {manifest} is not valid JSON ({exc})") from exc
    if not isinstance(parsed, dict):
        raise ReleaseError(f"ERROR: {manifest} must hold a JSON object")
    name = parsed.get("name")
    if not isinstance(name, str) or not _NAME.match(name):
        raise ReleaseError(
            f"ERROR: {manifest} 'name' is {name!r}; it must be a lowercase hyphenated name"
        )
    if "version" in parsed:
        raise ReleaseError(
            f"ERROR: {manifest} carries 'version'; remove it. The release tag is the plugin's "
            "version, and a 'version' here would label each release with a stale number"
        )
    return name


def _run(runner: Runner, argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """One command, with a missing binary reported as the cause instead of a traceback."""
    try:
        return runner(argv, None)
    except FileNotFoundError as exc:
        raise ReleaseError(f"ERROR: {argv[0]} is not installed or not on PATH") from exc


def _run_checked(runner: Runner, argv: Sequence[str]) -> str:
    """The stdout of `argv`, which must exit 0; a failure carries the command and its stderr."""
    done = _run(runner, argv)
    if done.returncode != 0:
        raise ReleaseError(
            f"ERROR: {' '.join(argv)} exited {done.returncode}: {done.stderr.strip()}"
        )
    return done.stdout


def latest_release(runner: Runner, root: Path, name: str) -> PluginRelease | None:
    """The highest release already tagged `<name>--v<version>`, or None before the first."""
    listed = _run_checked(runner, ["git", "-C", str(root), "tag", "--list", f"{name}--v*"])
    prefix = f"{name}--v"
    versions = [
        version
        for tag in listed.split()
        if tag.startswith(prefix) and (version := _version_of(tag.removeprefix(prefix)))
    ]
    return PluginRelease(name, max(versions)) if versions else None


def _subjects_since(runner: Runner, root: Path, latest: PluginRelease | None) -> list[str]:
    """The subject of every commit on HEAD after `latest`, or of every commit before a release."""
    revisions = "HEAD" if latest is None else f"refs/tags/{latest.tag}..HEAD"
    listed = _run_checked(runner, ["git", "-C", str(root), "log", "--format=%s", revisions])
    return listed.splitlines()


def next_release(
    name: str, latest: PluginRelease | None, subjects: Sequence[str]
) -> PluginRelease | None:
    """The release the subjects since `latest` call for, or None when none of them is a release."""
    level = release_level(subjects)
    if level is None:
        return None
    if latest is None:
        return PluginRelease(name, INITIAL_VERSION)
    return PluginRelease(name, bump(latest.numbers, level))


def _repository_args(repository: str | None) -> list[str]:
    return [] if not repository else ["--repo", repository]


def _ensure_github_release(runner: Runner, release: PluginRelease, repo_args: list[str]) -> bool:
    """Create the GitHub Release for the tag when it has none; say whether one was created."""
    if _run(runner, ["gh", "release", "view", release.tag, *repo_args]).returncode == 0:
        return False
    _run_checked(
        runner,
        [
            "gh",
            "release",
            "create",
            release.tag,
            "--title",
            f"{release.name} {release.version}",
            "--generate-notes",
            "--verify-tag",
            *repo_args,
        ],
    )
    return True


def publish(
    root: Path,
    *,
    remote: str,
    runner: Runner,
    repository: str | None = None,
) -> str:
    """Release what was merged since the last release; say what was done.

    Raises:
        ReleaseError: the manifest is unusable, or a git or gh command fails.
    """
    name = read_name(root / MANIFEST_RELATIVE)
    latest = latest_release(runner, root, name)
    repo_args = _repository_args(repository)
    done: list[str] = []

    if latest is not None and _ensure_github_release(runner, latest, repo_args):
        done.append(f"released {latest.tag}")

    release = next_release(name, latest, _subjects_since(runner, root, latest))
    if release is not None:
        message = f"{release.name} {release.version}"
        _run_checked(runner, ["git", "-C", str(root), "tag", "-a", release.tag, "-m", message])
        _run_checked(runner, ["git", "-C", str(root), "push", remote, f"refs/tags/{release.tag}"])
        done.append(f"tagged {release.tag}")
        if _ensure_github_release(runner, release, repo_args):
            done.append(f"released {release.tag}")

    if done:
        return ", ".join(done)
    since = "the first commit" if latest is None else latest.tag
    return f"no approved title merged since {since}; nothing to release"


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    runner: Runner = subprocess_runner,
) -> int:
    """The command line: publish from `--root`, report on stdout, errors on stderr, exit 0 or 1."""
    parser = argparse.ArgumentParser(
        prog="plugin_release",
        description="Release the plugin at the version the merged pull request titles call for.",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="the repository root")
    parser.add_argument("--remote", default="origin", help="the git remote that receives the tag")
    args = parser.parse_args(argv)
    environment = os.environ if env is None else env
    try:
        message = publish(
            args.root,
            remote=args.remote,
            runner=runner,
            repository=environment.get(REPOSITORY_ENV_VAR),
        )
    except ReleaseError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
