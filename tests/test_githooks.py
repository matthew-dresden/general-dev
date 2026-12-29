"""Tests for gd_kit.githooks: hook content, installation and

push-range derivation (spec Section 4.5).

Every fixture repository here is a real, disposable git repository created
under `tmp_path` by shelling out to the actual `git` binary, using the
shared primitives in `tests/gitfixtures.py` (`generated_root`, `init_repo`,
`commit_text`), because `install_hooks` and
`ranges_from_push_refs` both need a real `.git` directory to write into or
ask git a real question of, not a mocked filesystem. `_set_remote_tracking_ref`
below is a local, minimal primitive that stays local rather than joining
`tests/gitfixtures.py`, because that file is outside this task's Changes
Manifest, the same discipline `tests/test_cli.py` documents for its own
local `_run_cli_with_stdin`.

The `gd_kit` import is deferred into `import_githooks`, called
from inside each test body, for the same reason every other test file in
this suite documents (see `tests/test_repo.py`'s module docstring in full):
the TDD RED gate stashes this unit's production-source files and re-runs a
single named test node, and a module-level
`from gd_kit.githooks import ...` would fail COLLECTION for the
whole file instead of failing the one test for the real reason. This helper
is defined locally, not added to `tests/gitfixtures.py`, because that file
is outside this task's Changes Manifest.

No sha literal here is ever a real, resolvable commit unless a test's own
docstring says otherwise: `_fake_sha` builds a 40-hex-character string from
`uuid.uuid4()` at run time, because `ranges_from_push_refs` only ever
formats these into a range string for the ordinary and multi-ref cases, it
never asks git to resolve them, so a synthetic value is a fair and dynamic
stand-in for one git would have supplied instead. The not-on-any-remote
cases are different: deriving the correct base needs a real merge-base
computed by git, so those tests build a real commit graph instead.
"""

from __future__ import annotations

import errno
import importlib
import os
import re
import stat
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gd_kit.executables import resolve_executable
from gitfixtures import commit_text, generated_root, init_repo
from refusal_support import name_too_long, raised_error, refused_link

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "GITHOOKS_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

_ZERO_SHA = "0" * 40

# The make target a consumer installs the hooks with. The kit names none, so every call
# here passes one.
_INSTALL_TARGET = "hooks-install"

# The marker line the kit writes into a hook, and the marker line an earlier hook writer
# of this repository put in hooks that may still be on disk. The kit does not know the
# second: a caller that has such hooks to upgrade passes it, and the cases that need it
# import it from here.
CURRENT_MARKER = "# Written by gd_kit.githooks; do not hand-edit."
EARLIER_MARKER = "# Written by devcontainer_config.githooks; do not hand-edit."


def import_githooks() -> ModuleType:
    """Import gd_kit.githooks from inside a function body.

    See the module docstring for why this is not a module-level import.
    """
    return importlib.import_module("gd_kit.githooks")


def _fake_sha() -> str:
    """A 40-hex-character string shaped like a git object id, never a real one."""
    return (uuid.uuid4().hex + uuid.uuid4().hex)[:40]


def _push_ref_line(
    local_ref: str, local_sha: str, remote_ref: str, remote_sha: str
) -> str:
    """One line in git's pre-push hook stdin shape."""
    return f"{local_ref} {local_sha} {remote_ref} {remote_sha}"


def _empty_tree_object_id_for_test(root: Path) -> str:
    """The empty-tree object id under `root`, derived independently of production code.

    Runs `git hash-object -t tree --stdin` directly rather than calling
    `gd_kit.gitcmd.empty_tree_object_id` or any githooks
    helper, so a wrong value returned by the function under test could not
    also make its own expectation wrong.
    """
    completed = subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "hash-object",
            "-t",
            "tree",
            "--stdin",
        ],
        input=b"",
        capture_output=True,
        check=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    return completed.stdout.decode("utf-8").strip()


def _set_remote_tracking_ref(root: Path, ref: str, commit: str) -> None:
    """Point `refs/remotes/<ref>` at `commit`, as `git fetch` would after a prior push.

    Building a real remote (a bare repository plus an actual `git push`)
    would prove nothing `git update-ref` does not already prove here: what
    `ranges_from_push_refs` reads is the local remote-tracking ref, not the
    remote itself, so writing that ref directly is the minimal real
    fixture, not a mock.
    """
    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "update-ref",
            f"refs/remotes/{ref}",
            commit,
        ],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )


