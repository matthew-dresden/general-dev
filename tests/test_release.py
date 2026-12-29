"""`gd_kit.release`: tag, push and release at the version the merged titles call for.

The decisions are driven with a fake runner that answers each git and gh command from a
table, so every branch (a feature, a fix, a breaking change, nothing to release, the
first release, a tag whose GitHub Release is missing, each command failing, a binary
missing) is one short case. The tag prefix and the release name are arguments, so each
case also shows that one series never reads another's tags, and that the GitHub Release
title comes from the release name rather than the prefix. One case runs real git against
a local bare remote with a path filter, to show that the tags it creates are annotated,
land on the remote, sit on the commit being built, and follow only the commits the
filter admits.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.executables import resolve_executable
from gd_kit.release import publish
from gd_kit.runner import CommandError, subprocess_runner
from gd_kit.semver import NO_PATH_FILTER, PathFilter
from gitfixtures import commit_text, generated_root, init_repo
from release_fakes import FakeRunner, completed

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "RELEASE_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

PREFIX = "sample--v"
TITLE = "Sample Plugin"
LATEST = f"{PREFIX}0.3.0"
NEXT_MINOR = f"{PREFIX}0.4.0"
NEXT_PATCH = f"{PREFIX}0.3.1"


def _publish(
    runner: FakeRunner,
    *,
    repository: str | None = None,
    path_filter: PathFilter = NO_PATH_FILTER,
) -> str:
    return publish(
        Path("repo"),
        prefix=PREFIX,
        release_name=TITLE,
        remote="origin",
        runner=runner,
        repository=repository,
        path_filter=path_filter,
    )


# ---------------------------------------------------------------------------
# the decisions
# ---------------------------------------------------------------------------


def test_a_merged_feature_is_tagged_pushed_and_released_as_the_next_minor() -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["feat(release): tag from the title"])
    message = _publish(runner)

    assert message == f"tagged {NEXT_MINOR}, released {NEXT_MINOR}"
    assert runner.verbs() == [
        "tag --list",
        "release view",
        "log --format=%s",
        "tag -a",
        "push origin",
        "release view",
        "release create",
    ]
    assert runner.call("log --format=%s")[-1] == f"refs/tags/{LATEST}..HEAD"
    assert runner.call("tag -a")[-4:] == ["-a", NEXT_MINOR, "-m", f"{TITLE} 0.4.0"]
    assert runner.call("push origin")[-2:] == ["origin", f"refs/tags/{NEXT_MINOR}"]
    create = runner.call("release create")
    assert create[:4] == ["gh", "release", "create", NEXT_MINOR]
    assert create[4:] == [
        "--title",
        f"{TITLE} 0.4.0",
        "--generate-notes",
        "--verify-tag",
    ]


def test_a_tag_that_already_has_its_release_is_not_recreated() -> None:
    """The release step is create-when-absent: a tag whose GitHub Release exists is
    pushed and reported, and no second release is created."""
    runner = FakeRunner(
        tags=[LATEST],
        subjects=["feat(release): tag from the title"],
        released=[LATEST, NEXT_MINOR],
    )
    message = _publish(runner)

    assert message == f"tagged {NEXT_MINOR}"
    assert "release create" not in runner.verbs(), (
        "an existing release is never created again"
    )


def test_the_release_title_and_tag_message_come_from_the_name_not_the_prefix() -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["fix: a"])
    _publish(runner)
    assert runner.call("tag -a")[-1] == f"{TITLE} 0.3.1"
    assert runner.call("release create")[5] == f"{TITLE} 0.3.1"
    assert PREFIX.removesuffix("--v") not in runner.call("release create")[5]


def test_the_newest_release_is_chosen_by_value_not_by_text() -> None:
    runner = FakeRunner(tags=[f"{PREFIX}0.9.0", f"{PREFIX}0.10.0"], subjects=["fix: a"])
    assert _publish(runner).startswith(f"tagged {PREFIX}0.10.1")
    assert runner.call("log --format=%s")[-1] == f"refs/tags/{PREFIX}0.10.0..HEAD"


def test_tags_of_other_prefixes_and_other_forms_are_not_releases() -> None:
    other_forms = [
        "other--v9.9.9",
        f"{PREFIX}9.9.9-rc1",
        f"{PREFIX}latest",
        "v9.9.9",
        "9.9.9",
    ]
    runner = FakeRunner(tags=[LATEST, *other_forms], subjects=["fix: a"])
    assert _publish(runner).startswith(f"tagged {NEXT_PATCH}")


def test_nothing_merged_since_the_last_release_changes_nothing() -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["wip"])
    assert (
        _publish(runner)
        == f"no approved title merged since {LATEST}; nothing to release"
    )
    assert runner.verbs() == ["tag --list", "release view", "log --format=%s"]


def test_the_first_release_reads_every_commit_and_is_the_initial_version() -> None:
    runner = FakeRunner(tags=[], subjects=["feat: a"])
    assert _publish(runner) == f"tagged {PREFIX}0.1.0, released {PREFIX}0.1.0"
    assert runner.verbs()[:2] == ["tag --list", "log --format=%s"]
    assert runner.call("log --format=%s")[-1] == "HEAD"


def test_no_release_yet_and_nothing_approved_names_the_first_commit() -> None:
    runner = FakeRunner(tags=[], subjects=["Initial commit"])
    assert (
        _publish(runner)
        == "no approved title merged since the first commit; nothing to release"
    )


def test_a_newest_tag_without_its_release_gets_it_before_the_next_release() -> None:
    runner = FakeRunner(tags=[LATEST], released=[], subjects=["fix: a"])
    assert (
        _publish(runner)
        == f"released {LATEST}, tagged {NEXT_PATCH}, released {NEXT_PATCH}"
    )


def test_a_rerun_after_the_tag_was_pushed_only_heals_the_release() -> None:
    runner = FakeRunner(tags=[LATEST], released=[], subjects=[])
    assert _publish(runner) == f"released {LATEST}"
    assert "tag -a" not in runner.verbs()


def test_the_remote_is_the_one_asked_for() -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["fix: a"])
    publish(
        Path("repo"),
        prefix=PREFIX,
        release_name=TITLE,
        remote="upstream",
        runner=runner,
    )
    assert runner.call("push upstream")[-2:] == ["upstream", f"refs/tags/{NEXT_PATCH}"]


def test_the_repository_is_passed_to_gh_when_given() -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["fix: a"])
    _publish(runner, repository="owner/name")
    gh_calls = [call for call in runner.calls if call[0] == "gh"]
    assert gh_calls and all(call[-2:] == ["--repo", "owner/name"] for call in gh_calls)


def test_no_repository_means_gh_decides_from_its_checkout() -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["fix: a"])
    _publish(runner, repository="")
    assert all("--repo" not in call for call in runner.calls if call[0] == "gh")


def test_the_path_filter_narrows_the_history_the_version_is_decided_from() -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["feat: a"])
    path_filter = PathFilter(include=("profiles/demo/",))
    _publish(runner, path_filter=path_filter)
    assert runner.call("log --format=%s")[-3:] == [
        f"refs/tags/{LATEST}..HEAD",
        "--",
        "profiles/demo/",
    ]


def test_without_a_path_filter_the_history_read_is_unfiltered() -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["feat: a"])
    _publish(runner)
    assert "--" not in runner.call("log --format=%s")


# ---------------------------------------------------------------------------
# failures name the command and the cause
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "failing",
    ["tag --list", "log --format=%s", "tag -a", "push origin", "release create"],
)
def test_a_failing_command_is_reported_with_its_stderr(failing: str) -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["fix: a"], fail=failing)
    with pytest.raises(CommandError, match=f"exited 3: {failing} refused"):
        _publish(runner)


def test_a_failed_push_creates_no_release() -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["fix: a"], fail="push origin")
    with pytest.raises(CommandError):
        _publish(runner)
    assert "release create" not in runner.verbs()


@pytest.mark.parametrize("binary", ["git", "gh"])
def test_a_missing_binary_is_named_not_left_as_a_traceback(binary: str) -> None:
    with pytest.raises(CommandError, match=f"{binary} is not installed"):
        _publish(FakeRunner(tags=[LATEST], subjects=["fix: a"], missing=binary))


# ---------------------------------------------------------------------------
# real git against a local remote, with a path filter
# ---------------------------------------------------------------------------


class _RealGitFakeGh:
    """Runs git for real; answers gh from a table, because no release server is
    reachable."""

    def __init__(self) -> None:
        self.releases: list[str] = []

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        if argv[0] == "gh":
            if argv[1:3] == ["release", "view"]:
                return completed(argv, 0 if argv[3] in self.releases else 1)
            self.releases.append(argv[3])
            return completed(argv)
        return subprocess_runner(argv, stdin)


def _git(*args: str) -> str:
    done = subprocess.run(
        [resolve_executable("git"), *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    return done.stdout.strip()


def test_real_git_releases_only_the_commits_the_path_filter_admits(
    tmp_path: Path,
) -> None:
    remote = generated_root(tmp_path)
    _git("init", "--bare", str(remote))
    work = generated_root(tmp_path)
    init_repo(work)
    commit_text(work, "README.md", "readme\n", "Initial commit")
    _git("-C", str(work), "remote", "add", "origin", str(remote))
    runner = _RealGitFakeGh()
    demo = PathFilter(include=("profiles/demo/",))
    rest = PathFilter(include=(".",), exclude=(":(exclude)profiles/",))

    def release(prefix: str, path_filter: PathFilter) -> str:
        return publish(
            work,
            prefix=prefix,
            release_name=prefix.removesuffix("--v"),
            remote="origin",
            runner=runner,
            path_filter=path_filter,
        )

    def remote_tags() -> list[str]:
        return _git("-C", str(remote), "tag", "--list").split()

    first_demo = "demo--v0.1.0"
    commit_text(work, "profiles/demo/a.txt", "a\n", "feat: a demo feature")
    assert release("demo--v", demo) == f"tagged {first_demo}, released {first_demo}"
    assert _git("-C", str(remote), "cat-file", "-t", f"refs/tags/{first_demo}") == "tag"
    assert _git("-C", str(remote), "rev-parse", f"{first_demo}^{{commit}}") == _git(
        "-C", str(work), "rev-parse", "HEAD"
    )

    # A commit outside the demo tree does not release the demo series, and does release
    # the rest.
    commit_text(work, "src/b.txt", "b\n", "fix: a source fix")
    assert release("demo--v", demo) == (
        f"no approved title merged since {first_demo}; nothing to release"
    )
    assert release("core--v", rest).startswith("tagged core--v0.1.0")

    # The demo series follows the commits under its tree alone, whatever else merges.
    commit_text(work, "profiles/demo/c.txt", "c\n", "fix: a demo fix")
    commit_text(work, "src/d.txt", "d\n", "feat!: a source break")
    assert release("demo--v", demo).startswith("tagged demo--v0.1.1")
    assert release("core--v", rest).startswith("tagged core--v1.0.0")

    assert remote_tags() == sorted(
        ["demo--v0.1.0", "demo--v0.1.1", "core--v0.1.0", "core--v1.0.0"]
    )
