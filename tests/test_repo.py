"""Tests for devcontainer_config.repo.

Every fixture tree here is built under tmp_path with a root directory name
generated per test, so no assertion depends on the name or layout of the real
checkout. `find_root` is exercised against real git repositories created by
subprocess calls to the actual `git` binary, not a mocked filesystem, since
its whole job is answering a question only git can answer correctly.

The `devcontainer_config` import is deferred into function bodies (the
helpers below) instead of done once at module scope. The TDD RED gate stashes
this unit's production-source files and re-runs a single named test node; a
module-level `from devcontainer_config.repo import ...` would make the whole
file fail to COLLECT in that state (ModuleNotFoundError raised while
importing the test module), which pytest reports as exit code 2 with no test
outcome recorded, not a genuine test failure. Deferring the import lets
collection succeed either way, so each test instead fails for the real
reason -- the module is missing -- rather than erroring out during
collection.

`_PARAMETRIZE_PRIVATE_FILES` freezes `PRIVATE_FILES` exactly once, at
collection time, into a module-scope constant. Both parametrize decorators
below consume that frozen constant instead of calling
`_private_files_for_parametrize` again, and
`test_parametrize_source_is_the_real_module` asserts the frozen constant
against `repo.PRIVATE_FILES` read again at run time. Because the two sides of
that assertion are captured at different times, a real divergence between the
parametrize source and the live module is something the assertion can
detect. Comparing two same-time reads of the same cached module object
would not be: both reads always agree with each other regardless of what
PRIVATE_FILES actually holds, so the frozen constant is what makes the
comparison meaningful.

`generated_root`, `init_repo` and `commit_text` are imported from the shared
`tests/gitfixtures.py` module rather than redefined here: every fixture
repository in this file, whether or not the test goes on to commit, is built
by the shared helper, so exactly one definition of each primitive exists
across the test suite.
"""

from __future__ import annotations

import errno
import importlib
import os
import re
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest
from command_wait_support import deadline_seconds, stand_in_lifetime_seconds
from devcontainer_config.hostprobe import read_positive_seconds
from executable_support import (
    RELATIVE_ENTRIES,
    Answer,
    StandInTool,
    carried_by_working_directory,
    empty_path,
    never_answering_tool,
    only_on_path,
    started_commands,
    started_timeouts,
    tool_printing_bytes,
)
from gd_kit.executables import resolve_executable
from gitfixtures import commit_text, generated_root, init_repo
from refusal_support import name_too_long, raised_error

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "REPO_MODULE_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0


def _import_repo() -> ModuleType:
    """Import devcontainer_config.repo from inside a function body.

    Called by every test below instead of a module-level import, so a
    missing package fails only the test that calls this (pytest exit 1,
    reported FAILED) rather than failing collection for the whole file
    (pytest exit 2). See the module docstring for why this matters to the
    TDD RED gate.
    """
    return importlib.import_module("devcontainer_config.repo")


def _private_files_for_parametrize() -> tuple[str, ...]:
    """PRIVATE_FILES sourced from the real module, for parametrize decorators.

    Decorator arguments run at collection time (module import), so this
    cannot let a ModuleNotFoundError caused by devcontainer_config itself
    being absent propagate -- that would fail collection for the whole file
    exactly like a module-level import would. Only that specific case is
    swallowed: the except clause below re-raises unless the missing module
    name is devcontainer_config or devcontainer_config.repo, so a
    ModuleNotFoundError raised from code inside repo.py itself (a real bug,
    not the RED-gate's module-absent state) still surfaces instead of being
    absorbed here. On the narrow case it does catch, this falls back to a
    single placeholder case; the parametrized test body then calls
    `_import_repo` itself and fails for the real reason, module not found,
    instead of a parametrize-time collection error.

    Called exactly once, at collection time, to build the module-scope
    constant `_PARAMETRIZE_PRIVATE_FILES` below. That constant, not a fresh
    call to this function, is what the parametrize decorators consume and
    what `test_parametrize_source_is_the_real_module` compares against
    `repo.PRIVATE_FILES` read again at run time -- see the module docstring
    for why the constant has to be frozen for that comparison to be able to
    fail.
    """
    try:
        return tuple(_import_repo().PRIVATE_FILES)
    except ModuleNotFoundError as exc:
        if exc.name not in ("devcontainer_config", "devcontainer_config.repo"):
            raise
        return ("<devcontainer_config unavailable>",)