# ---------------------------------------------------------------------------
# hook_body (AC-FUNC-001 / AC-TEST-001)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "hook_name,exec_target",
    [
        pytest.param("pre-commit", "hooks-run", id="pre-commit"),
        pytest.param("pre-push", "hooks-run-push", id="pre-push"),
    ],
)
def test_hook_body_execs_its_target_and_names_the_module(
    hook_name: str, exec_target: str
) -> None:
    """AC-FUNC-001 / AC-TEST-001: each hook execs its own target, carries the authorship
    marker."""
    githooks = import_githooks()

    body = githooks.hook_body(hook_name, install_target=_INSTALL_TARGET)

    assert body.startswith("#!/usr/bin/env sh\n")
    assert f"exec make {exec_target}\n" in body
    assert "# Written by gd_kit.githooks; do not hand-edit.\n" in body


def test_hook_body_shares_one_template_between_both_hooks() -> None:
    """AC-FUNC-001: both bodies share the same shebang and authorship marker line."""
    githooks = import_githooks()

    pre_commit = githooks.hook_body("pre-commit", install_target=_INSTALL_TARGET)
    pre_push = githooks.hook_body("pre-push", install_target=_INSTALL_TARGET)

    pre_commit_lines = pre_commit.splitlines()
    pre_push_lines = pre_push.splitlines()
    assert len(pre_commit_lines) == len(pre_push_lines)
    assert pre_commit_lines[0] == pre_push_lines[0]  # shebang
    assert pre_commit_lines[1] == pre_push_lines[1]  # authorship marker
    assert pre_commit_lines[-1] != pre_push_lines[-1]  # differing exec target


def test_hook_body_rejects_an_unknown_hook_name() -> None:
    """Error Handling Contract: an unrecognized hook name is refused, not silently
    rendered."""
    githooks = import_githooks()

    with pytest.raises(githooks.GitHooksError, match="unknown hook name"):
        githooks.hook_body("post-checkout", install_target=_INSTALL_TARGET)


# ---------------------------------------------------------------------------
# install_hooks / hooks_status (AC-FUNC-002 / AC-FUNC-003 / AC-TEST-002)
# ---------------------------------------------------------------------------


def test_install_hooks_writes_both_hooks_executable(tmp_path: Path) -> None:
    """AC-FUNC-002 / AC-TEST-002: both hooks are written, executable, matching
    hook_body."""
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)

    written = githooks.install_hooks(root, install_target=_INSTALL_TARGET)

    assert len(written) == len(githooks.HOOK_NAMES)
    for hook_name in githooks.HOOK_NAMES:
        path = root / ".git" / "hooks" / hook_name
        assert path.is_file()
        assert path.stat().st_mode & stat.S_IXUSR
        assert path.read_text(encoding="utf-8") == githooks.hook_body(
            hook_name, install_target=_INSTALL_TARGET
        )


def test_install_hooks_twice_leaves_byte_identical_content(tmp_path: Path) -> None:
    """AC-FUNC-002 / AC-TEST-002: a second install is idempotent."""
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)

    githooks.install_hooks(root, install_target=_INSTALL_TARGET)
    first = {
        hook_name: (root / ".git" / "hooks" / hook_name).read_bytes()
        for hook_name in githooks.HOOK_NAMES
    }
    githooks.install_hooks(root, install_target=_INSTALL_TARGET)
    second = {
        hook_name: (root / ".git" / "hooks" / hook_name).read_bytes()
        for hook_name in githooks.HOOK_NAMES
    }

    assert first == second


def test_hooks_status_reports_match_after_install(tmp_path: Path) -> None:
    """AC-FUNC-003 / AC-TEST-002: hooks_status reports every hook matching right after
    install."""
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)

    githooks.install_hooks(root, install_target=_INSTALL_TARGET)
    status = githooks.hooks_status(root, install_target=_INSTALL_TARGET)

    assert status == {hook_name: True for hook_name in githooks.HOOK_NAMES}


