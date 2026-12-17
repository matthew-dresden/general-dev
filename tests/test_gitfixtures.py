"""The git fixtures read no git configuration but the fixture repository's own.

A guarded Claude Code session reaches `git` through the environment: a global config file, and
`core.hooksPath` through `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>` and `GIT_CONFIG_VALUE_<n>`.
Configuration that arrives that way outranks a repository's own, so every fixture commit ran the
session's hooks and was refused, and the suite failed on a laptop where it passes on a CI runner.
`hermetic_git_env` drops that configuration, and the autouse `_hermetic_git` fixture in
`tests/conftest.py` applies it to the whole run.

These tests pin both halves: the function by what it removes and keeps, and the behavior by a real
`git commit` that a hook injected through the environment refuses and the scrubbed environment lets
through. The hook is a generated Python script, so the case needs no shell.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from gitfixtures import generated_root, hermetic_git_env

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
