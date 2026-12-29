"""Shared git-repository test primitives (spec Section 4.6 test suite).

Consumed by `tests/test_lint_secrets_cli.py`, `tests/test_repo.py`,
`tests/test_cli.py`, `tests/test_secrets_range.py` and `tests/test_secrets.py`,
all of which build real, disposable git repositories under `tmp_path` by
shelling out to the actual `git` binary rather than mocking one, so the
primitives that do that work belong in exactly one place instead of being
copied into each file.
That place is this module, `tests/gitfixtures.py`, and deliberately not
`tests/conftest.py`, because that path is already claimed by another work
unit's unrelated answers-payload builders. pytest's default prepend import
mode inserts `tests/` on `sys.path`, which makes any sibling
module under `tests/` importable by name, so no shared-fixture module needs
to contest that path.

The `devcontainer_config` import is deferred into the function bodies below
(`import_cli` / `import_secrets` / `import_secrets_scan`) instead of done once at module
scope, for the reason every consumer's own module docstring documents: the TDD RED gate
stashes a unit's production-source files and re-runs a single named test node, and a
module-level `from devcontainer_config... import ...` (or a `gd_kit` one) here would
fail COLLECTION for every consumer that imports this module, instead of failing only the
one test for the real reason.

No credential-shaped literal is ever stored pre-assembled in this file.
`credential_line` builds a positive sample at run time from
`gd_kit.secrets_scan.SAMPLE_PREFIXES` plus a `uuid.uuid4()` suffix,
the same discipline `tests/test_secrets_scan.py` documents for the scanner's own
case table, so this module itself never becomes something a future
`make lint-secrets` run would flag.
"""

from __future__ import annotations

import importlib
import os
import re
import subprocess
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType

import pytest
from gd_kit.executables import resolve_executable

# The environment variables that carry git configuration into a process. A guarded
# Claude Code session injects its commit guard through them: a global config file, and
# `core.hooksPath` through the GIT_CONFIG_COUNT / GIT_CONFIG_KEY_<n> /
# GIT_CONFIG_VALUE_<n> triple. Configuration that comes in this way outranks a
# repository's own, so a fixture repository cannot override it with `git config`, and
# the guard's hooks then refuse the fixture's commits.
_GIT_CONFIG_VARIABLE = re.compile(
    r"^GIT_CONFIG_(SYSTEM|PARAMETERS|COUNT|KEY_\d+|VALUE_\d+)$"
)

# The variables that hand git an askpass program: GIT_ASKPASS names one directly, and
# SSH_ASKPASS is the fallback when neither core.askPass nor GIT_ASKPASS answers. An
# askpass answers git's credential prompts for the session around the suite, and
# `GIT_TERMINAL_PROMPT=0` holds back only the terminal prompt, never the askpass, so a
# session that exports one decides what a fixture's `git credential fill` is answered
# with: this container's session exports the VS Code server's askpass, which answered a
# fixture's fill with this machine's own credential for one host and with empty values
# for another, and blocked the git of another test on the session's IPC. Dropped with
# the configuration variables, so the git a fixture runs is answered by its helper and
# its prompts alone, never by the session's.
ASKPASS_ENVIRONMENT_VARIABLES: tuple[str, ...] = ("GIT_ASKPASS", "SSH_ASKPASS")

_LOCAL_ENV_VARS_COMMAND = ("git", "rev-parse", "--local-env-vars")

# The variable and the default bounding every git command a fixture runs. The reader
# is imported late, in `_timeout_seconds`, for the reason the module docstring gives:
# a module-level `devcontainer_config` import here would fail collection for every
# consumer when the production sources are stashed.
_TIMEOUT_ENV_VAR = "GIT_FIXTURES_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0


def _timeout_seconds() -> float:
    """The seconds one git command a fixture runs may take, read from the environment
    through the shared reader, imported here for the reason the module docstring
    gives."""
    hostprobe = importlib.import_module("devcontainer_config.hostprobe")
    reader: Callable[[str, float], float] = hostprobe.read_positive_seconds
    return reader(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)