def test_hooks_status_reports_drift_after_the_file_is_edited(tmp_path: Path) -> None:
    """AC-FUNC-003 / AC-TEST-002: an edited hook is reported as drifted, and is not
    rewritten."""
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    githooks.install_hooks(root, install_target=_INSTALL_TARGET)
    edited_path = root / ".git" / "hooks" / "pre-commit"
    edited_content = (
        edited_path.read_text(encoding="utf-8") + "# a developer's own line\n"
    )
    edited_path.write_text(edited_content, encoding="utf-8")

    status = githooks.hooks_status(root, install_target=_INSTALL_TARGET)

    assert status["pre-commit"] is False
    assert status["pre-push"] is True
    assert edited_path.read_text(encoding="utf-8") == edited_content


def test_hooks_status_reports_missing_hooks_as_not_matching(tmp_path: Path) -> None:
    """AC-FUNC-003: a hook that was never installed counts as not matching, not an
    error."""
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)

    status = githooks.hooks_status(root, install_target=_INSTALL_TARGET)

    assert status == {hook_name: False for hook_name in githooks.HOOK_NAMES}


def test_install_hooks_errors_on_a_non_utf8_existing_hook(tmp_path: Path) -> None:
    """Error Handling Contract: a non-UTF-8 existing hook is refused, not an unhandled
    traceback."""
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    hooks_dir = root / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / "pre-commit").write_bytes(b"#!/usr/bin/env sh\n# \xff\xfe not utf-8\n")

    with pytest.raises(githooks.GitHooksError) as exc_info:
        githooks.install_hooks(root, install_target=_INSTALL_TARGET)

    message = str(exc_info.value)
    assert message.startswith("ERROR:")
    assert "not valid UTF-8" in message
    assert "hooks-install" in message


def test_hooks_status_errors_on_a_non_utf8_existing_hook(tmp_path: Path) -> None:
    """Error Handling Contract: hooks_status refuses a non-UTF-8 hook rather than
    crashing."""
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    hooks_dir = root / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / "pre-push").write_bytes(b"#!/usr/bin/env sh\n# \xff\xfe not utf-8\n")

    with pytest.raises(githooks.GitHooksError) as exc_info:
        githooks.hooks_status(root, install_target=_INSTALL_TARGET)

    message = str(exc_info.value)
    assert message.startswith("ERROR:")
    assert "not valid UTF-8" in message
    assert "check again" in message


def test_hooks_status_names_a_hook_the_disk_refuses_to_look_up_instead_of_drift(
    tmp_path: Path,
) -> None:
    """A hook that cannot be looked up is not a missing one: reading it as missing
    reported drift and exit 1, where a command that could not run is exit 2 with the
    reason. The refusal is the same on every Python."""
    githooks = import_githooks()
    root = tmp_path / name_too_long(tmp_path)

    error = raised_error(
        lambda: githooks.hooks_status(root, install_target=_INSTALL_TARGET),
        githooks.GitHooksError,
    )

    message = str(error)
    assert message.startswith("ERROR:")
    assert str(root / ".git" / "hooks" / "pre-commit") in message
    assert os.strerror(errno.ENAMETOOLONG) in message
    assert "searched" not in message, "a name that is too long is not a mode"
    assert "Shorten the names in the path, then check again." in message


def test_install_hooks_names_a_hook_folder_the_disk_refuses_before_writing_anything(
    tmp_path: Path,
) -> None:
    """Whether a hook of a developer's own stands at a hook's path is not known when the
    disk refuses to look it up, a link into a name that is too long, so none is written
    over it: the refusal is named as the look-up, which from Python 3.14 was read as an
    absent hook and then failed as a write."""
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    hooks_dir = root / ".git" / "hooks"
    first, *others = githooks.HOOK_NAMES
    refused_hook = refused_link(hooks_dir / first)

    error = raised_error(
        lambda: githooks.install_hooks(root, install_target=_INSTALL_TARGET),
        githooks.GitHooksError,
    )

    message = str(error)
    assert str(refused_hook) in message
    assert os.strerror(errno.ENAMETOOLONG) in message
    assert message.startswith("ERROR: cannot look up ")
    assert (
        f"Shorten the names in the path, then re-run 'make {_INSTALL_TARGET}'."
        in message
    )
    assert [name for name in others if (hooks_dir / name).exists()] == []


