"""The git fixtures read no git configuration but the fixture repository's own.

A guarded Claude Code session reaches `git` through the environment: a global config file, and
`core.hooksPath` through `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>` and `GIT_CONFIG_VALUE_<n>`.
Configuration that arrives that way outranks a repository's own, so every fixture commit ran the
session's hooks and was refused, and the suite failed on a laptop where it passes on a CI runner.
`hermetic_git_env` drops that configuration, and the `pytest_configure` hook in
`tests/conftest.py` applies it to the whole run, before any test module is imported.

The same function drops the variables that name which repository git acts on. Git exports them to
every hook it runs, so a suite started by the pre-push hook inherits `GIT_DIR`, and every fixture
`git init`, `git add` and `git commit` would act on the repository that runs the tests instead of
the temporary directory they were given. Test modules also ask git for the repository root while
they are imported, which is before any fixture runs, so the scrub has to be in place by then.

These tests pin both halves of each: the function by what it removes and keeps, and the behavior by
a real `git commit` that a hook injected through the environment refuses and the scrubbed
environment lets through, and by a nested pytest run, started with a hook's `GIT_DIR` and
`GIT_INDEX_FILE` pointing at a throwaway repository, that must leave that repository as it was. The
hook is a generated Python script, so the case needs no shell.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import gitfixtures
import pytest
from devcontainer_config.repo import find_root
from gitfixtures import commit_text, generated_root, hermetic_git_env, init_repo, rev_parse

_DROPPED = [
    "GIT_CONFIG_SYSTEM",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_KEY_0",
    "GIT_CONFIG_KEY_12",
    "GIT_CONFIG_VALUE_0",
    "GIT_CONFIG_VALUE_12",
]


@pytest.mark.parametrize("name", _DROPPED)
def test_a_variable_that_injects_git_configuration_is_dropped(name: str) -> None:
    assert name not in hermetic_git_env({name: "injected"})


def test_the_global_config_is_an_empty_file_and_the_system_config_is_off() -> None:
    scrubbed = hermetic_git_env({"GIT_CONFIG_GLOBAL": "/home/ada/guard.gitconfig"})
    assert scrubbed["GIT_CONFIG_GLOBAL"] == os.devnull
    assert scrubbed["GIT_CONFIG_NOSYSTEM"] == "1"


def test_every_other_variable_is_kept_and_the_input_is_not_touched() -> None:
    env = {"PATH": "/bin", "HOME": "/home/ada", "GIT_CONFIG_COUNT": "1", "GIT_EDITOR": "true"}
    before = dict(env)
    scrubbed = hermetic_git_env(env)
    assert {name: scrubbed[name] for name in ("PATH", "HOME", "GIT_EDITOR")} == {
        "PATH": "/bin",
        "HOME": "/home/ada",
        "GIT_EDITOR": "true",
    }
    assert env == before


def _hooks_refusing_every_commit(parent: Path) -> Path:
    hooks = generated_root(parent)
    hook = hooks / "pre-commit"
    hook.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(1)\n", encoding="utf-8")
    hook.chmod(0o755)
    return hooks


def _session_env(hooks: Path) -> dict[str, str]:
    """What a guarded session gives a child process: `core.hooksPath` through GIT_CONFIG_*."""
    return {
        **os.environ,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.hooksPath",
        "GIT_CONFIG_VALUE_0": str(hooks),
    }


def _commit_in_a_fresh_repository(parent: Path, env: Mapping[str, str]) -> int:
    """The exit code of a `git commit` in a new repository that sets its own identity."""
    root = generated_root(parent)
    steps = [
        ["git", "init", str(root)],
        ["git", "-C", str(root), "config", "user.email", "fixture@example.com"],
        ["git", "-C", str(root), "config", "user.name", "fixture"],
        ["git", "-C", str(root), "config", "commit.gpgsign", "false"],
    ]
    for step in steps:
        subprocess.run(step, check=True, capture_output=True, env=dict(env))
    (root / "seed.txt").write_text("seed\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "seed.txt"], check=True, env=dict(env))
    done = subprocess.run(
        ["git", "-C", str(root), "commit", "-m", "seed"], capture_output=True, env=dict(env)
    )
    return done.returncode


def test_a_hook_injected_through_the_environment_refuses_the_commit(tmp_path: Path) -> None:
    """The failure this module exists for, shown to happen without the scrub."""
    hooks = _hooks_refusing_every_commit(tmp_path)
    assert _commit_in_a_fresh_repository(tmp_path, _session_env(hooks)) != 0


def test_the_scrubbed_environment_lets_the_commit_through(tmp_path: Path) -> None:
    hooks = _hooks_refusing_every_commit(tmp_path)
    scrubbed = hermetic_git_env(_session_env(hooks))
    assert _commit_in_a_fresh_repository(tmp_path, scrubbed) == 0


def test_the_whole_run_carries_no_injected_git_configuration() -> None:
    """The autouse fixture applied the scrub: this fails when it is removed or stops working."""
    assert os.environ.get("GIT_CONFIG_GLOBAL") == os.devnull
    assert not [name for name in os.environ if re.match(r"GIT_CONFIG_(COUNT|KEY_|VALUE_)", name)]


# ---------------------------------------------------------------------------
# the repository a hook names
# ---------------------------------------------------------------------------

_REPOSITORY_LOCATING = [
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
]

_TIMEOUT_ENV_VAR = "GIT_ISOLATION_TEST_TIMEOUT_SECONDS"

# Taken while this module is imported, which is before any fixture has run: pytest imports every
# test module to collect it, and several of them ask git for the repository root at import time.
_REPOSITORY_ENV_AT_COLLECTION = [name for name in _REPOSITORY_LOCATING if name in os.environ]
_ROOT_AT_COLLECTION = find_root(Path(__file__).resolve().parent)


@pytest.mark.parametrize("name", _REPOSITORY_LOCATING)
def test_a_variable_that_names_the_repository_to_act_on_is_dropped(name: str) -> None:
    assert name not in hermetic_git_env({name: "/the/repository/that/runs/the/tests"})


def test_the_repository_locating_variables_are_one_named_constant() -> None:
    """The scrub is derived from the constant, so a variable added to it is dropped too."""
    assert set(gitfixtures.REPOSITORY_LOCATING_VARIABLES) >= set(_REPOSITORY_LOCATING)
    scrubbed = hermetic_git_env({name: "x" for name in gitfixtures.REPOSITORY_LOCATING_VARIABLES})
    assert not set(gitfixtures.REPOSITORY_LOCATING_VARIABLES) & set(scrubbed)


def test_the_whole_run_names_no_repository_for_git_to_act_on() -> None:
    """The scrub covers the run: a hook's GIT_DIR cannot reach a fixture's git."""
    assert not [name for name in _REPOSITORY_LOCATING if name in os.environ]


def test_the_scrub_is_in_place_before_any_test_module_is_imported() -> None:
    """A fixture runs after collection, too late for a module that asks git while it is imported."""
    assert _REPOSITORY_ENV_AT_COLLECTION == []
    assert _ROOT_AT_COLLECTION.resolve() == Path(__file__).resolve().parent.parent


def test_a_fixture_commit_lands_in_the_fixture_repository(tmp_path: Path) -> None:
    """Also a probe the nested run below starts, with a hook's environment around it."""
    root = generated_root(tmp_path)
    init_repo(root)
    commit = commit_text(root, "seed.txt", "seed\n", "seed")

    assert rev_parse(root, "HEAD") == commit
    git_dir = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--absolute-git-dir"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert Path(git_dir).resolve() == (root / ".git").resolve()


