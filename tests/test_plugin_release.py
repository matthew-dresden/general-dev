"""`devcontainer_config.plugin_release`: tag and release the plugin when its version is new.

The decisions are driven with a fake runner that answers each git and gh command from a table, so
every branch (a new version, a version already released, a tag with no release, a version that is
not above the released ones, each command failing, a binary missing) is one short case. One case
runs real git against a local bare remote, to show that the tag it creates is annotated, lands on
the remote, sits on the commit being built, and is left alone by a second run.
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
from devcontainer_config.plugin_release import (
    MANIFEST_RELATIVE,
    PluginRelease,
    ReleaseError,
    publish,
    read_release,
)
from gitfixtures import commit_text, generated_root, init_repo

NAME = "sample"


def _manifest(root: Path, **fields: object) -> Path:
    """Write the root manifest with a name and version, overridden or extended by `fields`."""
    path = root / MANIFEST_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"name": NAME, "version": "0.2.0", **fields}), encoding="utf-8")
    return path


def _done(argv: Sequence[str], code: int = 0, out: str = "", err: str = "") -> object:
    return subprocess.CompletedProcess(list(argv), code, stdout=out, stderr=err)


class FakeRunner:
    """Answers each command from a table, and records every command it was asked to run."""

    def __init__(
        self,
        *,
        tags: Sequence[str] = (),
        has_release: bool = False,
        fail: str | None = None,
        missing: str | None = None,
    ) -> None:
        self.tags = list(tags)
        self.has_release = has_release
        self.fail = fail
        self.missing = missing
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str], stdin: str | None = None, **_: object) -> object:
        command = list(argv)
        self.calls.append(command)
        if command[0] == self.missing:
            raise FileNotFoundError(command[0])
        verb = " ".join(command[3:5] if command[0] == "git" else command[1:3])
        if verb == self.fail:
            return _done(command, 3, err=f"{verb} refused")
        if verb == "tag --list":
            return _done(command, out="\n".join(self.tags))
        if verb == "release view":
            return _done(command, 0 if self.has_release else 1)
        return _done(command)

    def verbs(self) -> list[str]:
        return [" ".join(c[3:5] if c[0] == "git" else c[1:3]) for c in self.calls]


def _publish(tmp_path: Path, runner: FakeRunner, **kwargs: object) -> str:
    root = generated_root(tmp_path)
    _manifest(root)
    return publish(root, remote="origin", runner=runner, **kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# read_release
# ---------------------------------------------------------------------------


def test_read_release_names_the_tag_claude_code_resolves(tmp_path: Path) -> None:
    release = read_release(_manifest(generated_root(tmp_path), version="1.12.3"))
    assert release == PluginRelease(name=NAME, version="1.12.3", numbers=(1, 12, 3))
    assert release.tag == f"{NAME}--v1.12.3"


def test_read_release_of_a_missing_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ReleaseError, match="cannot read"):
        read_release(generated_root(tmp_path) / MANIFEST_RELATIVE)


def test_read_release_of_text_that_is_not_json_is_an_error(tmp_path: Path) -> None:
    path = _manifest(generated_root(tmp_path))
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(ReleaseError, match="not valid JSON"):
        read_release(path)


def test_read_release_of_a_json_array_is_an_error(tmp_path: Path) -> None:
    path = _manifest(generated_root(tmp_path))
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ReleaseError, match="must hold a JSON object"):
        read_release(path)


@pytest.mark.parametrize("name", [None, "", "Upper", "snake_case", "-lead", 7])
def test_read_release_rejects_a_name_that_is_not_a_hyphenated_lowercase_name(
    tmp_path: Path, name: object
) -> None:
    with pytest.raises(ReleaseError, match="'name'"):
        read_release(_manifest(generated_root(tmp_path), name=name))


@pytest.mark.parametrize(
    "version", [None, "", "1.0", "v1.0.0", "1.0.0-rc1", "01.0.0", "1.0.0.0", 3]
)
def test_read_release_rejects_a_version_that_is_not_plain_semver(
    tmp_path: Path, version: object
) -> None:
    with pytest.raises(ReleaseError, match="'version'"):
        read_release(_manifest(generated_root(tmp_path), version=version))


# ---------------------------------------------------------------------------
# publish: the decisions
# ---------------------------------------------------------------------------


def test_a_new_version_is_tagged_pushed_and_released(tmp_path: Path) -> None:
    runner = FakeRunner(tags=[f"{NAME}--v0.1.0"])
    message = _publish(tmp_path, runner)

    assert message == f"tagged {NAME}--v0.2.0, released {NAME}--v0.2.0"
    assert runner.verbs() == [
        "tag --list",
        "tag -a",
        "push origin",
        "release view",
        "release create",
    ]
    tag_command = runner.calls[1]
    assert tag_command[-4:] == ["-a", f"{NAME}--v0.2.0", "-m", f"{NAME} 0.2.0"]
    assert runner.calls[2][-2:] == ["origin", f"refs/tags/{NAME}--v0.2.0"]
    create = runner.calls[4]
    assert create[:4] == ["gh", "release", "create", f"{NAME}--v0.2.0"]
    assert create[4:] == ["--title", f"{NAME} 0.2.0", "--generate-notes", "--verify-tag"]


def test_the_remote_is_the_one_asked_for(tmp_path: Path) -> None:
    root = generated_root(tmp_path)
    _manifest(root)
    runner = FakeRunner()
    publish(root, remote="upstream", runner=runner)
    assert runner.calls[2][-2:] == ["upstream", f"refs/tags/{NAME}--v0.2.0"]


def test_a_version_already_tagged_and_released_changes_nothing(tmp_path: Path) -> None:
    runner = FakeRunner(tags=[f"{NAME}--v0.2.0"], has_release=True)
    assert _publish(tmp_path, runner) == f"{NAME}--v0.2.0 is already released; nothing to do"
    assert runner.verbs() == ["tag --list", "release view"]


def test_a_tag_with_no_release_gets_its_release_and_no_second_tag(tmp_path: Path) -> None:
    runner = FakeRunner(tags=[f"{NAME}--v0.2.0"], has_release=False)
    assert _publish(tmp_path, runner) == f"released {NAME}--v0.2.0"
    assert runner.verbs() == ["tag --list", "release view", "release create"]


@pytest.mark.parametrize(
    ("tags", "above"),
    [
        pytest.param([f"{NAME}--v0.2.1"], f"{NAME}--v0.2.1", id="a-higher-patch"),
        pytest.param(
            [f"{NAME}--v1.0.0", f"{NAME}--v0.1.0"], f"{NAME}--v1.0.0", id="a-higher-major"
        ),
    ],
)
def test_a_version_not_above_every_release_is_refused_before_anything_is_tagged(
    tmp_path: Path, tags: list[str], above: str
) -> None:
    runner = FakeRunner(tags=tags)
    with pytest.raises(ReleaseError, match="not a new highest release") as raised:
        _publish(tmp_path, runner)
    assert above in str(raised.value)
    assert not any(verb in {"tag -a", "push origin", "release create"} for verb in runner.verbs())


def test_tags_of_other_plugins_and_other_forms_are_not_releases(tmp_path: Path) -> None:
    runner = FakeRunner(
        tags=["other--v9.9.9", f"{NAME}--v9.9.9-rc1", f"{NAME}--vlatest", "v9.9.9", "9.9.9"]
    )
    assert _publish(tmp_path, runner) == f"tagged {NAME}--v0.2.0, released {NAME}--v0.2.0"


def test_the_repository_is_passed_to_gh_when_given(tmp_path: Path) -> None:
    runner = FakeRunner()
    _publish(tmp_path, runner, repository="owner/name")
    gh_calls = [call for call in runner.calls if call[0] == "gh"]
    assert gh_calls and all(call[-2:] == ["--repo", "owner/name"] for call in gh_calls)


def test_no_repository_means_gh_decides_from_its_checkout(tmp_path: Path) -> None:
    runner = FakeRunner()
    _publish(tmp_path, runner, repository="")
    assert all("--repo" not in call for call in runner.calls if call[0] == "gh")


# ---------------------------------------------------------------------------
# publish: failures name the command and the cause
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("failing", ["tag --list", "tag -a", "push origin", "release create"])
def test_a_failing_command_is_reported_with_its_stderr(tmp_path: Path, failing: str) -> None:
    runner = FakeRunner(fail=failing)
    with pytest.raises(ReleaseError, match=f"exited 3: {failing} refused"):
        _publish(tmp_path, runner)


@pytest.mark.parametrize("binary", ["git", "gh"])
def test_a_missing_binary_is_named_not_left_as_a_traceback(tmp_path: Path, binary: str) -> None:
    with pytest.raises(ReleaseError, match=f"{binary} is not installed"):
        _publish(tmp_path, FakeRunner(missing=binary))


def test_an_unusable_manifest_stops_the_release_before_any_command_runs(tmp_path: Path) -> None:
    root = generated_root(tmp_path)
    _manifest(root, version="not-a-version")
    runner = FakeRunner()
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
    runner = FakeRunner()
    code = plugin_release.main(
        ["--root", str(root), "--remote", "upstream"],
        env={plugin_release.REPOSITORY_ENV_VAR: "owner/name"},
        runner=runner,
    )
    assert code == 0
    assert capsys.readouterr().out.strip() == f"tagged {NAME}--v0.2.0, released {NAME}--v0.2.0"
    assert runner.calls[2][-2:] == ["upstream", f"refs/tags/{NAME}--v0.2.0"]
    assert runner.calls[-1][-2:] == ["--repo", "owner/name"]


def test_main_reports_an_error_on_stderr_and_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = generated_root(tmp_path)
    _manifest(root, version="nope")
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


def test_real_git_creates_an_annotated_tag_on_head_and_pushes_it_once(tmp_path: Path) -> None:
    remote = generated_root(tmp_path)
    _git("init", "--bare", str(remote))
    work = generated_root(tmp_path)
    init_repo(work)
    _manifest(work)
    commit_text(work, "README.md", "seed\n", "seed")
    _git("-C", str(work), "add", MANIFEST_RELATIVE)
    _git("-C", str(work), "commit", "-m", "manifest")
    _git("-C", str(work), "remote", "add", "origin", str(remote))
    runner = _RealGitFakeGh()
    tag = f"{NAME}--v0.2.0"

    first = publish(work, remote="origin", runner=runner)

    assert first == f"tagged {tag}, released {tag}"
    assert _git("-C", str(remote), "tag", "--list") == tag
    assert _git("-C", str(remote), "cat-file", "-t", f"refs/tags/{tag}") == "tag"
    assert _git("-C", str(remote), "rev-parse", f"{tag}^{{commit}}") == _git(
        "-C", str(work), "rev-parse", "HEAD"
    )
    assert runner.releases == [tag]

    second = publish(work, remote="origin", runner=runner)
    assert second == f"{tag} is already released; nothing to do"
    assert _git("-C", str(remote), "tag", "--list") == tag

    _manifest(work, version="0.1.9")
    with pytest.raises(ReleaseError, match="not a new highest release"):
        publish(work, remote="origin", runner=runner)