_PARAMETRIZE_PRIVATE_FILES: tuple[str, ...] = _private_files_for_parametrize()


def test_parametrize_source_is_the_real_module() -> None:
    repo = _import_repo()
    assert _PARAMETRIZE_PRIVATE_FILES == tuple(repo.PRIVATE_FILES)


_PRESENT_SELECTORS: dict[str, Callable[[tuple[str, ...]], tuple[str, ...]]] = {
    "all-present": lambda examples: examples,
    "some-present": lambda examples: examples[:1],
    "none-present": lambda examples: (),
}


@pytest.mark.parametrize("relative", _PARAMETRIZE_PRIVATE_FILES)
def test_example_for_appends_suffix(relative: str) -> None:
    repo = _import_repo()
    assert repo.example_for(relative) == f"{relative}.example"


@pytest.mark.parametrize("relative", _PARAMETRIZE_PRIVATE_FILES)
def test_private_paths_returns_absolute_path_per_entry(
    tmp_path: Path, relative: str
) -> None:
    repo = _import_repo()
    root = generated_root(tmp_path)

    paths = repo.private_paths(root)

    assert paths[relative] == root / relative
    assert paths[relative].is_absolute()


def test_private_paths_covers_every_private_file(tmp_path: Path) -> None:
    repo = _import_repo()
    root = generated_root(tmp_path)

    paths = repo.private_paths(root)

    assert set(paths) == set(repo.PRIVATE_FILES)


# The project name is pinned, not derived from the folder the checkout sits in (decision
# D16), so a container, a volume and a label are named the same on every machine
# whatever the folder is called.
PINNED_PROJECT_NAME = "general-dev"


def test_workspace_name_is_the_pinned_project_name_whatever_the_root_is_called(
    tmp_path: Path,
) -> None:
    repo = _import_repo()
    root = generated_root(tmp_path)

    assert repo.workspace_name(root) == PINNED_PROJECT_NAME
    assert repo.workspace_name(root) != root.name


def test_container_workspace_is_under_the_pinned_project_name(tmp_path: Path) -> None:
    repo = _import_repo()
    root = generated_root(tmp_path)

    assert repo.container_workspace(root) == f"/workspaces/{PINNED_PROJECT_NAME}"


def test_container_workspace_accepts_explicit_workspaces_root(tmp_path: Path) -> None:
    repo = _import_repo()
    root = generated_root(tmp_path)
    custom_root = f"/custom-{uuid.uuid4().hex}"

    assert (
        repo.container_workspace(root, custom_root)
        == f"{custom_root}/{PINNED_PROJECT_NAME}"
    )


def test_find_root_resolves_inside_a_worktree(tmp_path: Path) -> None:
    repo = _import_repo()
    primary = generated_root(tmp_path)
    init_repo(primary)
    commit_text(primary, "README.md", "seed\n", "seed")

    worktree = tmp_path / f"worktree-{uuid.uuid4().hex}"
    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(primary),
            "worktree",
            "add",
            str(worktree),
        ],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    nested = worktree / "nested"
    nested.mkdir()

    assert (worktree / ".git").is_file()
    assert repo.find_root(nested) == worktree.resolve()


def test_find_root_raises_when_git_is_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _import_repo()
    empty_path(monkeypatch, tmp_path)
    started = started_commands(monkeypatch)

    with pytest.raises(repo.RepoError, match="git is not installed") as raised:
        repo.find_root(tmp_path)

    assert "find_root needs the git binary" in str(raised.value)
    assert "none was found on PATH" in str(raised.value)
    assert started == []


