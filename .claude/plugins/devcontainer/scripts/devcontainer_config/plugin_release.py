"""Tag and release the plugin when the version in its manifest is new.

Claude Code installs this repository's plugin from its git repository and finds a release by the
tag `<name>--v<version>`. A consumer that declares a semver range on the plugin gets the highest tag
inside the range, so a release that never gets its tag never reaches anyone. This module is the
whole release step: it reads `name` and `version` from the root manifest,
`.claude-plugin/plugin.json`, and makes sure the tag and a GitHub Release for it exist.

- The tag is new when nobody has made it yet. It is created annotated on the commit being built and
  pushed, after a check that its version is above every release already tagged, so a pull request
  that lowers the version fails instead of publishing an older release.
- The GitHub Release is created when the tag has none. A run that pushed the tag and then failed to
  create the release is therefore healed by running again.
- A merge that does not raise the version finds its tag and its release already there and changes
  nothing.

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

from devcontainer_config.instance_ops import Runner, subprocess_runner

MANIFEST_RELATIVE = ".claude-plugin/plugin.json"

# The environment variable GitHub Actions sets to `owner/name`.
REPOSITORY_ENV_VAR = "GITHUB_REPOSITORY"

_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_VERSION = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")

Version = tuple[int, int, int]


class ReleaseError(RuntimeError):
    """Raised when the release cannot proceed; the message names the cause and the remedy."""


@dataclass(frozen=True)
class PluginRelease:
    """What the manifest says is being released."""

    name: str
    version: str
    # `version` as numbers, so releases compare by value and not as text.
    numbers: Version

    @property
    def tag(self) -> str:
        """The tag Claude Code resolves a plugin version range against."""
        return f"{self.name}--v{self.version}"


def _version_of(text: str) -> Version | None:
    match = _VERSION.match(text)
    return None if match is None else (int(match[1]), int(match[2]), int(match[3]))


def read_release(manifest: Path) -> PluginRelease:
    """The release the manifest at `manifest` names.

    Raises:
        ReleaseError: the file is missing or unreadable, is not a JSON object, or its `name` is not
            a lowercase hyphenated name or its `version` is not a plain `major.minor.patch`.
    """
    try:
        parsed = json.loads(manifest.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ReleaseError(f"ERROR: cannot read {manifest} ({exc})") from exc
    except json.JSONDecodeError as exc:
        raise ReleaseError(f"ERROR: {manifest} is not valid JSON ({exc})") from exc
    if not isinstance(parsed, dict):
        raise ReleaseError(f"ERROR: {manifest} must hold a JSON object")
    name, version = parsed.get("name"), parsed.get("version")
    if not isinstance(name, str) or not _NAME.match(name):
        raise ReleaseError(
            f"ERROR: {manifest} 'name' is {name!r}; it must be a lowercase hyphenated name"
        )
    numbers = _version_of(version) if isinstance(version, str) else None
    if not isinstance(version, str) or numbers is None:
        raise ReleaseError(
            f"ERROR: {manifest} 'version' is {version!r}; it must be a plain major.minor.patch, "
            "the only form a release tag and a consumer's version range compare"
        )
    return PluginRelease(name=name, version=version, numbers=numbers)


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


def _released_versions(runner: Runner, root: Path, release: PluginRelease) -> dict[Version, str]:
    """The versions already tagged `<name>--v<version>`, each with its tag."""
    listed = _run_checked(runner, ["git", "-C", str(root), "tag", "--list", f"{release.name}--v*"])
    versions: dict[Version, str] = {}
    prefix = f"{release.name}--v"
    for tag in listed.split():
        version = _version_of(tag.removeprefix(prefix)) if tag.startswith(prefix) else None
        if version is not None:
            versions[version] = tag
    return versions


def _tag(
    runner: Runner,
    root: Path,
    release: PluginRelease,
    remote: str,
    released: Mapping[Version, str],
) -> None:
    """Create the annotated tag on HEAD and push it, after checking its version is the highest."""
    above = [tag for version, tag in released.items() if version > release.numbers]
    if above:
        raise ReleaseError(
            f"ERROR: {release.tag} is not a new highest release: {sorted(above)[-1]} is already "
            "tagged. Raise 'version' in .claude-plugin/plugin.json above every released version."
        )
    message = f"{release.name} {release.version}"
    _run_checked(runner, ["git", "-C", str(root), "tag", "-a", release.tag, "-m", message])
    _run_checked(runner, ["git", "-C", str(root), "push", remote, f"refs/tags/{release.tag}"])


def _repository_args(repository: str | None) -> list[str]:
    return [] if not repository else ["--repo", repository]


def publish(
    root: Path,
    *,
    remote: str,
    runner: Runner,
    repository: str | None = None,
) -> str:
    """Make the tag and the GitHub Release for the manifest's version exist; say what was done.

    Raises:
        ReleaseError: the manifest is unusable, the version is not above every release already
            tagged, or a git or gh command fails.
    """
    release = read_release(root / MANIFEST_RELATIVE)
    released = _released_versions(runner, root, release)
    done: list[str] = []
    if release.tag not in released.values():
        _tag(runner, root, release, remote, released)
        done.append(f"tagged {release.tag}")

    repo_args = _repository_args(repository)
    has_release = _run(runner, ["gh", "release", "view", release.tag, *repo_args]).returncode == 0
    if not has_release:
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
        done.append(f"released {release.tag}")

    return ", ".join(done) if done else f"{release.tag} is already released; nothing to do"


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    runner: Runner = subprocess_runner,
) -> int:
    """The command line: publish from `--root`, report on stdout, errors on stderr, exit 0 or 1."""
    parser = argparse.ArgumentParser(
        prog="plugin_release",
        description="Tag and release the plugin when the version in its manifest is new.",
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
