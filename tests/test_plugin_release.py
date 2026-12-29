"""`devcontainer_config.plugin_release`: release the plugin at the version its titles
call for.

The tag, push and GitHub Release logic is `gd_kit.release`, tested in
`tests/test_release.py`. What this module owns is the plugin-specific part: the release
name and tag prefix come from the root manifest, a manifest that carries a `version` is
refused, and the command line reads the repository from the environment. The cases drive
it with the shared fake runner, and one case runs real git against a local bare remote,
to show that the tags it creates are annotated, land on the remote, sit on the commit
being built, follow the titles merged since the last tag, and are left alone by a run
with nothing new.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path

import gd_kit
import pytest
from deep_json import (
    READER_DEPTHS,
    deep_text,
    names_the_file_and_nothing_in_it,
    over_deep_documents,
    refusal,
    result_of,
)
from devcontainer_config import plugin_release
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.plugin_release import (
    MANIFEST_RELATIVE,
    ReleaseError,
    publish,
    read_name,
)
from gd_kit.executables import resolve_executable
from gd_kit.runner import REPOSITORY_ENV_VAR, CommandError, subprocess_runner
from gitfixtures import commit_text, generated_root, init_repo
from release_fakes import FakeRunner, completed

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "PLUGIN_RELEASE_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

NAME = "sample"
PREFIX = f"{NAME}--v"
LATEST = f"{PREFIX}0.3.0"


def _manifest(root: Path, **fields: object) -> Path:
    """Write the root manifest with a name, overridden or extended by `fields`."""
    path = root / MANIFEST_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"name": NAME, **fields}), encoding="utf-8")
    return path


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


@over_deep_documents
def test_read_name_of_a_manifest_nested_too_deeply_is_an_error_naming_it(
    tmp_path: Path, shape: str, depth: int
) -> None:
    marker = uuid.uuid4().hex
    path = _manifest(generated_root(tmp_path))
    path.write_text(deep_text(shape, depth, json.dumps(marker)), encoding="utf-8")

    message = refusal(lambda: read_name(path), ReleaseError)

    names_the_file_and_nothing_in_it(message, path, marker)


@pytest.mark.parametrize(
    "name", [None, "", "Upper", "snake_case", "-lead", "trail-", "double--hyphen", 7]
)
def test_read_name_rejects_a_name_that_is_not_a_hyphenated_lowercase_name(
    tmp_path: Path, name: object
) -> None:
    with pytest.raises(ReleaseError, match="'name'"):
        read_name(_manifest(generated_root(tmp_path), name=name))


@pytest.mark.parametrize("version", ["0.3.0", "", None])
def test_read_name_refuses_a_manifest_that_carries_a_version(
    tmp_path: Path, version: object
) -> None:
    """The tag is the version; a `version` field would only label releases with a stale
    number."""
    with pytest.raises(ReleaseError, match="carries 'version'; remove it"):
        read_name(_manifest(generated_root(tmp_path), version=version))


# ---------------------------------------------------------------------------
# publish: the manifest decides the series
# ---------------------------------------------------------------------------


def _publish(tmp_path: Path, runner: FakeRunner, **kwargs: str) -> str:
    root = generated_root(tmp_path)
    _manifest(root)
    return publish(root, remote="origin", runner=runner, **kwargs)


def test_the_manifest_name_is_the_tag_prefix_and_the_release_name(
    tmp_path: Path,
) -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["feat(release): tag from the title"])
    message = _publish(tmp_path, runner)

    assert message == f"tagged {PREFIX}0.4.0, released {PREFIX}0.4.0"
    assert runner.call("tag --list")[-1] == f"{PREFIX}*"
    assert runner.call("tag -a")[-4:] == ["-a", f"{PREFIX}0.4.0", "-m", f"{NAME} 0.4.0"]
    create = runner.call("release create")
    assert create[:4] == ["gh", "release", "create", f"{PREFIX}0.4.0"]
    assert create[4:] == [
        "--title",
        f"{NAME} 0.4.0",
        "--generate-notes",
        "--verify-tag",
    ]


def test_the_history_is_read_unfiltered(tmp_path: Path) -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["fix: a"])
    _publish(tmp_path, runner)
    assert runner.call("log --format=%s")[-1] == f"refs/tags/{LATEST}..HEAD"


def test_the_remote_is_the_one_asked_for(tmp_path: Path) -> None:
    root = generated_root(tmp_path)
    _manifest(root)
    runner = FakeRunner(tags=[LATEST], subjects=["fix: a"])
    publish(root, remote="upstream", runner=runner)
    assert runner.call("push upstream")[-2:] == ["upstream", f"refs/tags/{PREFIX}0.3.1"]


def test_the_repository_is_passed_to_gh_when_given(tmp_path: Path) -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["fix: a"])
    _publish(tmp_path, runner, repository="owner/name")
    gh_calls = [call for call in runner.calls if call[0] == "gh"]
    assert gh_calls and all(call[-2:] == ["--repo", "owner/name"] for call in gh_calls)


def test_an_unusable_manifest_stops_the_release_before_any_command_runs(
    tmp_path: Path,
) -> None:
    root = generated_root(tmp_path)
    _manifest(root, version="0.3.0")
    runner = FakeRunner(tags=[LATEST], subjects=["fix: a"])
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
    runner = FakeRunner(tags=[LATEST], subjects=["feat: a"])
    code = plugin_release.main(
        ["--root", str(root), "--remote", "upstream"],
        env={REPOSITORY_ENV_VAR: "owner/name"},
        runner=runner,
    )
    assert code == 0
    assert (
        capsys.readouterr().out.strip()
        == f"tagged {PREFIX}0.4.0, released {PREFIX}0.4.0"
    )
    assert runner.call("push upstream")[-2:] == ["upstream", f"refs/tags/{PREFIX}0.4.0"]
    assert runner.calls[-1][-2:] == ["--repo", "owner/name"]


def test_main_reports_a_manifest_error_on_stderr_and_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = generated_root(tmp_path)
    _manifest(root, version="0.3.0")
    code = plugin_release.main(
        ["--root", str(root)], env={}, runner=FakeRunner(tags=[LATEST])
    )
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "'version'" in captured.err


def test_main_reports_a_manifest_nested_too_deeply_on_stderr_and_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = generated_root(tmp_path)
    marker = uuid.uuid4().hex
    path = _manifest(root)
    levels = READER_DEPTHS["a million levels"]
    path.write_text(deep_text("objects", levels, json.dumps(marker)), encoding="utf-8")
    runner = FakeRunner(tags=[LATEST])

    code = result_of(
        lambda: plugin_release.main(["--root", str(root)], env={}, runner=runner)
    )

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    names_the_file_and_nothing_in_it(captured.err, path, marker)
    assert runner.calls == []


def test_main_reports_a_failing_command_on_stderr_and_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = generated_root(tmp_path)
    _manifest(root)
    runner = FakeRunner(tags=[LATEST], subjects=["fix: a"], fail="push origin")
    assert plugin_release.main(["--root", str(root)], env={}, runner=runner) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "exited 3: push origin refused" in captured.err


def test_a_failing_command_is_a_command_error_the_main_reports(tmp_path: Path) -> None:
    runner = FakeRunner(tags=[LATEST], subjects=["fix: a"], fail="tag -a")
    with pytest.raises(CommandError, match="exited 3: tag -a refused"):
        _publish(tmp_path, runner)


def test_the_module_runs_as_a_command() -> None:
    """`python -m devcontainer_config.plugin_release` is what `make release` runs."""
    scripts = Path(plugin_release.__file__).resolve().parent.parent
    source = Path(gd_kit.__file__).resolve().parent.parent
    done = subprocess.run(
        [sys.executable, "-m", "devcontainer_config.plugin_release", "--help"],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(scripts), str(source)])},
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert done.returncode == 0, done.stderr
    assert "--root" in done.stdout and "--remote" in done.stdout


# ---------------------------------------------------------------------------
# Real git against a local remote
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


def test_real_git_releases_each_merge_at_the_level_its_title_calls_for(
    tmp_path: Path,
) -> None:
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

    assert (
        release_once()
        == "no approved title merged since the first commit; nothing to release"
    )
    assert remote_tags() == []

    commit_text(work, "a.txt", "a\n", "feat: first feature")
    first = f"{PREFIX}0.1.0"
    assert release_once() == f"tagged {first}, released {first}"
    assert _git("-C", str(remote), "cat-file", "-t", f"refs/tags/{first}") == "tag"
    assert _git("-C", str(remote), "rev-parse", f"{first}^{{commit}}") == _git(
        "-C", str(work), "rev-parse", "HEAD"
    )

    assert (
        release_once() == f"no approved title merged since {first}; nothing to release"
    )

    commit_text(work, "b.txt", "b\n", "docs: a note")
    commit_text(work, "c.txt", "c\n", "feat(x): second feature")
    assert release_once().startswith(f"tagged {PREFIX}0.2.0")

    commit_text(work, "d.txt", "d\n", "fix: a fix")
    assert release_once().startswith(f"tagged {PREFIX}0.2.1")

    commit_text(work, "e.txt", "e\n", "refactor!: a break")
    assert release_once().startswith(f"tagged {PREFIX}1.0.0")

    tags = [first, f"{PREFIX}0.2.0", f"{PREFIX}0.2.1", f"{PREFIX}1.0.0"]
    assert remote_tags() == sorted(tags)
    assert runner.releases == tags