def git_local_env_variables() -> tuple[str, ...]:
    """The variables git treats as local to one repository, as the installed git reports
    them.

    `git rev-parse --local-env-vars` prints the names, one per line, and needs no
    repository to do it. Asking git keeps the set in step with the git that runs the
    tests, which a copy kept here would not be. This is the one place that produces it.
    It raises, naming the command, when git cannot be run, exits non-zero or names
    nothing, because an empty set would scrub nothing and leave the suite able to act on
    the repository that runs it.
    """
    shown = " ".join(_LOCAL_ENV_VARS_COMMAND)
    try:
        done = subprocess.run(
            _LOCAL_ENV_VARS_COMMAND,
            capture_output=True,
            text=True,
            check=False,
            timeout=_timeout_seconds(),
        )
    except OSError as error:
        raise RuntimeError(
            "cannot derive the variables git treats as local to a repository: "
            f"`{shown}` could "
            f"not be run ({error}); install git and put it on PATH"
        ) from error
    if done.returncode != 0:
        raise RuntimeError(
            "cannot derive the variables git treats as local to a repository: "
            f"`{shown}` exited "
            f"with status {done.returncode}: {done.stderr.strip()}"
        )
    names = tuple(done.stdout.split())
    if not names:
        raise RuntimeError(
            "cannot derive the variables git treats as local to a repository: "
            f"`{shown}` printed "
            "no variable names"
        )
    return names


# The environment variables that name which repository, work tree and index `git` acts
# on, and the rest that git itself calls local to a repository
# (`git_local_env_variables`). Git exports them to every hook it runs: the pre-push hook
# starts with `GIT_DIR` set to the absolute git directory of the repository being pushed
# from. A suite started from a hook therefore inherits them, and every fixture `git
# init`, `git add` and `git commit` would act on the repository that runs the tests
# instead of the temporary directory it was given, overwriting its index and rewriting
# its config. Tests must never act on the repository that runs them, so they are dropped
# from every environment this module hands to `git`, and the whole session runs without
# them. Derived once, when this module is imported, so `hermetic_git_env` starts no
# process.
REPOSITORY_LOCATING_VARIABLES: tuple[str, ...] = git_local_env_variables()


def hermetic_git_env(env: Mapping[str, str]) -> dict[str, str]:
    """`env` with git configured by the repository alone, never by the process around
    it.

    Every variable that injects git configuration or names the repository to act on
    (`REPOSITORY_LOCATING_VARIABLES`), and every askpass of the session
    (`ASKPASS_ENVIRONMENT_VARIABLES`), is dropped, then the global config is pointed at
    an empty file and the system config is switched off, so a fixture repository's own
    `git config` is the only configuration `git` reads, `git` finds that repository
    from its working directory alone, and a credential question is answered by a
    helper the fixture named and never by the session's askpass. Nothing else in `env`
    changes, and `env` itself is not touched.
    """
    kept = {
        name: value
        for name, value in env.items()
        if not _GIT_CONFIG_VARIABLE.match(name)
        and name not in REPOSITORY_LOCATING_VARIABLES
        and name not in ASKPASS_ENVIRONMENT_VARIABLES
    }
    kept["GIT_CONFIG_GLOBAL"] = os.devnull
    kept["GIT_CONFIG_NOSYSTEM"] = "1"
    return kept


def tracked_files(root: Path, *pathspec: str, timeout: float) -> list[str]:
    """Every file git tracks under `root`, sorted, optionally narrowed by `pathspec`.

    Git's own list and nothing else: no walk of the working tree, no exclusion, a
    symlink listed under its link name. The names are read NUL-separated, so one with a
    space or a newline stays whole, and git runs under `hermetic_git_env`, so a hook's
    `GIT_DIR` cannot turn the answer into one about the repository that runs the tests.
    `timeout` is the caller's, read from its own environment variable, because no bound
    is hard coded here. It raises, naming `root` and what git said, when git cannot list
    it.
    """
    done = subprocess.run(
        [resolve_executable("git"), "-C", str(root), "ls-files", "-z", "--", *pathspec],
        capture_output=True,
        text=True,
        check=False,
        env=hermetic_git_env(os.environ),
        timeout=timeout,
    )
    if done.returncode != 0:
        raise RuntimeError(f"`git ls-files` failed in {root}: {done.stderr.strip()}")
    return sorted(name for name in done.stdout.split("\0") if name)


def import_cli() -> ModuleType:
    """Import devcontainer_config.cli from inside a function body.

    See the module docstring for why this is not a module-level import.
    """
    return importlib.import_module("devcontainer_config.cli")


