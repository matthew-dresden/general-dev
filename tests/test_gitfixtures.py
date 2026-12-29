"""The git fixtures read no git configuration but the fixture repository's own.

A guarded Claude Code session reaches `git` through the environment: a global config
file, and `core.hooksPath` through `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>` and
`GIT_CONFIG_VALUE_<n>`. Configuration that arrives that way outranks a repository's own,
so every fixture commit ran the session's hooks and was refused, and the suite failed on
a laptop where it passes on a CI runner. `hermetic_git_env` drops that configuration,
and the `pytest_configure` hook in `tests/conftest.py` applies it to the whole run,
before any test module is imported.

The same function drops the variables that name which repository git acts on. Git
exports them to every hook it runs, so a suite started by the pre-push hook inherits
`GIT_DIR`, and every fixture `git init`, `git add` and `git commit` would act on the
repository that runs the tests instead of the temporary directory they were given. Test
modules also ask git for the repository root while they are imported, which is before
any fixture runs, so the scrub has to be in place by then. The set of those variables is
not kept by hand: `gitfixtures` asks the installed git for it with `git rev-parse
--local-env-vars`, so it tracks git and fails fast when git cannot say.

These tests pin both halves of each: the function by what it removes and keeps, and the
behavior by a real `git commit` that a hook injected through the environment refuses and
the scrubbed environment lets through, and by a nested pytest run, started with a hook's
`GIT_DIR` and `GIT_INDEX_FILE` pointing at a throwaway repository, that must leave that
repository, its config included, as it was. A second nested run records the process
environment on both sides of the session and must find it unchanged, so the restore at
the end of the session is pinned too. The hooks and the git stand-ins are generated
Python scripts, so the cases need no shell.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import gitfixtures
import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gd_kit.executables import resolve_executable
from gitfixtures import (
    commit_text,
    generated_repository,
    generated_root,
    hermetic_git_env,
    init_repo,
    rev_parse,
    stage_text,
)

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


_ASKPASS_VARIABLES = ["GIT_ASKPASS", "SSH_ASKPASS"]


@pytest.mark.parametrize("name", _ASKPASS_VARIABLES)
def test_an_askpass_variable_of_the_session_is_dropped(name: str) -> None:
    """An askpass answers git's credential prompts from the session around the suite,
    which `GIT_TERMINAL_PROMPT=0` does not hold back, so the scrub drops it with the
    configuration the session injects."""
    assert name not in hermetic_git_env({name: "/the/session/askpass"})


def test_every_other_variable_is_kept_and_the_input_is_not_touched() -> None:
    env = {
        "PATH": "/bin",
        "HOME": "/home/ada",
        "GIT_CONFIG_COUNT": "1",
        "GIT_EDITOR": "true",
    }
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
    """What a guarded session gives a child process: `core.hooksPath` through
    GIT_CONFIG_*."""
    return {
        **os.environ,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.hooksPath",
        "GIT_CONFIG_VALUE_0": str(hooks),
    }


def _commit_in_a_fresh_repository(parent: Path, env: Mapping[str, str]) -> int:
    """The exit code of a `git commit` in a new repository that sets its own
    identity."""
    root = generated_root(parent)
    steps = [
        ["git", "init", str(root)],
        ["git", "-C", str(root), "config", "user.email", "fixture@example.com"],
        ["git", "-C", str(root), "config", "user.name", "fixture"],
        ["git", "-C", str(root), "config", "commit.gpgsign", "false"],
    ]
    for step in steps:
        subprocess.run(
            step,
            check=True,
            capture_output=True,
            env=dict(env),
            timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        )
    (root / "seed.txt").write_text("seed\n", encoding="utf-8")
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "add", "seed.txt"],
        check=True,
        env=dict(env),
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    done = subprocess.run(
        [resolve_executable("git"), "-C", str(root), "commit", "-m", "seed"],
        capture_output=True,
        env=dict(env),
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    return done.returncode


def test_a_hook_injected_through_the_environment_refuses_the_commit(
    tmp_path: Path,
) -> None:
    """The failure this module exists for, shown to happen without the scrub."""
    hooks = _hooks_refusing_every_commit(tmp_path)
    assert _commit_in_a_fresh_repository(tmp_path, _session_env(hooks)) != 0


def test_the_scrubbed_environment_lets_the_commit_through(tmp_path: Path) -> None:
    hooks = _hooks_refusing_every_commit(tmp_path)
    scrubbed = hermetic_git_env(_session_env(hooks))
    assert _commit_in_a_fresh_repository(tmp_path, scrubbed) == 0


def _askpass_answering(parent: Path) -> Path:
    """An askpass stand-in that answers every prompt with one made-up word."""
    program = generated_root(parent) / "askpass"
    program.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdout.write('stand-in-answer\\n')\n",
        encoding="utf-8",
    )
    program.chmod(0o755)
    return program


def _session_env_with_an_askpass(parent: Path) -> dict[str, str]:
    """What a session that exports an askpass gives a child, with terminal prompts
    off: the askpass stays the one channel a credential question can be answered
    through."""
    return {
        **os.environ,
        "GIT_ASKPASS": str(_askpass_answering(parent)),
        "GIT_TERMINAL_PROMPT": "0",
    }


def _fill_with_no_helper(parent: Path, env: Mapping[str, str]) -> int:
    """The exit code of `git credential fill` for a host nothing holds a credential
    for: the helpers are reset, the question arrives as a file, and the askpass of
    `env` is the only channel left to answer it through."""
    question = generated_root(parent) / "question"
    question.write_text(
        "url=https://fill.example.invalid/repo.git\n\n", encoding="utf-8"
    )
    with question.open(encoding="utf-8") as stdin:
        done = subprocess.run(
            [
                resolve_executable("git"),
                "-c",
                "credential.helper=",
                "credential",
                "fill",
            ],
            stdin=stdin,
            capture_output=True,
            text=True,
            env=dict(env),
            check=False,
            timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        )
    return done.returncode


def test_an_askpass_of_the_session_answers_a_fill_without_the_scrub(
    tmp_path: Path,
) -> None:
    """The leak the scrub exists to close, shown to happen without it: git holds no
    credential for the host and may not prompt, yet the session's askpass answers and
    the fill succeeds."""
    assert _fill_with_no_helper(tmp_path, _session_env_with_an_askpass(tmp_path)) == 0


def test_the_scrubbed_environment_answers_no_fill_through_an_askpass(
    tmp_path: Path,
) -> None:
    """With the scrub, no askpass of the session reaches git, so a fill whose helper
    list is empty and whose prompts are off fails instead of being answered."""
    scrubbed = hermetic_git_env(_session_env_with_an_askpass(tmp_path))
    assert _fill_with_no_helper(tmp_path, scrubbed) != 0


def test_the_whole_run_carries_no_injected_git_configuration() -> None:
    """The `pytest_configure` hook applied the scrub: this fails when it is removed or
    broken."""
    assert os.environ.get("GIT_CONFIG_GLOBAL") == os.devnull
    assert not [
        name for name in os.environ if re.match(r"GIT_CONFIG_(COUNT|KEY_|VALUE_)", name)
    ]


def test_the_whole_run_carries_no_askpass_of_the_session() -> None:
    """The `pytest_configure` hook applied the scrub: no askpass of the session is in
    the environment of the run, which fails when the scrub stops dropping one."""
    assert not [
        name for name in gitfixtures.ASKPASS_ENVIRONMENT_VARIABLES if name in os.environ
    ]


# ---------------------------------------------------------------------------
# the repository a hook names
# ---------------------------------------------------------------------------

# Variables `git rev-parse --local-env-vars` reports, each of which the derived set must
# hold. The first seven name the repository, its work tree, index, object stores and
# path prefix; the rest are the config, graft, replace and shallow-clone settings that
# are local to it.
_REPORTED_BY_GIT = [
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
    "GIT_CONFIG",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_GRAFT_FILE",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE",
    "GIT_SHALLOW_FILE",
]

_TIMEOUT_ENV_VAR = "GIT_ISOLATION_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 120.0

# What a git stand-in says on stderr, so a failure that quotes git can be told from one
# that does not.
_STAND_IN_COMPLAINT = "the stand-in git refuses\n"

# Taken while this module is imported, which is before any fixture has run: pytest
# imports every test module to collect it, and several of them ask git for the
# repository root at import time.
_REPOSITORY_ENV_AT_COLLECTION = [
    name for name in gitfixtures.REPOSITORY_LOCATING_VARIABLES if name in os.environ
]
_ROOT_AT_COLLECTION = find_root(Path(__file__).resolve().parent)


@pytest.mark.parametrize("name", _REPORTED_BY_GIT)
def test_a_variable_git_reports_as_local_to_a_repository_is_dropped(name: str) -> None:
    assert name not in hermetic_git_env({name: "/the/repository/that/runs/the/tests"})


def _local_env_variables_reported_by_git() -> list[str]:
    return subprocess.run(
        [resolve_executable("git"), "rev-parse", "--local-env-vars"],
        capture_output=True,
        text=True,
        check=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    ).stdout.split()


def test_the_scrubbed_set_is_the_one_git_reports() -> None:
    """Derived, not copied: it equals what the installed git says, so it tracks git."""
    reported = _local_env_variables_reported_by_git()
    assert set(reported) >= set(_REPORTED_BY_GIT)
    assert sorted(gitfixtures.REPOSITORY_LOCATING_VARIABLES) == sorted(reported)


def test_the_scrub_reads_the_derived_set_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One source: a name in the derived set is dropped and a name outside it is kept,
    GIT_DIR included, so no second list hides inside `hermetic_git_env`."""
    monkeypatch.setattr(
        gitfixtures, "REPOSITORY_LOCATING_VARIABLES", ("GIT_ONLY_THE_SET_COUNTS",)
    )
    scrubbed = hermetic_git_env(
        {"GIT_ONLY_THE_SET_COUNTS": "x", "GIT_DIR": "/the/repository"}
    )
    assert "GIT_ONLY_THE_SET_COUNTS" not in scrubbed
    assert scrubbed["GIT_DIR"] == "/the/repository"


