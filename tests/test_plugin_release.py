"""`devcontainer_config.plugin_release`: release at the version the merged titles call for.

The decisions are driven with a fake runner that answers each git and gh command from a table, so
every branch (a feature, a fix, a breaking change, nothing to release, the first release, a tag
whose GitHub Release is missing, each command failing, a binary missing) is one short case. One case
runs real git against a local bare remote, to show that the tags it creates are annotated, land on
the remote, sit on the commit being built, follow the titles merged since the last tag, and are left
alone by a run with nothing new.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest
from devcontainer_config import plugin_release
from devcontainer_config.conventional import Level
from devcontainer_config.plugin_release import (
    INITIAL_VERSION,
    MANIFEST_RELATIVE,
    PluginRelease,
    ReleaseError,
    bump,
    next_release,
    publish,
    read_name,
)
from gitfixtures import commit_text, generated_root, init_repo

NAME = "sample"
LATEST = f"{NAME}--v0.3.0"


def _manifest(root: Path, **fields: object) -> Path:
    """Write the root manifest with a name, overridden or extended by `fields`."""
    path = root / MANIFEST_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"name": NAME, **fields}), encoding="utf-8")
    return path


def _done(argv: Sequence[str], code: int = 0, out: str = "", err: str = "") -> object:
    return subprocess.CompletedProcess(list(argv), code, stdout=out, stderr=err)


def _verb(command: Sequence[str]) -> str:
    return " ".join(command[3:5] if command[0] == "git" else command[1:3])


class FakeRunner:
    """Answers each command from a table, and records every command it was asked to run."""

    def __init__(
        self,
        *,
        tags: Sequence[str] = (LATEST,),
        subjects: Sequence[str] = (),
        released: Sequence[str] | None = None,
        fail: str | None = None,
        missing: str | None = None,
    ) -> None:
        self.tags = list(tags)
        self.subjects = list(subjects)
        # Every tag has its GitHub Release unless the case says otherwise.
        self.released = set(self.tags if released is None else released)
        self.fail = fail
        self.missing = missing
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str], stdin: str | None = None, **_: object) -> object:
        command = list(argv)
        self.calls.append(command)
        if command[0] == self.missing:
            raise FileNotFoundError(command[0])
        verb = _verb(command)
        if verb == self.fail:
            return _done(command, 3, err=f"{verb} refused")
        if verb == "tag --list":
            return _done(command, out="\n".join(self.tags))
        if verb == "log --format=%s":
            return _done(command, out="".join(f"{subject}\n" for subject in self.subjects))
        if verb == "release view":
            return _done(command, 0 if command[3] in self.released else 1)
        return _done(command)

    def verbs(self) -> list[str]:
        return [_verb(call) for call in self.calls]

    def call(self, verb: str) -> list[str]:
        (found,) = [call for call in self.calls if _verb(call) == verb]
        return found


def _publish(tmp_path: Path, runner: FakeRunner, **kwargs: str) -> str:
    root = generated_root(tmp_path)
    _manifest(root)
    return publish(root, remote="origin", runner=runner, **kwargs)


# ---------------------------------------------------------------------------
# read_name
# ---------------------------------------------------------------------------


def test_read_name_returns_the_declared_name(tmp_path: Path) -> None:
    assert read_name(_manifest(generated_root(tmp_path))) == NAME


def test_read_name_of_a_missing_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ReleaseError, match="cannot read"):
        read_name(generated_root(tmp_path) / MANIFEST_RELATIVE)


def test_read_name_of_text_that_is_not_json_is_an_error(tmp_path: Path) -> None:
    path = _manifest(generated_root(tmp_path))
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(ReleaseError, match="not valid JSON"):
        read_name(path)


def test_read_name_of_a_json_array_is_an_error(tmp_path: Path) -> None:
    path = _manifest(generated_root(tmp_path))
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ReleaseError, match="must hold a JSON object"):
        read_name(path)


@pytest.mark.parametrize("name", [None, "", "Upper", "snake_case", "-lead", 7])
def test_read_name_rejects_a_name_that_is_not_a_hyphenated_lowercase_name(
    tmp_path: Path, name: object
) -> None:
    with pytest.raises(ReleaseError, match="'name'"):
        read_name(_manifest(generated_root(tmp_path), name=name))


@pytest.mark.parametrize("version", ["0.3.0", "", None])
def test_read_name_refuses_a_manifest_that_carries_a_version(
    tmp_path: Path, version: object
) -> None:
    """The tag is the version; a `version` field would only label releases with a stale number."""
    with pytest.raises(ReleaseError, match="carries 'version'; remove it"):
        read_name(_manifest(generated_root(tmp_path), version=version))


# ---------------------------------------------------------------------------
# bump and next_release
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("level", "after"),
    [(Level.PATCH, (1, 4, 8)), (Level.MINOR, (1, 5, 0)), (Level.MAJOR, (2, 0, 0))],
)
def test_bump_moves_one_part_and_resets_the_parts_below_it(
    level: Level, after: tuple[int, int, int]
) -> None:
    assert bump((1, 4, 7), level) == after


def test_the_release_tag_and_version_are_spelled_from_the_numbers() -> None:
    release = PluginRelease(NAME, (0, 12, 3))
    assert release.version == "0.12.3"
    assert release.tag == f"{NAME}--v0.12.3"


@pytest.mark.parametrize(
    ("subjects", "after"),
    [
        pytest.param(["fix: a", "docs: b"], (0, 3, 1), id="patch"),
        pytest.param(["fix: a", "feat: b"], (0, 4, 0), id="minor"),
        pytest.param(["feat: a", "refactor!: b"], (1, 0, 0), id="major"),
    ],
)
def test_next_release_follows_the_highest_title_since_the_last(
    subjects: list[str], after: tuple[int, int, int]
) -> None:
    assert next_release(NAME, PluginRelease(NAME, (0, 3, 0)), subjects) == PluginRelease(
        NAME, after
    )


def test_the_first_release_is_the_initial_version_whatever_the_level() -> None:
    assert next_release(NAME, None, ["feat!: a"]) == PluginRelease(NAME, INITIAL_VERSION)


@pytest.mark.parametrize("subjects", [[], ["wip", "Update README.md"]])
def test_no_approved_title_is_no_release(subjects: list[str]) -> None:
    assert next_release(NAME, PluginRelease(NAME, (0, 3, 0)), subjects) is None
    assert next_release(NAME, None, subjects) is None


# ---------------------------------------------------------------------------
# publish: the decisions
# ---------------------------------------------------------------------------


def test_a_merged_feature_is_tagged_pushed_and_released_as_the_next_minor(tmp_path: Path) -> None:
    runner = FakeRunner(subjects=["feat(release): tag from the title"])
    message = _publish(tmp_path, runner)

    assert message == f"tagged {NAME}--v0.4.0, released {NAME}--v0.4.0"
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
    assert runner.call("tag -a")[-4:] == ["-a", f"{NAME}--v0.4.0", "-m", f"{NAME} 0.4.0"]
    assert runner.call("push origin")[-2:] == ["origin", f"refs/tags/{NAME}--v0.4.0"]
    create = runner.call("release create")
    assert create[:4] == ["gh", "release", "create", f"{NAME}--v0.4.0"]
    assert create[4:] == ["--title", f"{NAME} 0.4.0", "--generate-notes", "--verify-tag"]


def test_the_newest_release_is_chosen_by_value_not_by_text(tmp_path: Path) -> None:
    runner = FakeRunner(tags=[f"{NAME}--v0.9.0", f"{NAME}--v0.10.0"], subjects=["fix: a"])
    assert _publish(tmp_path, runner).startswith(f"tagged {NAME}--v0.10.1")
    assert runner.call("log --format=%s")[-1] == f"refs/tags/{NAME}--v0.10.0..HEAD"


def test_tags_of_other_plugins_and_other_forms_are_not_releases(tmp_path: Path) -> None:
    runner = FakeRunner(
        tags=[LATEST, "other--v9.9.9", f"{NAME}--v9.9.9-rc1", f"{NAME}--vlatest"]
        + ["v9.9.9", "9.9.9"],
        subjects=["fix: a"],
    )
    assert _publish(tmp_path, runner).startswith(f"tagged {NAME}--v0.3.1")


def test_nothing_merged_since_the_last_release_changes_nothing(tmp_path: Path) -> None:
    runner = FakeRunner(subjects=["wip"])
    expected = f"no approved title merged since {LATEST}; nothing to release"
    assert _publish(tmp_path, runner) == expected
    assert runner.verbs() == ["tag --list", "release view", "log --format=%s"]


def test_the_first_release_reads_every_commit_and_is_the_initial_version(tmp_path: Path) -> None:
    runner = FakeRunner(tags=[], subjects=["feat: a"])
    assert _publish(tmp_path, runner) == f"tagged {NAME}--v0.1.0, released {NAME}--v0.1.0"
    assert runner.verbs()[:2] == ["tag --list", "log --format=%s"]
    assert runner.call("log --format=%s")[-1] == "HEAD"


def test_no_release_yet_and_nothing_approved_names_the_first_commit(tmp_path: Path) -> None:
    runner = FakeRunner(tags=[], subjects=["Initial commit"])
    assert _publish(tmp_path, runner) == (
        "no approved title merged since the first commit; nothing to release"
    )


def test_a_newest_tag_without_its_release_gets_it_before_the_next_release(tmp_path: Path) -> None:
    runner = FakeRunner(released=[], subjects=["fix: a"])
    assert _publish(tmp_path, runner) == (
        f"released {LATEST}, tagged {NAME}--v0.3.1, released {NAME}--v0.3.1"
    )


def test_a_rerun_after_the_tag_was_pushed_only_heals_the_release(tmp_path: Path) -> None:
    runner = FakeRunner(released=[], subjects=[])
    assert _publish(tmp_path, runner) == f"released {LATEST}"
    assert "tag -a" not in runner.verbs()


def test_the_remote_is_the_one_asked_for(tmp_path: Path) -> None:
    root = generated_root(tmp_path)
    _manifest(root)
    runner = FakeRunner(subjects=["fix: a"])
    publish(root, remote="upstream", runner=runner)
    assert runner.call("push upstream")[-2:] == ["upstream", f"refs/tags/{NAME}--v0.3.1"]


def test_the_repository_is_passed_to_gh_when_given(tmp_path: Path) -> None:
    runner = FakeRunner(subjects=["fix: a"])
    _publish(tmp_path, runner, repository="owner/name")
    gh_calls = [call for call in runner.calls if call[0] == "gh"]
    assert gh_calls and all(call[-2:] == ["--repo", "owner/name"] for call in gh_calls)


def test_no_repository_means_gh_decides_from_its_checkout(tmp_path: Path) -> None:
    runner = FakeRunner(subjects=["fix: a"])
    _publish(tmp_path, runner, repository="")
    assert all("--repo" not in call for call in runner.calls if call[0] == "gh")


# ---------------------------------------------------------------------------
# publish: failures name the command and the cause
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "failing", ["tag --list", "log --format=%s", "tag -a", "push origin", "release create"]
)
def test_a_failing_command_is_reported_with_its_stderr(tmp_path: Path, failing: str) -> None:
    runner = FakeRunner(subjects=["fix: a"], fail=failing)
    with pytest.raises(ReleaseError, match=f"exited 3: {failing} refused"):
        _publish(tmp_path, runner)


def test_a_failed_push_creates_no_release(tmp_path: Path) -> None:
    runner = FakeRunner(subjects=["fix: a"], fail="push origin")
    with pytest.raises(ReleaseError):
        _publish(tmp_path, runner)
    assert "release create" not in runner.verbs()


@pytest.mark.parametrize("binary", ["git", "gh"])
def test_a_missing_binary_is_named_not_left_as_a_traceback(tmp_path: Path, binary: str) -> None:
    with pytest.raises(ReleaseError, match=f"{binary} is not installed"):
        _publish(tmp_path, FakeRunner(subjects=["fix: a"], missing=binary))


def test_an_unusable_manifest_stops_the_release_before_any_command_runs(tmp_path: Path) -> None:
    root = generated_root(tmp_path)
    _manifest(root, version="0.3.0")
    runner = FakeRunner(subjects=["fix: a"])
    with pytest.raises(ReleaseError, match="'version'"):
        publish(root, remote="origin", runner=runner)
    assert runner.calls == []


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def test_main_reports_what_was_done_and_exits_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = generated_root(tmp_path)
    _manifest(root)
    runner = FakeRunner(subjects=["feat: a"])
    code = plugin_release.main(
        ["--root", str(root), "--remote", "upstream"],
        env={plugin_release.REPOSITORY_ENV_VAR: "owner/name"},
        runner=runner,
    )
    assert code == 0
    assert capsys.readouterr().out.strip() == f"tagged {NAME}--v0.4.0, released {NAME}--v0.4.0"
    assert runner.call("push upstream")[-2:] == ["upstream", f"refs/tags/{NAME}--v0.4.0"]
    assert runner.calls[-1][-2:] == ["--repo", "owner/name"]


def test_main_reports_an_error_on_stderr_and_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = generated_root(tmp_path)
    _manifest(root, version="0.3.0")
    code = plugin_release.main(["--root", str(root)], env={}, runner=FakeRunner())
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "'version'" in captured.err


def test_the_module_runs_as_a_command() -> None:
    """`python -m devcontainer_config.plugin_release` is the workflow's one call."""
    scripts = Path(plugin_release.__file__).resolve().parent.parent
    done = subprocess.run(
        [sys.executable, "-m", "devcontainer_config.plugin_release", "--help"],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(scripts)},
    )
    assert done.returncode == 0
    assert "--root" in done.stdout and "--remote" in done.stdout