def import_secrets() -> ModuleType:
    """Import devcontainer_config.secrets (the general-dev sources) from inside a
    function body.

    See the module docstring for why this is not a module-level import.
    """
    return importlib.import_module("devcontainer_config.secrets")


def import_secrets_scan() -> ModuleType:
    """Import gd_kit.secrets_scan (the generic scanner) from inside a function body.

    See the module docstring for why this is not a module-level import.
    """
    return importlib.import_module("gd_kit.secrets_scan")


def generated_root(tmp_path: Path) -> Path:
    """A tmp_path subdirectory whose name is generated, never hard-coded."""
    root = tmp_path / f"checkout-{uuid.uuid4().hex}"
    root.mkdir()
    return root


def init_repo(root: Path) -> None:
    """A minimal, disposable git repository at root, ready to stage content."""
    subprocess.run(
        [resolve_executable("git"), "init", str(root)],
        check=True,
        capture_output=True,
        timeout=_timeout_seconds(),
    )
    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "config",
            "user.email",
            "devbench-test@example.com",
        ],
        check=True,
        capture_output=True,
        timeout=_timeout_seconds(),
    )
    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "config",
            "user.name",
            "devbench-test",
        ],
        check=True,
        capture_output=True,
        timeout=_timeout_seconds(),
    )
    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "config",
            "commit.gpgsign",
            "false",
        ],
        check=True,
        capture_output=True,
        timeout=_timeout_seconds(),
    )


def generated_repository(tmp_path: Path) -> Path:
    """A fresh, disposable repository under `tmp_path`, at its resolved path.

    The path is resolved because git prints resolved paths, so a test that compares one
    with the path it made compares the same spelling.
    """
    root = generated_root(tmp_path).resolve()
    init_repo(root)
    return root


def stage_text(root: Path, relative: str, content: str) -> Path:
    """Write `content` to `relative` under `root` and `git add` it; the absolute
    path."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "add", relative],
        check=True,
        capture_output=True,
        timeout=_timeout_seconds(),
    )
    return path


def stage_bytes(root: Path, relative: str, content: bytes) -> Path:
    """Write raw `content` to `relative` under `root` and `git add` it; the absolute
    path."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "add", relative],
        check=True,
        capture_output=True,
        timeout=_timeout_seconds(),
    )
    return path


def commit_text(root: Path, relative: str, content: str, message: str) -> str:
    """Write `content` to `relative`, stage it and commit it; the new commit's SHA."""
    stage_text(root, relative, content)
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "commit", "-m", message],
        check=True,
        capture_output=True,
        timeout=_timeout_seconds(),
    )
    return rev_parse(root, "HEAD")


def commit_bytes(root: Path, relative: str, content: bytes, message: str) -> str:
    """Write raw `content` to `relative`, stage it and commit it; the new commit's
    SHA."""
    stage_bytes(root, relative, content)
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "commit", "-m", message],
        check=True,
        capture_output=True,
        timeout=_timeout_seconds(),
    )
    return rev_parse(root, "HEAD")


def rev_parse(root: Path, ref: str) -> str:
    """Resolve `ref` to its full commit SHA inside the repository at `root`."""
    result = subprocess.run(
        [resolve_executable("git"), "-C", str(root), "rev-parse", ref],
        check=True,
        capture_output=True,
        text=True,
        timeout=_timeout_seconds(),
    )
    return result.stdout.strip()


def credential_line() -> str:
    """A single line that the AWS-access-key-id detector matches, built at run time.

    Composed from `SAMPLE_PREFIXES`, never stored pre-assembled: see the
    module docstring for why.
    """
    secrets_scan = import_secrets_scan()
    prefix = secrets_scan.SAMPLE_PREFIXES["aws-access-key-id"][0]
    suffix = uuid.uuid4().hex.upper()[:16]
    return f"CREDENTIAL={prefix}{suffix}\n"


def run_cli(monkeypatch: pytest.MonkeyPatch, root: Path, args: list[str]) -> int:
    """Run `devcontainer_config.cli.main(args)` with cwd set to `root`; the exit
    code."""
    cli = import_cli()
    monkeypatch.chdir(root)
    with pytest.raises(SystemExit) as exc_info:
        cli.main(args)
    code = exc_info.value.code
    if not isinstance(code, int):
        raise AssertionError(f"cli.main exited with a non-integer code: {code!r}")
    return code