def test_every_name_in_the_derived_set_is_dropped() -> None:
    names = gitfixtures.REPOSITORY_LOCATING_VARIABLES
    scrubbed = hermetic_git_env({name: "x" for name in names})
    assert not set(names) & set(scrubbed)


def test_the_scrub_does_not_start_git_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Git is asked once, when `gitfixtures` is imported, and not on every scrubbed
    call."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("hermetic_git_env started a process")

    monkeypatch.setattr(subprocess, "run", refuse)
    assert "GIT_DIR" not in hermetic_git_env({"GIT_DIR": "/the/repository"})


def _git_stand_in(parent: Path, *, exit_code: int, stdout: str) -> Path:
    """A directory holding a `git` that prints `stdout`, complains on stderr and
    exits."""
    directory = generated_root(parent)
    stand_in = directory / "git"
    stand_in.write_text(
        f"#!{sys.executable}\nimport sys\n"
        f"sys.stdout.write({stdout!r})\nsys.stderr.write({_STAND_IN_COMPLAINT!r})\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    stand_in.chmod(0o755)
    return directory


def test_the_derivation_reads_the_names_git_prints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "PATH", str(_git_stand_in(tmp_path, exit_code=0, stdout="GIT_A\nGIT_B\n"))
    )
    assert gitfixtures.git_local_env_variables() == ("GIT_A", "GIT_B")