# ---------------------------------------------------------------------------
# ranges_from_push_refs (AC-FUNC-005 / AC-FUNC-006 / AC-TEST-003)
# ---------------------------------------------------------------------------

# Each case is a callable rather than a plain data tuple: the expected
# ranges for the new-branch cases depend on values only known at test run
# time (a fresh `_fake_sha()` per case, and this repository's own
# empty-tree object id), so the case builds both the stdin text and the
# expected ranges together, given the two things every case might need.
_RangeCaseBuilder = Callable[[Callable[[], str], str], tuple[str, tuple[str, ...]]]


def _ordinary_update_case(
    fake_sha: Callable[[], str], empty_tree: str
) -> tuple[str, tuple[str, ...]]:
    """An ordinary ref update yields '<remote sha>..<local sha>'."""
    local_sha = fake_sha()
    remote_sha = fake_sha()
    stdin_text = _push_ref_line(
        "refs/heads/feature", local_sha, "refs/heads/feature", remote_sha
    )
    return stdin_text, (f"{remote_sha}..{local_sha}",)


def _new_branch_no_remote_known_case(
    fake_sha: Callable[[], str], empty_tree: str
) -> tuple[str, tuple[str, ...]]:
    """A new branch, all-zero remote id, no known remote ref, yields the empty-tree
    form."""
    local_sha = fake_sha()
    stdin_text = _push_ref_line(
        "refs/heads/new-branch", local_sha, "refs/heads/new-branch", _ZERO_SHA
    )
    return stdin_text, (f"{empty_tree}..{local_sha}",)


def _delete_case(
    fake_sha: Callable[[], str], empty_tree: str
) -> tuple[str, tuple[str, ...]]:
    """A deleted ref (all-zero local id) contributes no range."""
    stdin_text = _push_ref_line(
        "refs/heads/deleted", _ZERO_SHA, "refs/heads/deleted", fake_sha()
    )
    return stdin_text, ()


def _multi_ref_case(
    fake_sha: Callable[[], str], empty_tree: str
) -> tuple[str, tuple[str, ...]]:
    """Several refs in one push yield one range each, in git's order, deletes
    contributing none."""
    ordinary_local = fake_sha()
    ordinary_remote = fake_sha()
    new_branch_local = fake_sha()
    stdin_text = "\n".join(
        [
            _push_ref_line(
                "refs/heads/a", ordinary_local, "refs/heads/a", ordinary_remote
            ),
            _push_ref_line("refs/heads/b", new_branch_local, "refs/heads/b", _ZERO_SHA),
            _push_ref_line("refs/heads/c", _ZERO_SHA, "refs/heads/c", fake_sha()),
        ]
    )
    return stdin_text, (
        f"{ordinary_remote}..{ordinary_local}",
        f"{empty_tree}..{new_branch_local}",
    )


def _two_new_branches_share_one_base_case(
    fake_sha: Callable[[], str], empty_tree: str
) -> tuple[str, tuple[str, ...]]:
    """Two all-zero-remote refs in one push both resolve to the same base."""
    first_local = fake_sha()
    second_local = fake_sha()
    stdin_text = "\n".join(
        [
            _push_ref_line("refs/heads/a", first_local, "refs/heads/a", _ZERO_SHA),
            _push_ref_line("refs/heads/b", second_local, "refs/heads/b", _ZERO_SHA),
        ]
    )
    return stdin_text, (
        f"{empty_tree}..{first_local}",
        f"{empty_tree}..{second_local}",
    )


def _blank_lines_ignored_case(
    fake_sha: Callable[[], str], empty_tree: str
) -> tuple[str, tuple[str, ...]]:
    """ranges_from_push_refs tolerates the trailing blank line git's own stdin
    carries."""
    local_sha = fake_sha()
    remote_sha = fake_sha()
    stdin_text = (
        _push_ref_line(
            "refs/heads/feature", local_sha, "refs/heads/feature", remote_sha
        )
        + "\n\n"
    )
    return stdin_text, (f"{remote_sha}..{local_sha}",)


