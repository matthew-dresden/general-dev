"""Release a series after every merge, at the version the merged pull request titles
call for.

A series is a tag prefix and a release name. `publish` reads the subjects merged since
the series' newest release tag and releases at the highest level among them
(`gd_kit.semver` and `gd_kit.conventional` define the reading):

- a subject with `!` makes a major release, `feat` a minor one, and every other approved
  type a patch; a subject without an approved prefix is not a release;
- with no release tag yet, the first release is `gd_kit.semver.INITIAL_VERSION`;
- the new tag is created annotated on the commit being built and pushed, then its GitHub
  Release is created with generated notes;
- when the newest tag has no GitHub Release, which happens when a run pushed the tag and
  then failed, it is created, so running again heals that run;
- a run with nothing merged since the last release changes nothing.

Every git and gh call goes through an injected `Runner`, so the decisions are driven
with a fake and one case drives real git against a local remote. Nothing is hard-coded
about the repository: the remote is an argument, and the repository gh acts on is an
argument, else the checkout gh runs in. Nothing here waits or retries: any failure
raises `CommandError`.
"""

from __future__ import annotations

from pathlib import Path

from gd_kit.runner import Runner, run, run_checked
from gd_kit.semver import (
    NO_PATH_FILTER,
    PathFilter,
    Release,
    latest_release,
    next_release,
    subjects_since,
)


def _repository_args(repository: str | None) -> list[str]:
    return [] if not repository else ["--repo", repository]


def _ensure_github_release(
    runner: Runner, release: Release, release_name: str, repo_args: list[str]
) -> bool:
    """Create the GitHub Release for the tag when it has none; say whether one was
    created."""
    if run(runner, ["gh", "release", "view", release.tag, *repo_args]).returncode == 0:
        return False
    run_checked(
        runner,
        [
            "gh",
            "release",
            "create",
            release.tag,
            "--title",
            f"{release_name} {release.version}",
            "--generate-notes",
            "--verify-tag",
            *repo_args,
        ],
    )
    return True


def publish(
    root: Path,
    *,
    prefix: str,
    release_name: str,
    remote: str,
    runner: Runner,
    repository: str | None = None,
    path_filter: PathFilter = NO_PATH_FILTER,
) -> str:
    """Release what was merged since the last release of `prefix`; say what was done.

    `release_name` is the human name in the tag message and the GitHub Release title,
    followed by the version. `path_filter` narrows which commits count, so one
    repository can release several series, each from the commits that touch its own
    paths.

    Raises:
        SemverError: `prefix` is not a usable tag prefix, or `path_filter` is malformed.
        CommandError: a git or gh command is missing or fails.
    """
    latest = latest_release(runner, root, prefix)
    repo_args = _repository_args(repository)
    done: list[str] = []

    if latest is not None and _ensure_github_release(
        runner, latest, release_name, repo_args
    ):
        done.append(f"released {latest.tag}")

    release = next_release(
        prefix, latest, subjects_since(runner, root, latest, path_filter)
    )
    if release is not None:
        message = f"{release_name} {release.version}"
        run_checked(
            runner, ["git", "-C", str(root), "tag", "-a", release.tag, "-m", message]
        )
        run_checked(
            runner, ["git", "-C", str(root), "push", remote, f"refs/tags/{release.tag}"]
        )
        done.append(f"tagged {release.tag}")
        if _ensure_github_release(runner, release, release_name, repo_args):
            done.append(f"released {release.tag}")

    if done:
        return ", ".join(done)
    since = "the first commit" if latest is None else latest.tag
    return f"no approved title merged since {since}; nothing to release"
