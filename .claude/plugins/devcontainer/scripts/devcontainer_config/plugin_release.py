"""Release the plugin after every merge, at the version the merged pull request titles
call for.

Claude Code installs this repository's plugin from its git repository and finds a
release by the tag `<name>--v<version>`. A consumer that declares a semver range on the
plugin gets the highest tag inside the range, so the tag is the plugin's version and the
only one: the root manifest, `.claude-plugin/plugin.json`, carries `name` and no
`version`, because a `version` there is only a label Claude Code displays, and one that
disagreed with the tag would mislabel the release.

The release itself, reading the titles merged since the last tag and tagging, pushing
and creating the GitHub Release at the version they call for, is `gd_kit.release`, which
any repository can use with its own tag prefix. What this module adds is what only this
repository knows: the series is named by the manifest, so the tag prefix is `<name>--v`
and the release name is `<name>`, and a manifest that carries a `version` is refused.
The repository gh acts on comes from `GITHUB_REPOSITORY`, which GitHub Actions sets,
else from the checkout gh runs in. Any failure raises `ReleaseError` or
`gd_kit.runner.CommandError`, which `main` reports on stderr with exit status 1.

Run it from the repository root, the way `make release` does:

    PYTHONPATH=.claude/plugins/devcontainer/scripts:packages/gd-kit/src \\
        python3 -m devcontainer_config.plugin_release
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from gd_kit import release
from gd_kit.nesting import TooDeepError, parse_json
from gd_kit.runner import REPOSITORY_ENV_VAR, CommandError, Runner, subprocess_runner
from gd_kit.semver import NAME_GRAMMAR, SemverError, validate_name

MANIFEST_RELATIVE = ".claude-plugin/plugin.json"


class ReleaseError(RuntimeError):
    """Raised when the release cannot proceed; the message names the cause and the
    remedy."""


def read_name(manifest: Path) -> str:
    """The plugin name the manifest at `manifest` declares.

    Raises:
        ReleaseError: the file is missing or unreadable, is not a JSON object or is
            nested more than `gd_kit.nesting.MAX_NESTING_DEPTH` levels, its `name` is
            not a lowercase hyphenated name, or it carries a `version`, which the
            release tag replaces.
    """
    try:
        parsed = parse_json(manifest.read_text(encoding="utf-8"), str(manifest))
    except OSError as exc:
        raise ReleaseError(f"ERROR: cannot read {manifest} ({exc})") from exc
    except json.JSONDecodeError as exc:
        raise ReleaseError(f"ERROR: {manifest} is not valid JSON ({exc})") from exc
    except TooDeepError as exc:
        raise ReleaseError(f"ERROR: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ReleaseError(f"ERROR: {manifest} must hold a JSON object")
    name = parsed.get("name")
    try:
        # A name that is not text is refused as the empty name, which no grammar admits.
        validate_name(name if isinstance(name, str) else "", reserved=())
    except SemverError as exc:
        raise ReleaseError(
            f"ERROR: {manifest} 'name' is {name!r}; it must match {NAME_GRAMMAR}"
        ) from exc
    if "version" in parsed:
        raise ReleaseError(
            f"ERROR: {manifest} carries 'version'; remove it. The release tag is the "
            "plugin's version, and a 'version' here would label each release with a "
            "stale number"
        )
    return str(name)


def publish(
    root: Path,
    *,
    remote: str,
    runner: Runner,
    repository: str | None = None,
) -> str:
    """Release what was merged since the last release of the plugin; say what was done.

    Raises:
        ReleaseError: the manifest is unusable.
        CommandError: a git or gh command fails.
    """
    name = read_name(root / MANIFEST_RELATIVE)
    return release.publish(
        root,
        prefix=f"{name}--v",
        release_name=name,
        remote=remote,
        runner=runner,
        repository=repository,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    runner: Runner = subprocess_runner,
) -> int:
    """The command line: publish from `--root`, report on stdout, errors on stderr, exit
    0 or 1."""
    parser = argparse.ArgumentParser(
        prog="plugin_release",
        description="Release the plugin at the version the merged pull request titles "
        "call "
        "for.",
    )
    parser.add_argument(
        "--root", type=Path, default=Path.cwd(), help="the repository root"
    )
    parser.add_argument(
        "--remote", default="origin", help="the git remote that receives the tag"
    )
    args = parser.parse_args(argv)
    environment = os.environ if env is None else env
    try:
        message = publish(
            args.root,
            remote=args.remote,
            runner=runner,
            repository=environment.get(REPOSITORY_ENV_VAR),
        )
    except (ReleaseError, CommandError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