def test_the_derivation_fails_naming_the_command_when_git_cannot_be_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(generated_root(tmp_path)))
    with pytest.raises(
        RuntimeError, match=r"git rev-parse --local-env-vars.*could not be run"
    ):
        gitfixtures.git_local_env_variables()


def test_the_derivation_quotes_git_when_git_exits_non_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "PATH", str(_git_stand_in(tmp_path, exit_code=3, stdout="GIT_A\n"))
    )
    with pytest.raises(RuntimeError, match=r"exited with status 3") as raised:
        gitfixtures.git_local_env_variables()
    assert _STAND_IN_COMPLAINT.strip() in str(raised.value)


def test_the_derivation_fails_when_git_names_no_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(_git_stand_in(tmp_path, exit_code=0, stdout="")))
    with pytest.raises(RuntimeError, match=r"printed no variable names"):
        gitfixtures.git_local_env_variables()


def test_the_whole_run_names_no_repository_for_git_to_act_on() -> None:
    """The scrub covers the run: a hook's GIT_DIR cannot reach a fixture's git."""
    assert not [
        name for name in gitfixtures.REPOSITORY_LOCATING_VARIABLES if name in os.environ
    ]


def test_the_scrub_is_in_place_before_any_test_module_is_imported() -> None:
    """A fixture runs after collection, too late for a module that asks git while it is
    imported."""
    assert _REPOSITORY_ENV_AT_COLLECTION == []
    assert _ROOT_AT_COLLECTION.resolve() == Path(__file__).resolve().parent.parent


def test_a_fixture_commit_lands_in_the_fixture_repository(tmp_path: Path) -> None:
    """Also a probe the nested run below starts, with a hook's environment around it."""
    root = generated_root(tmp_path)
    init_repo(root)
    commit = commit_text(root, "seed.txt", "seed\n", "seed")

    assert rev_parse(root, "HEAD") == commit
    git_dir = subprocess.run(
        [resolve_executable("git"), "-C", str(root), "rev-parse", "--absolute-git-dir"],
        capture_output=True,
        text=True,
        check=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    ).stdout.strip()
    assert Path(git_dir).resolve() == (root / ".git").resolve()