def test_find_root_starts_the_git_it_found_on_path_by_its_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _import_repo()
    start = generated_root(tmp_path)
    top = generated_root(tmp_path)
    git = StandInTool(tmp_path, "git", Answer(stdout=f"{top}\n"))
    only_on_path(monkeypatch, git.directory)
    started = started_commands(monkeypatch)

    assert repo.find_root(start) == top

    arguments = ["-C", str(start), "rev-parse", "--show-toplevel"]
    assert started == [[str(git.path), *arguments]]
    assert git.calls == [arguments]


@pytest.mark.parametrize(
    "ending",
    [b"-\xff", b" ", b"\n", b"\t", b"\xc2\xa0"],
    ids=[
        "a-byte-no-encoding-maps",
        "a-space",
        "a-newline",
        "a-tab",
        "a-non-ascii-space",
    ],
)
def test_find_root_returns_exactly_the_bytes_git_printed_whatever_the_name_ends_in(
    ending: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path is the bytes the file system names it by, which are not always text of the
    encoding the locale names, and a name can end in white space. Git ends its answer
    with one newline and nothing else is removed, so `os.fsencode` of the result is the
    bytes git printed and no decode error is raised."""
    repo = _import_repo()
    start = generated_root(tmp_path)
    printed = os.fsencode(generated_root(tmp_path)) + ending
    git = tool_printing_bytes(tmp_path, "git", printed + b"\n")
    only_on_path(monkeypatch, git)

    top = repo.find_root(start)

    assert os.fsencode(top) == printed


@pytest.mark.parametrize(
    "ending",
    [" ", "\n", "\u00a0", "-\nname"],
    ids=[
        "ends-in-a-space",
        "ends-in-a-newline",
        "ends-in-a-non-ascii-space",
        "a-newline",
    ],
)
def test_find_root_of_a_real_checkout_named_with_white_space_is_exactly_that_directory(
    ending: str, tmp_path: Path
) -> None:
    repo = _import_repo()
    checkout = tmp_path / f"checkout-{uuid.uuid4().hex}{ending}"
    checkout.mkdir()
    init_repo(checkout)

    top = repo.find_root(checkout)

    assert os.fsencode(top) == os.fsencode(checkout.resolve())


def test_repo_slug_refuses_an_origin_of_bytes_no_encoding_maps_with_the_rule_for_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The URL of origin is text of printable ASCII. A byte that is not is read as the
    file system reads it, so the rule for origin refuses it with its own message, which
    shows no part of the URL, and not a decode error."""
    repo = _import_repo()
    root = generated_root(tmp_path)
    git = tool_printing_bytes(tmp_path, "git", b"https://host/org/repo-\xff.git\n")
    only_on_path(monkeypatch, git)

    with pytest.raises(repo.RepoError) as raised:
        repo.repo_slug(root)

    assert "not printable ASCII" in str(raised.value)
    assert "host/org" not in str(raised.value)


def test_find_root_raises_when_start_is_outside_any_repository(tmp_path: Path) -> None:
    repo = _import_repo()
    outside = generated_root(tmp_path)

    with pytest.raises(repo.RepoError, match=re.escape(str(outside))):
        repo.find_root(outside)


def _set_origin(root: Path, url: str) -> None:
    """Configure `root`'s `remote.origin.url` to `url`, the way `repo_slug` reads it."""
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "remote", "add", "origin", url],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )


@pytest.mark.parametrize(
    ("url", "expected_slug"),
    [
        pytest.param(
            "https://host/org/general-dev.git", "general-dev", id="https-with-dot-git"
        ),
        pytest.param(
            "https://host/org/general-dev", "general-dev", id="https-without-dot-git"
        ),
        pytest.param("git@host:org/general-dev.git", "general-dev", id="ssh-form"),
    ],
)
def test_repo_slug_derives_from_git_remote(
    tmp_path: Path, url: str, expected_slug: str
) -> None:
    """AC-FUNC-001 / AC-TEST-001: the same basename-plus-trimsuffix transform root.hcl
    applies."""
    repo = _import_repo()
    root = generated_root(tmp_path)
    init_repo(root)
    _set_origin(root, url)

    assert repo.repo_slug(root) == expected_slug


def test_repo_slug_raises_when_git_is_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-FUNC-003 / AC-TEST-002: the git binary is not on PATH."""
    repo = _import_repo()
    empty_path(monkeypatch, tmp_path)
    started = started_commands(monkeypatch)

    with pytest.raises(repo.RepoError, match="git is not installed") as raised:
        repo.repo_slug(tmp_path)

    assert "repo_slug needs the git binary" in str(raised.value)
    assert "none was found on PATH" in str(raised.value)
    assert started == []


def test_repo_slug_starts_the_git_it_found_on_path_by_its_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _import_repo()
    root = generated_root(tmp_path)
    git = StandInTool(
        tmp_path, "git", Answer(stdout="https://host/org/general-dev.git\n")
    )
    only_on_path(monkeypatch, git.directory)
    started = started_commands(monkeypatch)

    assert repo.repo_slug(root) == "general-dev"

    arguments = ["config", "--get", "remote.origin.url"]
    assert started == [[str(git.path), *arguments]]
    assert git.calls == [arguments]


@pytest.mark.parametrize("entry", RELATIVE_ENTRIES.values(), ids=list(RELATIVE_ENTRIES))
def test_repo_slug_does_not_run_a_git_the_checkout_carries(
    entry: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checkout is the working directory of the git it starts, and it can carry a
    `git` of its own that the empty entry, `.` and a relative directory of `PATH` would
    find from there."""
    repo = _import_repo()
    root = generated_root(tmp_path)
    carried, working = carried_by_working_directory(
        root, "git", Answer(stdout="https://host/org/from-the-checkout.git\n"), entry
    )
    trusted = StandInTool(
        tmp_path, "git", Answer(stdout="https://host/org/from-the-path.git\n")
    )
    monkeypatch.chdir(working)
    monkeypatch.setenv("PATH", f"{entry}:{trusted.directory}")

    assert repo.repo_slug(root) == "from-the-path"
    assert carried.calls == []


