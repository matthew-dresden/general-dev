"""Tests for `tests/repo_origin_support.py`: the repository with a known origin that
every test needing a docker context name takes its root from."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import pytest
from conftest import _repo_root
from devcontainer_config import instances, repo
from devcontainer_config.hostprobe import HostProbeError
from repo_origin_support import (
    CONTEXT_PREFIX,
    ORIGIN_SLUG,
    ORIGIN_URL,
    _git,
    context_name,
    enter_origin_repo,
    origin_repo,
)


def test_origin_repo_has_the_origin_the_constant_names(tmp_path: Path) -> None:
    root = origin_repo(tmp_path)

    assert repo.repo_slug(root) == ORIGIN_SLUG


def test_the_origin_url_names_an_address_no_network_serves() -> None:
    host = urlsplit(ORIGIN_URL).hostname

    assert host is not None
    assert host.endswith(".invalid")


def test_origin_repo_is_a_repository_of_its_own_under_the_parent(
    tmp_path: Path,
) -> None:
    root = origin_repo(tmp_path)

    assert repo.find_root(root) == root.resolve()
    assert root.parent == tmp_path
    assert not root.resolve().is_relative_to(_repo_root().resolve())


def test_two_origin_repos_are_two_repositories(tmp_path: Path) -> None:
    assert origin_repo(tmp_path) != origin_repo(tmp_path)


def test_the_folder_of_an_origin_repo_does_not_name_the_slug(tmp_path: Path) -> None:
    """A slug read from the folder name instead of the origin would differ from
    `ORIGIN_SLUG`."""
    root = origin_repo(tmp_path)

    assert root.name != ORIGIN_SLUG
    assert repo.repo_slug(root) == ORIGIN_SLUG


def test_context_name_is_what_the_code_derives_for_such_a_root(
    tmp_path: Path,
) -> None:
    root = origin_repo(tmp_path)

    assert context_name("sandbox") == instances.docker_context(root, "sandbox")
    assert CONTEXT_PREFIX == instances.docker_context_prefix(root)
    assert context_name("sandbox") == f"{CONTEXT_PREFIX}sandbox"


def test_context_name_ends_with_the_instance_it_was_given() -> None:
    assert context_name("alpha") != context_name("beta")
    assert context_name("alpha").endswith("-alpha")


def test_enter_origin_repo_makes_the_working_directory_the_new_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = enter_origin_repo(tmp_path, monkeypatch)

    assert Path.cwd().resolve() == root.resolve()
    assert repo.find_root(Path.cwd()) == root.resolve()
    assert repo.repo_slug(root) == ORIGIN_SLUG


def test_the_git_configuration_around_the_test_does_not_shape_the_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A global configuration that copies a template into every new repository, as a
    machine's own may, leaves nothing in the one made here."""
    template = tmp_path / "template"
    template.mkdir()
    (template / "marker").write_text("copied by git init\n", encoding="utf-8")
    global_config = tmp_path / "global-config"
    global_config.write_text(f"[init]\n\ttemplateDir = {template}\n", encoding="utf-8")
    with monkeypatch.context() as machine:
        machine.setenv("GIT_CONFIG_GLOBAL", str(global_config))
        root = origin_repo(tmp_path)

    assert (root / ".git").is_dir()
    assert not (root / ".git" / "marker").exists()


def test_a_repository_the_environment_names_is_not_the_one_that_is_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A suite started from a git hook inherits `GIT_DIR`, which would make `git init`
    act on that directory and leave the new root without a repository."""
    elsewhere = tmp_path / "elsewhere"
    with monkeypatch.context() as hook:
        hook.setenv("GIT_DIR", str(elsewhere))
        root = origin_repo(tmp_path)

    assert (root / ".git").is_dir()
    assert not elsewhere.exists()
    assert repo.repo_slug(root) == ORIGIN_SLUG


def test_the_deadline_of_every_git_process_comes_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REPO_ORIGIN_TEST_TIMEOUT_SECONDS", "not-a-number")

    with pytest.raises(HostProbeError, match="REPO_ORIGIN_TEST_TIMEOUT_SECONDS"):
        origin_repo(tmp_path)


def test_a_git_command_that_fails_is_reported_with_the_command_and_its_error(
    tmp_path: Path,
) -> None:
    with pytest.raises(RuntimeError, match="exited with status") as excinfo:
        _git(tmp_path, "rev-parse", "--verify", "no-such-revision")

    assert "no-such-revision" in str(excinfo.value)