def test_a_generated_repository_is_a_fresh_repository_at_its_resolved_path(
    tmp_path: Path,
) -> None:
    real = generated_root(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(real)

    first = generated_repository(link)
    second = generated_repository(link)

    assert first != second
    for root in (first, second):
        assert real.resolve() in root.parents
        top = subprocess.run(
            [
                resolve_executable("git"),
                "-C",
                str(root),
                "rev-parse",
                "--show-toplevel",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        ).stdout.strip()
        assert root == root.resolve()
        assert Path(top) == root


def _fingerprint(repository: Path) -> dict[str, object]:
    """What a stray `add`, `commit` or `config` would change: the index file, the
    repository's own config, HEAD, status and the refs."""

    def git(*args: str) -> str:
        return subprocess.run(
            [resolve_executable("git"), "-C", str(repository), *args],
            capture_output=True,
            text=True,
            check=True,
            timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        ).stdout

    return {
        "index": (repository / ".git" / "index").read_bytes(),
        "config": (repository / ".git" / "config").read_bytes(),
        "head": git("rev-parse", "HEAD"),
        "status": git("status", "--porcelain"),
        "refs": git("for-each-ref"),
    }


def _seeded_repository(parent: Path) -> Path:
    root = generated_root(parent)
    init_repo(root)
    commit_text(root, "seed.txt", "seed\n", "seed")
    return root


def test_the_fingerprint_sees_a_change_to_the_repository_config(tmp_path: Path) -> None:
    """The incident wrote `user`, `commit.gpgsign` and `core.bare` into the repository's
    config, so a fingerprint blind to the config could not tell the nested run below
    from a clean one."""
    root = _seeded_repository(tmp_path)
    before = _fingerprint(root)
    assert _fingerprint(root) == before

    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "config",
            "commit.gpgsign",
            "true",
        ],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )

    assert _fingerprint(root) != before


def _repository_root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _probe_ids(*names: str) -> list[str]:
    """Node ids of tests in this module, relative to the root the nested run starts
    in."""
    module = Path(__file__).relative_to(_repository_root())
    return [f"{module}::{name}" for name in names]


def _hook_names(repository: Path) -> dict[str, str]:
    """What git exports to a hook it runs for `repository`: the git directory and the
    index."""
    git_dir = repository / ".git"
    return {"GIT_DIR": str(git_dir), "GIT_INDEX_FILE": str(git_dir / "index")}


def _run_nested(
    command: list[str], env: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=_repository_root(),
        env=dict(env),
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )


def test_a_run_started_by_a_git_hook_never_acts_on_the_repository_the_hook_names(
    tmp_path: Path,
) -> None:
    """What `git push` does: the pre-push hook runs `make test` with GIT_DIR set, and
    the suite's own git repositories must still be the ones in their temporary
    directories."""
    victim = _seeded_repository(tmp_path)
    before = _fingerprint(victim)
    probes = _probe_ids(
        "test_a_fixture_commit_lands_in_the_fixture_repository",
        "test_the_scrub_is_in_place_before_any_test_module_is_imported",
    )

    done = _run_nested(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", *probes],
        {**os.environ, **_hook_names(victim)},
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert _fingerprint(victim) == before


# Starts a pytest session in this interpreter and records the process environment on
# both sides of it, so what the session leaves behind once it has ended is visible from
# outside. Python removes a trailing backslash and its newline inside this string, so
# the script text has no line break where a line below ends in a backslash.
_SESSION_RECORDER = """\
import json
import os
import sys

import pytest

record, *pytest_args = sys.argv[1:]
# The outer session's marker for the running test: the nested session replaces it and \
removes it on
# the way out, which is pytest's own bookkeeping and not what is under test.
os.environ.pop("PYTEST_CURRENT_TEST", None)
before = dict(os.environ)
code = int(pytest.main(pytest_args))
after = dict(os.environ)
with open(record, "w", encoding="utf-8") as handle:
    json.dump({"code": code, "before": before, "after": after}, handle)
"""


def test_the_process_environment_is_restored_when_the_session_ends(
    tmp_path: Path,
) -> None:
    """The session runs with a hook's and a guard's variables removed, and puts them
    back at the end: this fails when the cleanup that restores them is removed from
    `pytest_configure`."""
    victim = _seeded_repository(tmp_path)
    guard_config = tmp_path / "guard.gitconfig"
    guard_config.write_text("", encoding="utf-8")
    env = {
        **_session_env(_hooks_refusing_every_commit(tmp_path)),
        **_hook_names(victim),
        "GIT_CONFIG_GLOBAL": str(guard_config),
    }
    record = tmp_path / "environment.json"
    probes = _probe_ids(
        "test_the_whole_run_names_no_repository_for_git_to_act_on",
        "test_the_whole_run_carries_no_injected_git_configuration",
    )

    done = _run_nested(
        [
            sys.executable,
            "-c",
            _SESSION_RECORDER,
            str(record),
            "-p",
            "no:cacheprovider",
            "-q",
        ]
        + probes,
        env,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    recorded = json.loads(record.read_text(encoding="utf-8"))
    assert recorded["code"] == 0, done.stdout + done.stderr
    before, after = recorded["before"], recorded["after"]
    assert "GIT_DIR" in before, "the nested run started without the hook's variables"
    changed = sorted(
        name
        for name in before.keys() | after.keys()
        if before.get(name) != after.get(name)
    )
    assert changed == [], f"the session ended without restoring: {changed}"


# ---------------------------------------------------------------------------
# tracked_files: the one listing of what git tracks
# ---------------------------------------------------------------------------

_LISTING_TIMEOUT_ENV_VAR = "GIT_LISTING_TEST_TIMEOUT_SECONDS"
_LISTING_DEFAULT_TIMEOUT_SECONDS = 30.0
_NAME_WITH_A_NEWLINE = "odd\nname.md"
_NAMES_TRACKED = [
    "a.md",
    "b.md",
    "d.txt",
    "docs/c.md",
    "has space.md",
    _NAME_WITH_A_NEWLINE,
]


def _listing_timeout() -> float:
    return read_positive_seconds(
        _LISTING_TIMEOUT_ENV_VAR, _LISTING_DEFAULT_TIMEOUT_SECONDS
    )


def _repository_with_tracked_files(parent: Path) -> Path:
    """A repository tracking `_NAMES_TRACKED` and holding one file git does not
    track."""
    root = generated_root(parent)
    init_repo(root)
    for name in _NAMES_TRACKED:
        stage_text(root, name, "tracked\n")
    (root / "untracked.md").write_text("not tracked\n", encoding="utf-8")
    return root


def test_the_listing_names_every_tracked_file_in_order_and_no_untracked_one(
    tmp_path: Path,
) -> None:
    root = _repository_with_tracked_files(tmp_path)
    listed = gitfixtures.tracked_files(root, timeout=_listing_timeout())
    assert listed == sorted(_NAMES_TRACKED)
    assert "untracked.md" not in listed


def test_the_listing_keeps_a_name_with_a_space_or_a_newline_whole(
    tmp_path: Path,
) -> None:
    listed = gitfixtures.tracked_files(
        _repository_with_tracked_files(tmp_path), timeout=_listing_timeout()
    )
    assert "has space.md" in listed
    assert _NAME_WITH_A_NEWLINE in listed


def test_the_listing_is_narrowed_by_a_pathspec(tmp_path: Path) -> None:
    root = _repository_with_tracked_files(tmp_path)
    markdown = gitfixtures.tracked_files(root, "*.md", timeout=_listing_timeout())
    assert markdown == sorted(name for name in _NAMES_TRACKED if name.endswith(".md"))
    assert gitfixtures.tracked_files(root, "docs", timeout=_listing_timeout()) == [
        "docs/c.md"
    ]


def test_the_listing_is_about_the_root_it_is_given_whatever_git_dir_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hook's `GIT_DIR` names the repository that runs the suite, never the one to
    list."""
    mine = _repository_with_tracked_files(tmp_path)
    other = generated_root(tmp_path)
    init_repo(other)
    stage_text(other, "other.md", "tracked elsewhere\n")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    listed = gitfixtures.tracked_files(mine, timeout=_listing_timeout())
    assert listed == sorted(_NAMES_TRACKED)
    assert "other.md" not in listed


def test_the_listing_fails_naming_the_root_when_git_cannot_list_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    not_a_repository = generated_root(tmp_path)
    with pytest.raises(RuntimeError, match=r"git ls-files") as raised:
        gitfixtures.tracked_files(not_a_repository, timeout=_listing_timeout())
    assert str(not_a_repository) in str(raised.value)