@pytest.mark.parametrize("entry", RELATIVE_ENTRIES.values(), ids=list(RELATIVE_ENTRIES))
def test_find_root_does_not_run_a_git_the_working_directory_carries(
    entry: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _import_repo()
    start = generated_root(tmp_path)
    top = generated_root(tmp_path)
    carried, working = carried_by_working_directory(
        tmp_path, "git", Answer(stdout="/from/the/working/directory\n"), entry
    )
    trusted = StandInTool(tmp_path, "git", Answer(stdout=f"{top}\n"))
    monkeypatch.chdir(working)
    monkeypatch.setenv("PATH", f"{entry}:{trusted.directory}")

    assert repo.find_root(start) == top
    assert carried.calls == []


def test_repo_slug_of_a_root_that_does_not_exist_raises_the_error_that_names_it(
    tmp_path: Path,
) -> None:
    """A directory that is not there is not a missing git: the error is the system's own
    for the directory, and it names the directory."""
    repo = _import_repo()
    missing = tmp_path / f"missing-{uuid.uuid4().hex}"

    with pytest.raises(FileNotFoundError) as raised:
        repo.repo_slug(missing)

    assert Path(raised.value.filename) == missing
    assert str(missing) in str(raised.value)
    assert "git is not installed" not in str(raised.value)


def test_repo_slug_raises_when_no_origin_is_configured(tmp_path: Path) -> None:
    """AC-FUNC-003 / AC-TEST-002: a repository with no remote.origin.url configured."""
    repo = _import_repo()
    root = generated_root(tmp_path)
    init_repo(root)

    with pytest.raises(repo.RepoError, match="no remote.origin.url is configured"):
        repo.repo_slug(root)


def test_repo_slug_raises_when_remote_url_has_no_final_path_segment(
    tmp_path: Path,
) -> None:
    """AC-FUNC-003 / AC-TEST-002: a configured URL that ends in a bare '/'."""
    repo = _import_repo()
    root = generated_root(tmp_path)
    init_repo(root)
    _set_origin(root, "https://host/org/")

    with pytest.raises(repo.RepoError, match="no final path segment"):
        repo.repo_slug(root)


def test_repo_slug_raises_when_remote_url_final_segment_is_only_dot_git(
    tmp_path: Path,
) -> None:
    """AC-FUNC-003 / AC-TEST-002: a configured URL whose final path segment is exactly
    '.git' must not silently collapse to an empty slug once the suffix is removed."""
    repo = _import_repo()
    root = generated_root(tmp_path)
    init_repo(root)
    _set_origin(root, "https://host/org/.git")

    with pytest.raises(repo.RepoError, match="no repository name"):
        repo.repo_slug(root)


def test_repo_slug_honors_git_remote_timeout_env_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-FUNC-004: `REPO_SLUG_GIT_TIMEOUT_SECONDS` is the deadline of the git it
    starts."""
    repo = _import_repo()
    root = generated_root(tmp_path)
    git = StandInTool(
        tmp_path, "git", Answer(stdout="https://host/org/general-dev.git\n")
    )
    only_on_path(monkeypatch, git.directory)
    monkeypatch.setenv(repo.GIT_REMOTE_TIMEOUT_ENV_VAR, "2.5")
    timeouts = started_timeouts(monkeypatch)

    assert repo.repo_slug(root) == "general-dev"
    assert timeouts == [2.5]


def test_repo_slug_raises_when_git_remote_timeout_env_var_is_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-FUNC-003 / AC-FUNC-004: an unparsable timeout env var raises `RepoError`, not
    `hostprobe.HostProbeError`, so no foreign exception type crosses the module
    boundary."""
    repo = _import_repo()
    root = generated_root(tmp_path)
    init_repo(root)
    monkeypatch.setenv(repo.GIT_REMOTE_TIMEOUT_ENV_VAR, "not-a-number")

    with pytest.raises(repo.RepoError, match=repo.GIT_REMOTE_TIMEOUT_ENV_VAR):
        repo.repo_slug(root)


def test_repo_slug_raises_when_git_config_read_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-FUNC-003 / AC-TEST-002: a git that gives no answer in time is a `RepoError`
    that names the deadline and the variable that sets it."""
    repo = _import_repo()
    root = generated_root(tmp_path)
    only_on_path(
        monkeypatch,
        never_answering_tool(tmp_path, "git", stand_in_lifetime_seconds()),
    )
    monkeypatch.setenv(repo.GIT_REMOTE_TIMEOUT_ENV_VAR, str(deadline_seconds()))

    with pytest.raises(repo.RepoError, match="did not answer within") as raised:
        repo.repo_slug(root)

    assert f"{deadline_seconds():g}s" in str(raised.value)
    assert repo.GIT_REMOTE_TIMEOUT_ENV_VAR in str(raised.value)


_WORK_UNIT_ID_PATTERN = re.compile(r"E\d+-F\d+-S\d+(-T\d+)?")


def _git_remote_timeout_comment_block() -> str:
    """The contiguous `#` comment run immediately preceding
    `GIT_REMOTE_TIMEOUT_ENV_VAR`'s assignment in `repo.py`'s own source.

    Isolating exactly this block, rather than scanning the whole module
    body, is what lets the assertions below fail specifically on this
    block's own drift instead of being satisfiable by unrelated comment
    text elsewhere in the file, such as `PRIVATE_FILES`'s own
    backlog-identifier comment, an established convention this task does
    not touch (out of scope, per this unit's Description).
    """
    repo = _import_repo()
    assert repo.__file__ is not None, "the repo module has no file to read"
    lines = Path(repo.__file__).read_text(encoding="utf-8").splitlines()

    assignment_needle = "GIT_REMOTE_TIMEOUT_ENV_VAR = "
    assignment_index = next(
        (
            index
            for index, line in enumerate(lines)
            if line.startswith(assignment_needle)
        ),
        None,
    )
    assert assignment_index is not None, (
        "repo.py no longer declares GIT_REMOTE_TIMEOUT_ENV_VAR at module scope."
    )

    comment_lines: list[str] = []
    index = assignment_index - 1
    while index >= 0 and lines[index].startswith("#"):
        comment_lines.insert(0, lines[index])
        index -= 1

    assert comment_lines, (
        "No comment block precedes GIT_REMOTE_TIMEOUT_ENV_VAR in repo.py."
    )
    return "\n".join(comment_lines)


def test_git_remote_timeout_comment_names_no_backlog_identifier() -> None:
    """The comment above `GIT_REMOTE_TIMEOUT_ENV_VAR` names no work-unit
    identifier and no stale claim about another module declaring a
    competing pair.

    Both assertions were observed to FAIL against older comment texts
    (`... E8-F1-S1-T6 is the tracked follow-up ...` and `... presently
    declares its own ...`), so restoring either makes this test fail again
    and these assertions are not tautological.
    """
    block = _git_remote_timeout_comment_block()

    match = _WORK_UNIT_ID_PATTERN.search(block)
    assert match is None, (
        f"GIT_REMOTE_TIMEOUT_ENV_VAR's comment names a work-unit identifier "
        f"({match.group(0)!r}); operator-facing comments describe the current "
        "state of the code, not the backlog task that produced it."
    )
    assert "presently declares its own" not in block, (
        "GIT_REMOTE_TIMEOUT_ENV_VAR's comment still claims another module "
        "declares its own timeout pair."
    )


@pytest.mark.parametrize("selector", list(_PRESENT_SELECTORS))
def test_missing_examples_reports_absent_examples(
    tmp_path: Path, selector: str
) -> None:
    repo = _import_repo()
    root = generated_root(tmp_path)
    examples = tuple(repo.example_for(p) for p in repo.PRIVATE_FILES)
    present = _PRESENT_SELECTORS[selector](examples)
    for example in present:
        example_path = root / example
        example_path.parent.mkdir(parents=True, exist_ok=True)
        example_path.write_text("seed\n", encoding="utf-8")

    expected = sorted(example for example in examples if example not in present)

    assert sorted(repo.missing_examples(root)) == expected


def test_missing_examples_raises_the_refusal_for_an_example_the_disk_refuses(
    tmp_path: Path,
) -> None:
    """An example the disk refuses to look up is not one that is absent, which is what
    this answered from Python 3.14, and `render` told the person to restore files."""
    repo = _import_repo()
    root = tmp_path / name_too_long(tmp_path)
    first = repo.example_for(repo.PRIVATE_FILES[0])

    error = raised_error(lambda: repo.missing_examples(root), OSError)

    assert error.errno == errno.ENAMETOOLONG
    assert str(root / first) in str(error)


def test_end_to_end_cycle_from_a_real_repository(tmp_path: Path) -> None:
    """AC-CYCLE-001: a real repo, a nested start point, and the whole chain."""
    repo = _import_repo()
    root = generated_root(tmp_path)
    init_repo(root)
    nested = root / "a" / "b" / "c"
    nested.mkdir(parents=True)

    discovered = repo.find_root(nested)

    assert discovered == root.resolve()

    paths = repo.private_paths(discovered)
    for relative in repo.PRIVATE_FILES:
        assert paths[relative] == discovered / relative

    assert repo.container_workspace(discovered) == f"/workspaces/{PINNED_PROJECT_NAME}"
    assert discovered.name == root.resolve().name