@pytest.mark.parametrize(
    "build_case",
    [
        pytest.param(_ordinary_update_case, id="ordinary_update"),
        pytest.param(_new_branch_no_remote_known_case, id="new_branch_no_remote_known"),
        pytest.param(_delete_case, id="delete"),
        pytest.param(_multi_ref_case, id="multi_ref"),
        pytest.param(
            _two_new_branches_share_one_base_case, id="two_new_branches_share_one_base"
        ),
        pytest.param(_blank_lines_ignored_case, id="blank_lines_ignored"),
    ],
)
def test_ranges_from_push_refs_derives_expected_ranges(
    tmp_path: Path, build_case: _RangeCaseBuilder
) -> None:
    """AC-FUNC-005 / AC-FUNC-006 / AC-TEST-003: every push-ref case yields the expected
    ranges.

    The empty-tree base every new-branch case needs is derived
    independently by `_empty_tree_object_id_for_test`, a direct `git
    hash-object` call, never by calling `ranges_from_push_refs` or any
    production helper for it, so a wrong production value could not also
    make its own expectation wrong. None of these repositories has a
    remote-tracking ref, so every all-zero-remote case here falls back to
    the empty-tree form; `test_new_branch_forked_from_existing_history_...`
    below covers the case where a remote-tracking ref is known.
    """
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    empty_tree = _empty_tree_object_id_for_test(root)

    stdin_text, expected_ranges = build_case(_fake_sha, empty_tree)
    ranges = githooks.ranges_from_push_refs(stdin_text, root)

    assert ranges == expected_ranges


def test_new_branch_forked_from_existing_history_excludes_already_pushed_commits(
    tmp_path: Path,
) -> None:
    """AC-FUNC-005: the not-on-any-remote form excludes history a remote-tracking ref
    already has.

    Reproduces the defect a prior version of this function had: it must
    not fall back to "every commit reachable from the local tip" for an
    all-zero remote object id when this repository already knows a
    remote-tracking ref that shares ancestry with the local tip. A base
    commit is committed and pointed at by a simulated `refs/remotes/origin/main`
    (as a prior push would have left it); the branch now being pushed for
    the first time is that same base plus one new commit. The derived
    range must scan only the new commit, not the shared base.
    """
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    base_commit = commit_text(root, "README.md", "base\n", "already-pushed base commit")
    _set_remote_tracking_ref(root, "origin/main", base_commit)
    local_tip = commit_text(
        root, "src/new_feature.py", "print('new')\n", "new local-only commit"
    )
    stdin_text = _push_ref_line(
        "refs/heads/feature", local_tip, "refs/heads/feature", _ZERO_SHA
    )

    ranges = githooks.ranges_from_push_refs(stdin_text, root)

    assert ranges == (f"{base_commit}..{local_tip}",)


def test_new_branch_sharing_no_history_with_any_remote_yields_the_empty_tree_form(
    tmp_path: Path,
) -> None:
    """AC-FUNC-005: a remote-tracking ref with no shared ancestry falls back to the
    empty-tree form.

    `git merge-base` itself exits 1 with no stderr when the named commits
    share no common ancestor at all -- a valid result, not a git failure --
    and `ranges_from_push_refs` must treat that the same as "no
    remote-tracking ref known": nothing is provably already pushed, so the
    whole local history is scanned rather than silently narrowed. The
    unrelated history is a second root commit on an orphan branch of the
    same repository (`git checkout --orphan`), the minimal real fixture for
    "shares no ancestor with the current branch at all."
    """
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    local_tip = commit_text(
        root, "src/feature.py", "print('a')\n", "root commit, no shared history"
    )
    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "checkout",
            "--orphan",
            "unrelated",
        ],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    unrelated_commit = commit_text(
        root, "other.py", "print('b')\n", "unrelated orphan root commit"
    )
    _set_remote_tracking_ref(root, "origin/main", unrelated_commit)
    empty_tree = _empty_tree_object_id_for_test(root)
    stdin_text = _push_ref_line(
        "refs/heads/feature", local_tip, "refs/heads/feature", _ZERO_SHA
    )

    ranges = githooks.ranges_from_push_refs(stdin_text, root)

    assert ranges == (f"{empty_tree}..{local_tip}",)