def _fingerprint(repository: Path) -> dict[str, object]:
    """What a stray `add` or `commit` would change: the index file, HEAD, status and the refs."""

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repository), *args], capture_output=True, text=True, check=True
        ).stdout

    return {
        "index": (repository / ".git" / "index").read_bytes(),
        "head": git("rev-parse", "HEAD"),
        "status": git("status", "--porcelain"),
        "refs": git("for-each-ref"),
    }


def test_a_run_started_by_a_git_hook_never_acts_on_the_repository_the_hook_names(
    tmp_path: Path,
) -> None:
    """What `git push` does: the pre-push hook runs `make test` with GIT_DIR set, and the suite's
    own git repositories must still be the ones in their temporary directories."""
    victim = generated_root(tmp_path)
    init_repo(victim)
    commit_text(victim, "seed.txt", "seed\n", "seed")
    before = _fingerprint(victim)
    hook_env = {
        **os.environ,
        "GIT_DIR": str(victim / ".git"),
        "GIT_INDEX_FILE": str(victim / ".git" / "index"),
    }
    root = find_root(Path(__file__).resolve().parent)
    module = Path(__file__).relative_to(root)
    probes = [
        f"{module}::test_a_fixture_commit_lands_in_the_fixture_repository",
        f"{module}::test_the_scrub_is_in_place_before_any_test_module_is_imported",
    ]

    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", *probes],
        cwd=root,
        env=hook_env,
        capture_output=True,
        text=True,
        check=False,
        timeout=float(os.environ.get(_TIMEOUT_ENV_VAR, "120")),
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert _fingerprint(victim) == before