# ---------------------------------------------------------------------------
# Real git against a local remote
# ---------------------------------------------------------------------------


class _RealGitFakeGh:
    """Runs git for real; answers gh from a table, because no release server is reachable."""

    def __init__(self) -> None:
        self.releases: list[str] = []

    def __call__(self, argv: Sequence[str], stdin: str | None = None, **_: object) -> object:
        if argv[0] == "gh":
            if argv[1:3] == ["release", "view"]:
                return _done(argv, 0 if argv[3] in self.releases else 1)
            self.releases.append(argv[3])
            return _done(argv)
        return plugin_release.subprocess_runner(argv, stdin)


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def test_real_git_releases_each_merge_at_the_level_its_title_calls_for(tmp_path: Path) -> None:
    remote = generated_root(tmp_path)
    _git("init", "--bare", str(remote))
    work = generated_root(tmp_path)
    init_repo(work)
    _manifest(work)
    _git("-C", str(work), "add", MANIFEST_RELATIVE)
    _git("-C", str(work), "commit", "-m", "Initial commit")
    _git("-C", str(work), "remote", "add", "origin", str(remote))
    runner = _RealGitFakeGh()

    def remote_tags() -> list[str]:
        return _git("-C", str(remote), "tag", "--list").split()

    def release_once() -> str:
        return publish(work, remote="origin", runner=runner)

    assert release_once() == "no approved title merged since the first commit; nothing to release"
    assert remote_tags() == []

    commit_text(work, "a.txt", "a\n", "feat: first feature")
    first = f"{NAME}--v0.1.0"
    assert release_once() == f"tagged {first}, released {first}"
    assert _git("-C", str(remote), "cat-file", "-t", f"refs/tags/{first}") == "tag"
    assert _git("-C", str(remote), "rev-parse", f"{first}^{{commit}}") == _git(
        "-C", str(work), "rev-parse", "HEAD"
    )

    assert release_once() == f"no approved title merged since {first}; nothing to release"

    commit_text(work, "b.txt", "b\n", "docs: a note")
    commit_text(work, "c.txt", "c\n", "feat(x): second feature")
    assert release_once().startswith(f"tagged {NAME}--v0.2.0")

    commit_text(work, "d.txt", "d\n", "fix: a fix")
    assert release_once().startswith(f"tagged {NAME}--v0.2.1")

    commit_text(work, "e.txt", "e\n", "refactor!: a break")
    assert release_once().startswith(f"tagged {NAME}--v1.0.0")

    assert remote_tags() == sorted([first, f"{NAME}--v0.2.0", f"{NAME}--v0.2.1", f"{NAME}--v1.0.0"])
    assert runner.releases == [first, f"{NAME}--v0.2.0", f"{NAME}--v0.2.1", f"{NAME}--v1.0.0"]