def test_not_on_any_remote_base_raises_when_git_is_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Error Handling Contract: no git on PATH is refused while deriving the merge-base.

    `remote_ids` is fetched first, while git is still on PATH, so this
    exercises `_not_on_any_remote_base`'s own `FileNotFoundError` handling
    around the `git merge-base` call specifically, not the earlier
    `_remote_tracking_object_ids` lookup.
    """
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    local_tip = commit_text(root, "README.md", "base\n", "root commit")
    _set_remote_tracking_ref(root, "origin/main", local_tip)
    remote_ids = githooks._remote_tracking_object_ids(root)
    monkeypatch.setenv("PATH", "")

    with pytest.raises(githooks.GitHooksError, match="git is not installed"):
        githooks._not_on_any_remote_base(root, local_tip, remote_ids)


def test_not_on_any_remote_base_raises_when_merge_base_reports_a_real_failure(
    tmp_path: Path,
) -> None:
    """Error Handling Contract: a genuine git merge-base failure is refused, naming it.

    A well-formed but unresolvable object id makes `git merge-base` exit
    non-zero with real stderr ("Not a valid commit name"), the case
    `_not_on_any_remote_base` must distinguish from the "no common
    ancestor" exit code 1 with no stderr, which is not an error.
    """
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    local_tip = commit_text(root, "README.md", "base\n", "root commit")
    unresolvable_remote_id = _fake_sha()

    with pytest.raises(githooks.GitHooksError) as exc_info:
        githooks._not_on_any_remote_base(root, local_tip, (unresolvable_remote_id,))

    message = str(exc_info.value)
    assert message.startswith("ERROR:")
    assert "not-on-any-remote base" in message


# ---------------------------------------------------------------------------
# Error Handling Contract (AC-TEST-004)
# ---------------------------------------------------------------------------


def test_install_hooks_errors_when_the_hooks_directory_cannot_be_created(
    tmp_path: Path,
) -> None:
    """Error Handling Contract: .git/hooks absent and not creatable, ERROR with a
    remedy.

    `git init` pre-creates `.git/hooks` with its own sample scripts, so this
    removes that directory first and then makes `.git` itself unwritable,
    which is what actually forces `hooks_dir.mkdir` to fail: chmoding
    `.git/hooks` alone would not, because writing new files into an
    already-existing, normally-permissioned directory needs no permission
    on its parent.
    """
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    git_dir = root / ".git"
    hooks_dir = git_dir / "hooks"
    for sample in hooks_dir.iterdir():
        sample.unlink()
    hooks_dir.rmdir()
    git_dir.chmod(0o500)

    try:
        with pytest.raises(githooks.GitHooksError) as exc_info:
            githooks.install_hooks(root, install_target=_INSTALL_TARGET)
        message = str(exc_info.value)
        assert message.startswith("ERROR:")
        assert "writable" in message.lower()
    finally:
        git_dir.chmod(0o700)


def test_install_hooks_errors_when_writing_a_stale_authored_hook_fails(
    tmp_path: Path,
) -> None:
    """Error Handling Contract: a write failure on a stale, self-authored hook is
    refused too.

    Unlike the foreign-hook case, a hook that already carries this module's
    authorship marker but has drifted is allowed to be rewritten; this
    proves that path also converts an OS failure into a `GitHooksError`
    rather than letting a bare `OSError` escape.
    """
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    hooks_dir = root / ".git" / "hooks"
    stale_hook = hooks_dir / "pre-commit"
    stale_hook.write_text(
        githooks.hook_body("pre-commit", install_target=_INSTALL_TARGET) + "# stale\n",
        encoding="utf-8",
    )
    hooks_dir.chmod(0o500)

    try:
        with pytest.raises(githooks.GitHooksError) as exc_info:
            githooks.install_hooks(root, install_target=_INSTALL_TARGET)
        message = str(exc_info.value)
        assert message.startswith("ERROR:")
        assert "writable" in message.lower()
    finally:
        hooks_dir.chmod(0o700)


def test_install_hooks_refuses_a_hook_it_did_not_write(tmp_path: Path) -> None:
    """Error Handling Contract: a foreign hook is refused, naming the path and a
    remedy."""
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    hooks_dir = root / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    foreign_hook = hooks_dir / "pre-commit"
    foreign_hook.write_text(
        "#!/usr/bin/env sh\necho a developer's own hook\n", encoding="utf-8"
    )

    with pytest.raises(githooks.GitHooksError) as exc_info:
        githooks.install_hooks(root, install_target=_INSTALL_TARGET)

    message = str(exc_info.value)
    assert message.startswith("ERROR:")
    assert "pre-commit" in message
    assert "not written by gd_kit.githooks" in message
    assert "re-run" in message.lower()


@pytest.mark.parametrize(
    ("marker", "earlier_markers"),
    [
        pytest.param(CURRENT_MARKER, (), id="the-marker-the-kit-writes"),
        pytest.param(
            EARLIER_MARKER, (EARLIER_MARKER,), id="an-earlier-marker-the-caller-gives"
        ),
    ],
)
def test_a_hook_carrying_a_known_marker_is_recognized_and_rewritten(
    tmp_path: Path, marker: str, earlier_markers: tuple[str, ...]
) -> None:
    """The marker the kit writes, and each earlier marker the caller gives, are the only
    authors install recognizes.

    An earlier marker is the line a previous release wrote, so a hook it left behind is
    upgraded when the caller names that line; a stale hook with the current marker is
    rewritten.
    """
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    hooks_dir = root / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    earlier = hooks_dir / "pre-commit"
    earlier.write_text(
        githooks.hook_body("pre-commit", install_target=_INSTALL_TARGET).replace(
            CURRENT_MARKER, marker
        )
        + "# stale\n",
        encoding="utf-8",
    )

    written = githooks.install_hooks(
        root, install_target=_INSTALL_TARGET, earlier_markers=earlier_markers
    )

    assert earlier in written
    assert earlier.read_text(encoding="utf-8") == githooks.hook_body(
        "pre-commit", install_target=_INSTALL_TARGET
    )


def test_the_marker_a_new_hook_carries_is_the_current_one() -> None:
    githooks = import_githooks()

    assert (
        CURRENT_MARKER
        in githooks.hook_body("pre-commit", install_target=_INSTALL_TARGET).splitlines()
    )


@pytest.mark.parametrize(
    "marker_line",
    [
        pytest.param("# Written by hand; do not hand-edit.", id="not-a-module-name"),
        pytest.param("# Written by gd_kit.githooks", id="no-suffix"),
        pytest.param("# written by gd_kit.githooks; do not hand-edit.", id="lowercase"),
        pytest.param(
            "echo Written by gd_kit.githooks; do not hand-edit.", id="not-a-comment"
        ),
        pytest.param(
            "# Written by acme.hookmgr; do not hand-edit.", id="another-tools-marker"
        ),
        pytest.param(
            "# Written by an_earlier.githooks; do not hand-edit.", id="unknown-module"
        ),
        pytest.param(
            "    # Written by gd_kit.githooks; do not hand-edit.", id="indented"
        ),
        pytest.param(
            "\t# Written by gd_kit.githooks; do not hand-edit.", id="tab-indented"
        ),
        pytest.param(
            "# Written by gd_kit.githooks; do not hand-edit. Extra.", id="trailing-text"
        ),
        pytest.param(
            "# Written by gd_kit.githooks; do not hand-edit. ", id="trailing-space"
        ),
    ],
)
def test_a_hook_that_merely_resembles_the_marker_is_still_a_developers_own(
    tmp_path: Path, marker_line: str
) -> None:
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)
    hooks_dir = root / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / "pre-commit").write_text(
        f"#!/usr/bin/env sh\n{marker_line}\nexec make hooks-run\n", encoding="utf-8"
    )

    with pytest.raises(githooks.GitHooksError, match="not written by gd_kit.githooks"):
        githooks.install_hooks(root, install_target=_INSTALL_TARGET)


def test_each_hook_ends_by_exec_of_its_make_target_so_a_repo_needs_only_them() -> None:
    githooks = import_githooks()

    for hook_name, target in (
        ("pre-commit", "hooks-run"),
        ("pre-push", "hooks-run-push"),
    ):
        assert (
            githooks.hook_body(hook_name, install_target=_INSTALL_TARGET).splitlines()[
                -1
            ]
            == f"exec make {target}"
        )


def test_ranges_from_push_refs_errors_on_a_malformed_line(tmp_path: Path) -> None:
    """Error Handling Contract: a stdin line missing a field is refused, not silently
    parsed."""
    githooks = import_githooks()
    root = generated_root(tmp_path)
    init_repo(root)

    with pytest.raises(githooks.GitHooksError) as exc_info:
        githooks.ranges_from_push_refs("refs/heads/feature only-two-fields", root)

    message = str(exc_info.value)
    assert message.startswith("ERROR:")
    assert "malformed" in message.lower()
    assert "report this as a bug" in message.lower()


# ---------------------------------------------------------------------------
# Makefile wiring (AC-FUNC-004 / AC-FUNC-007 / AC-TEST-005)
# ---------------------------------------------------------------------------


def _makefile_text() -> str:
    """The repository root `Makefile`, read fresh for every call."""
    root = find_root(Path(__file__).resolve().parent)
    return (root / "Makefile").read_text(encoding="utf-8")


def _recipe_body(makefile_text: str, target: str) -> str:
    """The recipe lines (tab-indented) that follow `target:`'s header line."""
    match = re.search(
        rf"^{re.escape(target)}:.*\n((?:\t.*\n?)*)", makefile_text, re.MULTILINE
    )
    assert match is not None, f"no {target} target found in Makefile"
    return match.group(1)


def test_hooks_install_recipe_has_no_hook_body_text_of_its_own() -> None:
    """AC-FUNC-007 / AC-TEST-005: hooks-install delegates, it does not write hook text
    itself."""
    recipe = _recipe_body(_makefile_text(), "hooks-install")

    assert "#!/usr/bin/env sh" not in recipe
    assert "exec make hooks-run" not in recipe
    assert "python3 -m gd_kit.githooks install" in recipe
    assert "--install-target $(HOOKS_INSTALL_TARGET)" in recipe


def test_hooks_run_push_target_runs_the_full_ci_set_in_order() -> None:
    """AC-FUNC-004 / AC-TEST-005: hooks-run-push mirrors the CI set, in order.

    The pre-push hook's body is unchanged -- gd_kit.githooks
    renders `exec make hooks-run-push` -- so this target is the one place
    the CI set is mirrored for a push: lint (the hook's prerequisite), then
    devcontainer_config.cli hooks-pre-push's range scan, then `make test`,
    then `make coverage`. Order is part of the contract: a lint or scan
    failure must stop the push before the slower pytest runs, and coverage
    must never run behind a test step that already failed. stdin is part of
    it too: git's pre-push ref list reaches the range scan unredirected,
    and the two make invocations after it take < /dev/null so no pytest run
    can consume git's stdin.
    """
    makefile_text = _makefile_text()

    match = re.search(r"^hooks-run-push:(.*)$", makefile_text, re.MULTILINE)
    assert match is not None, "no hooks-run-push target found in Makefile"
    assert "lint" in match.group(1).split()

    recipe = _recipe_body(makefile_text, "hooks-run-push")
    scan_index = recipe.index("hooks-pre-push")
    test_index = recipe.index("--no-print-directory test")
    coverage_index = recipe.index("--no-print-directory coverage")
    assert scan_index < test_index < coverage_index, (
        "hooks-run-push must run the range scan, then test, then coverage; recipe was: "
        f"{recipe!r}"
    )
    assert "< /dev/null" not in recipe[:scan_index], (
        "the range scan's recipe line must stay unredirected: git's pre-push "
        "stdin flows to hooks-pre-push, the one reader"
    )
    assert recipe.count("< /dev/null") == 2, (
        "both make invocations after the range scan must close stdin so "
        "neither pytest run can consume git's ref list"
    )


def test_hooks_run_push_target_is_phony() -> None:
    """hooks-run-push is declared .PHONY, the same as every other command target."""
    match = re.search(
        r"^\.PHONY:(.*?)(?=^\S|\Z)", _makefile_text(), re.MULTILINE | re.DOTALL
    )
    assert match is not None, "no .PHONY declaration found in Makefile"
    phony_targets = set(match.group(1).replace("\\\n", " ").split())
    assert "hooks-run-push" in phony_targets
