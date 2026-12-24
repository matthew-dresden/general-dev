"""The resolver of a pinned tool ref, run against real bare repositories as origin.

A profile may pin the tooling a container is built from to a git ref, and
`tool_ref.resolve` turns the ref into a commit on origin, checks that the commit is no
older than the oldest release this tool builds from (release 2.0.0), and exports the
commit's `.devcontainer/` folder into a cache folder named for the commit. Every case
here makes origin a real bare repository under `tmp_path` and runs real git against it
(`tests/tool_ref_support.py`), so what is asserted is what git answered.

A stand-in for git appears in a few cases, each for a failure that git cannot be made to
produce on purpose, and the case says so.
"""

from __future__ import annotations

import dataclasses
import errno
import inspect
import os
import shlex
import shutil
import stat
import subprocess
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

import pytest
from gd_kit.runner import Runner, subprocess_runner
from gitfixtures import generated_root
from origin_password_cases import PASSWORD_REFUSAL, PORT_REFUSAL, UNUSABLE_REFUSAL
from refusal_support import (
    NEEDS_A_PERMISSION_REFUSAL,
    raised_error,
    refused,
    refused_link,
)
from tool_ref_support import (
    CONFIG,
    CONFIG_FILES,
    EXECUTABLE,
    FLOOR,
    RELEASE,
    RELEASE_PREFIX,
    Origin,
    RecordingRunner,
    Resolved,
    archived,
    command_timeout,
    exported,
    git,
    secret_text,
    seeded_origin,
    subcommand,
    tool_ref_module,
    unused_port,
)

DEV_HINT = (
    f"A profile pins a release tag such as {FLOOR}. To build from a branch or a commit "
    "while developing the tooling:  the same command with DEV=1"
)
EXPORT_RULE = (
    "An export holds regular files under .devcontainer/ only, so that no path leads "
    "out of the folder that is built."
)
NO_FOLDER_RULE = (
    "The build reads its configuration from .devcontainer/, so a ref without it cannot "
    "be built."
)
ORIGIN_REMEDY = "Check the network and this machine's git credentials for origin."
CACHE_REMEDY = "\nSet TOOL_CACHE_DIR to a folder this user can read and write."
EMPTY_ORIGIN = (
    "ERROR: the URL of origin is empty\n"
    "This checkout needs an origin remote:  git remote add origin <url>"
)
OLDER_REMEDY = f"Pin {FLOOR} or a later release."

# The releases the floor is judged against. The case that spells them is the one place a
# test says which release is the floor and which are before it.
_RELEASE_1_0_0 = "devcontainer--v1.0.0"
_RELEASE_1_0_1 = "devcontainer--v1.0.1"
_RELEASE_2_0_0 = "devcontainer--v2.0.0"


def resolve(
    url: str,
    ref: str,
    cache: Path,
    *,
    dev: bool = False,
    runner: Runner = subprocess_runner,
) -> Resolved:
    """`tool_ref.resolve` of `ref` against the origin at `url`."""
    resolution: Resolved = tool_ref_module().resolve(
        ref, origin=url, cache_dir=cache, dev=dev, runner=runner
    )
    return resolution


def refusal(attempt: Callable[[], object]) -> str:
    """The message of the `ToolRefError` the attempt raises; the case fails when it
    raises none."""
    with pytest.raises(tool_ref_module().ToolRefError) as raised:
        attempt()
    return str(raised.value)


def not_on_origin(ref: str, url: str) -> str:
    return (
        f"ERROR: tool_ref '{ref}' is not on origin ({url})\n"
        "It is neither a tag nor a branch there. Check the spelling, or push it.\n"
        "List what origin has:  git ls-remote --tags origin"
    )


def commit_not_on_origin(commit: str, url: str) -> str:
    return (
        f"ERROR: tool_ref '{commit[:12]}' is not on origin ({url})\n"
        "No branch or tag there reaches that commit. Check the id, or push the branch "
        "that holds it.\n"
        "List what origin has:  git ls-remote origin"
    )


def older_than_the_floor(ref: str) -> str:
    return (
        f"ERROR: tool_ref '{ref}' is older than {FLOOR}, the oldest release this tool "
        "builds from\n"
        f"{OLDER_REMEDY}"
    )


def cannot_export(ref: str, reason: str, second_line: str = EXPORT_RULE) -> str:
    return f"ERROR: tool_ref '{ref}' cannot be exported: {reason}\n{second_line}"


def changed_export(cache: Path, commit: str, path: str) -> str:
    return (
        f"ERROR: the cached export for {commit} was changed ({path})\n"
        f"Delete {cache / 'export' / commit} and build again."
    )


def other_commit(commit: str) -> str:
    """The id of a commit that is in no repository, of the same length as `commit`."""
    return (uuid.uuid4().hex * 4)[: len(commit)]


@pytest.fixture
def origin(tmp_path: Path) -> Origin:
    return seeded_origin(tmp_path)


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    return generated_root(tmp_path)


def new_release(origin: Origin, tag: str = RELEASE, *, annotated: bool = False) -> str:
    """A commit after the seed that changes the config folder, tagged `tag`; its id."""
    commit = origin.commit({f"{CONFIG}/devcontainer.json": b'{"name": "later"}\n'})
    origin.tag(tag, annotated=annotated)
    return commit


# ---------------------------------------------------------------------------
# a tag
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("annotated", [False, True], ids=["lightweight", "annotated"])
def test_a_tag_resolves_to_its_commit_and_exports_the_config_folder(
    origin: Origin, cache: Path, annotated: bool
) -> None:
    commit = new_release(origin, annotated=annotated)

    resolution = resolve(origin.url, RELEASE, cache)

    assert resolution.kind == "tag"
    assert resolution.ref == RELEASE
    assert resolution.commit == commit == origin.rev(f"{RELEASE}^{{commit}}")
    assert resolution.config_root == cache / "export" / commit
    assert exported(resolution.config_root) == archived(origin, commit)
    assert (origin.rev(RELEASE) != commit) is annotated


def test_the_export_keeps_every_byte_and_the_executable_bit(
    origin: Origin, cache: Path
) -> None:
    commit = origin.rev("HEAD")
    origin.tag(RELEASE)

    root = resolve(origin.url, RELEASE, cache).config_root

    files = exported(root)
    for relative, content in CONFIG_FILES.items():
        mode = 0o755 if relative in EXECUTABLE else 0o644
        assert files[relative] == (content, mode)
    assert set(files) == set(CONFIG_FILES)
    assert set(files) == set(archived(origin, commit))


def test_the_cache_holds_a_bare_repository_and_one_export_folder_per_commit(
    origin: Origin, cache: Path
) -> None:
    commit = new_release(origin)

    resolve(origin.url, RELEASE, cache)

    assert (cache / "origin.git" / "HEAD").is_file()
    assert not (cache / "origin.git" / ".git").exists()
    assert sorted(path.name for path in (cache / "export").iterdir()) == [commit]
    assert [path.name for path in (cache / "export" / commit).iterdir()] == [CONFIG]


@pytest.mark.parametrize(
    "annotated_floor", [False, True], ids=["lightweight", "annotated"]
)
def test_the_commit_and_the_floor_are_pinned_so_that_a_clean_up_keeps_them(
    tmp_path: Path, cache: Path, annotated_floor: bool
) -> None:
    origin = seeded_origin(tmp_path, annotated_floor=annotated_floor)
    commit = new_release(origin)
    floor = origin.rev(f"{FLOOR}^{{commit}}")
    resolve(origin.url, RELEASE, cache)
    repository = cache / "origin.git"

    git(repository, "gc", "--quiet", "--prune=now")

    for pinned in (commit, floor):
        assert (
            git(repository, "rev-parse", "--verify", f"refs/cache/{pinned}") == pinned
        )
        git(repository, "cat-file", "-e", f"{pinned}^{{commit}}")


def test_a_cache_folder_that_does_not_exist_yet_is_made(
    origin: Origin, cache: Path
) -> None:
    new_release(origin)
    nested = cache / "not" / "made" / "yet"

    resolution = resolve(origin.url, RELEASE, nested)

    assert resolution.config_root.is_dir()
    assert nested in resolution.config_root.parents


def test_the_checkout_the_command_runs_in_is_never_fetched_into(
    origin: Origin, cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new_release(origin)
    refs_before = git(origin.work, "for-each-ref")
    monkeypatch.chdir(origin.work)

    resolve(origin.url, RELEASE, cache)

    assert git(origin.work, "for-each-ref") == refs_before
    assert not (origin.work / ".git" / "FETCH_HEAD").exists()


def test_a_moved_tag_gets_a_new_folder_and_the_old_one_stays(
    origin: Origin, cache: Path
) -> None:
    first = new_release(origin, RELEASE)
    one = resolve(origin.url, RELEASE, cache)
    second = origin.commit({f"{CONFIG}/devcontainer.json": b'{"name": "moved"}\n'})
    origin.tag(RELEASE, at=second)

    two = resolve(origin.url, RELEASE, cache)

    assert (one.commit, two.commit) == (first, second)
    assert one.config_root != two.config_root
    assert exported(one.config_root) == archived(origin, first)
    assert exported(two.config_root) == archived(origin, second)


def test_a_tag_that_is_not_on_origin_is_refused_with_where_to_look(
    origin: Origin, cache: Path
) -> None:
    message = refusal(lambda: resolve(origin.url, "devcontainer--v9.9.9", cache))

    assert message == not_on_origin("devcontainer--v9.9.9", origin.url)


def test_a_name_that_matches_only_part_of_a_ref_is_not_found(
    origin: Origin, cache: Path
) -> None:
    new_release(origin, f"{RELEASE_PREFIX}1.10.0")

    assert refusal(lambda: resolve(origin.url, RELEASE, cache)) == not_on_origin(
        RELEASE, origin.url
    )
    assert refusal(
        lambda: resolve(origin.url, f"{RELEASE_PREFIX}1.*", cache)
    ) == not_on_origin(f"{RELEASE_PREFIX}1.*", origin.url)


def test_a_hexadecimal_name_shorter_than_a_commit_id_is_a_tag_name_like_any_other(
    origin: Origin, cache: Path
) -> None:
    name = uuid.uuid4().hex[:12]
    commit = new_release(origin, name)

    resolution = resolve(origin.url, name, cache, dev=True)

    assert (resolution.ref, resolution.kind, resolution.commit) == (name, "tag", commit)


def not_a_full_commit_id(ref: str, url: str) -> str:
    return (
        f"ERROR: tool_ref '{ref}' is not on origin ({url})\n"
        "It is neither a tag nor a branch there, and it is not a full commit id: a "
        "commit is given as 40 or 64 lower-case hexadecimal digits, and is built only "
        "with DEV=1.\n"
        "List what origin has:  git ls-remote origin"
    )


@pytest.mark.parametrize("dev", [False, True])
@pytest.mark.parametrize("spelling", ["short", "upper case", "one digit too many"])
def test_a_hexadecimal_ref_that_is_not_a_full_lower_case_id_says_how_a_commit_is_given(
    origin: Origin, cache: Path, spelling: str, dev: bool
) -> None:
    commit = origin.rev("HEAD")
    ref = {
        "short": commit[:12],
        "upper case": commit.upper(),
        "one digit too many": commit + "0",
    }[spelling]

    message = refusal(lambda: resolve(origin.url, ref, cache, dev=dev))

    assert message == not_a_full_commit_id(ref, origin.url)


# ---------------------------------------------------------------------------
# a tag that is not a release, a branch and a commit
# ---------------------------------------------------------------------------


def not_a_release_tag(ref: str) -> str:
    return (
        f"ERROR: tool_ref '{ref}' is a tag on origin, but not a release tag\n"
        f"A profile pins a release tag, {RELEASE_PREFIX}<major>.<minor>.<patch>, such "
        f"as {FLOOR}. To build from any other tag while developing the tooling:  the "
        "same command with DEV=1"
    )


@pytest.mark.parametrize(
    "name",
    [
        "modes-v1",
        f"{RELEASE_PREFIX}1.2",
        f"{RELEASE_PREFIX}1.2.3-rc1",
        f"{RELEASE_PREFIX}01.2.3",
        f"{RELEASE_PREFIX}1.2.3.4",
        f"other-{RELEASE_PREFIX}1.2.3",
        "v1.2.3",
    ],
)
def test_a_tag_that_is_not_a_release_tag_is_refused_without_dev_and_resolves_with_it(
    origin: Origin, cache: Path, name: str
) -> None:
    commit = origin.commit({f"{CONFIG}/devcontainer.json": b'{"name": "after"}\n'})
    origin.tag(name)

    message = refusal(lambda: resolve(origin.url, name, cache))
    resolution = resolve(origin.url, name, cache, dev=True)

    assert message == not_a_release_tag(name)
    assert (resolution.kind, resolution.commit) == ("tag", commit)


@pytest.mark.parametrize("version", ["1.0.1", "1.2.3", "10.20.30"])
def test_a_release_tag_of_the_series_is_pinned_without_dev(
    origin: Origin, cache: Path, version: str
) -> None:
    commit = origin.commit({f"{CONFIG}/devcontainer.json": b'{"name": "after"}\n'})
    origin.tag(f"{RELEASE_PREFIX}{version}")

    resolution = resolve(origin.url, f"{RELEASE_PREFIX}{version}", cache)

    assert (resolution.kind, resolution.commit) == ("tag", commit)


# ---------------------------------------------------------------------------
# a branch and a commit
# ---------------------------------------------------------------------------


def test_a_branch_is_refused_without_dev_and_resolves_to_its_tip_with_it(
    origin: Origin, cache: Path
) -> None:
    tip = origin.commit({f"{CONFIG}/devcontainer.json": b'{"name": "branch"}\n'})
    origin.branch("feature/x")

    message = refusal(lambda: resolve(origin.url, "feature/x", cache))
    resolution = resolve(origin.url, "feature/x", cache, dev=True)

    assert message == (
        "ERROR: tool_ref 'feature/x' is a branch on origin, and a branch "
        f"moves\n{DEV_HINT}"
    )
    assert (resolution.kind, resolution.commit) == ("branch", tip)
    assert exported(resolution.config_root) == archived(origin, tip)


def test_a_commit_is_refused_without_dev_before_origin_is_asked(
    origin: Origin, cache: Path
) -> None:
    commit = origin.rev("HEAD")
    runner = RecordingRunner()

    message = refusal(lambda: resolve(origin.url, commit, cache, runner=runner))

    assert message == (
        f"ERROR: tool_ref '{commit[:12]}' is a commit, and only a release tag may be "
        f"pinned without DEV=1\n{DEV_HINT}"
    )
    assert runner.calls == []


def test_a_commit_that_origin_reaches_resolves_with_dev(
    origin: Origin, cache: Path
) -> None:
    earlier = origin.rev("HEAD")
    origin.commit({f"{CONFIG}/devcontainer.json": b'{"name": "tip"}\n'})
    origin.branch("main")

    resolution = resolve(origin.url, earlier, cache, dev=True)

    assert (resolution.kind, resolution.commit, resolution.ref) == (
        "commit",
        earlier,
        earlier,
    )
    assert exported(resolution.config_root) == archived(origin, earlier)


def test_a_commit_that_origin_does_not_hold_is_not_on_origin(
    origin: Origin, cache: Path
) -> None:
    missing = other_commit(origin.rev("HEAD"))

    message = refusal(lambda: resolve(origin.url, missing, cache, dev=True))

    assert message == commit_not_on_origin(missing, origin.url)


def test_a_commit_that_only_a_deleted_branch_reached_is_not_on_origin(
    origin: Origin, cache: Path
) -> None:
    stray = origin.commit({f"{CONFIG}/devcontainer.json": b'{"name": "stray"}\n'})
    origin.branch("short-lived", at=stray)
    resolve(origin.url, stray, cache, dev=True)
    origin.delete_branch("short-lived")

    message = refusal(lambda: resolve(origin.url, stray, cache, dev=True))

    assert message == commit_not_on_origin(stray, origin.url)


def test_a_commit_is_found_through_a_tag_when_no_branch_holds_it(
    origin: Origin, cache: Path
) -> None:
    tagged = new_release(origin)

    resolution = resolve(origin.url, tagged, cache, dev=True)

    assert resolution.commit == tagged


@pytest.mark.parametrize("dev", [False, True])
def test_a_name_that_is_a_tag_and_a_branch_is_ambiguous(
    origin: Origin, cache: Path, dev: bool
) -> None:
    new_release(origin, "both")
    origin.commit({f"{CONFIG}/devcontainer.json": b'{"name": "branch side"}\n'})
    origin.branch("both")

    message = refusal(lambda: resolve(origin.url, "both", cache, dev=dev))

    assert message == (
        "ERROR: tool_ref 'both' is both a tag and a branch on origin, so it names two "
        "things\n"
        "A profile cannot say which one it means. Rename or delete one of them on "
        "origin."
    )


# ---------------------------------------------------------------------------
# the floor
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "annotated_floor", [False, True], ids=["lightweight", "annotated"]
)
def test_the_floor_release_and_a_release_after_it_both_pass(
    tmp_path: Path, cache: Path, annotated_floor: bool
) -> None:
    origin = seeded_origin(tmp_path, annotated_floor=annotated_floor)
    later = new_release(origin)

    at_the_floor = resolve(origin.url, FLOOR, cache)
    after_it = resolve(origin.url, RELEASE, cache)

    assert at_the_floor.commit == origin.rev(f"{FLOOR}^{{commit}}")
    assert after_it.commit == later


def test_a_tag_that_does_not_contain_the_floor_is_older_than_it(
    origin: Origin, cache: Path
) -> None:
    old = origin.commit_orphan({f"{CONFIG}/devcontainer.json": b"{}\n"})
    origin.tag("devcontainer--v0.9.0", at=old)

    message = refusal(lambda: resolve(origin.url, "devcontainer--v0.9.0", cache))

    assert message == older_than_the_floor("devcontainer--v0.9.0")


def a_history_of_three_releases(tmp_path: Path) -> Origin:
    """An origin whose releases 1.0.0, 1.0.1 and 2.0.0 are three commits in a line, each
    after the one before. The floor tag is the third, so the first two do not contain
    it."""
    origin = seeded_origin(tmp_path, floor=False)
    origin.tag(_RELEASE_1_0_0)
    for name, tag in (("1.0.1", _RELEASE_1_0_1), ("2.0.0", _RELEASE_2_0_0)):
        origin.commit(
            {f"{CONFIG}/devcontainer.json": f'{{"name": "{name}"}}\n'.encode()}
        )
        origin.tag(tag)
    return origin


@pytest.mark.parametrize("old", [_RELEASE_1_0_0, _RELEASE_1_0_1])
def test_a_release_before_2_0_0_is_older_than_the_floor_naming_release_2_0_0(
    tmp_path: Path, cache: Path, old: str
) -> None:
    origin = a_history_of_three_releases(tmp_path)

    message = refusal(lambda: resolve(origin.url, old, cache))

    assert message == older_than_the_floor(old)
    assert f"is older than {_RELEASE_2_0_0}," in message
    assert f"Pin {_RELEASE_2_0_0} or a later release." in message


def test_release_2_0_0_is_the_floor_and_resolves(tmp_path: Path, cache: Path) -> None:
    origin = a_history_of_three_releases(tmp_path)

    resolution = resolve(origin.url, _RELEASE_2_0_0, cache)

    assert resolution.commit == origin.rev(f"{_RELEASE_2_0_0}^{{commit}}")


def test_a_branch_and_a_commit_that_do_not_contain_the_floor_are_older_than_it(
    origin: Origin, cache: Path
) -> None:
    old = origin.commit_orphan({f"{CONFIG}/devcontainer.json": b"{}\n"})
    origin.branch("ancient", at=old)

    on_a_branch = refusal(lambda: resolve(origin.url, "ancient", cache, dev=True))
    as_a_commit = refusal(lambda: resolve(origin.url, old, cache, dev=True))

    assert on_a_branch == older_than_the_floor("ancient")
    assert as_a_commit == older_than_the_floor(old[:12])


def test_an_origin_with_no_floor_tag_is_refused_naming_it(
    tmp_path: Path, cache: Path
) -> None:
    origin = seeded_origin(tmp_path, floor=False)
    new_release(origin)

    message = refusal(lambda: resolve(origin.url, RELEASE, cache))

    assert message == (
        f"ERROR: origin has no tag {FLOOR}, so tool_ref cannot be checked against it\n"
        "Fetch tags into origin or use the origin this repository is released from."
    )


def test_a_ref_that_is_not_on_origin_is_reported_before_the_missing_floor(
    tmp_path: Path, cache: Path
) -> None:
    origin = seeded_origin(tmp_path, floor=False)

    message = refusal(lambda: resolve(origin.url, RELEASE, cache))

    assert message == not_on_origin(RELEASE, origin.url)


def test_a_branch_is_refused_for_dev_before_the_floor_is_looked_for(
    tmp_path: Path, cache: Path
) -> None:
    origin = seeded_origin(tmp_path, floor=False)

    message = refusal(lambda: resolve(origin.url, "main", cache))

    assert "DEV=1" in message


# ---------------------------------------------------------------------------
# what an export refuses
# ---------------------------------------------------------------------------


def test_a_symlink_in_the_config_folder_is_refused_and_nothing_is_kept(
    origin: Origin, cache: Path
) -> None:
    commit = origin.commit_symlink(f"{CONFIG}/link", f"{CONFIG}/devcontainer.json")
    origin.tag(RELEASE, at=commit)

    message = refusal(lambda: resolve(origin.url, RELEASE, cache))

    assert message == cannot_export(RELEASE, f"{CONFIG}/link is a symlink")
    assert not list((cache / "export").glob("*"))


def test_a_submodule_in_the_config_folder_is_refused(
    origin: Origin, cache: Path
) -> None:
    commit = origin.commit_submodule(f"{CONFIG}/vendored")
    origin.tag(RELEASE, at=commit)

    message = refusal(lambda: resolve(origin.url, RELEASE, cache))

    assert message == cannot_export(RELEASE, f"{CONFIG}/vendored is a submodule")


def test_a_config_entry_that_is_a_file_is_not_a_folder_and_is_refused(
    origin: Origin, cache: Path
) -> None:
    commit = origin.commit(
        {
            **{path: None for path in CONFIG_FILES},
            CONFIG: b"a file where the folder was\n",
        }
    )
    origin.tag(RELEASE, at=commit)

    message = refusal(lambda: resolve(origin.url, RELEASE, cache))

    assert message == cannot_export(RELEASE, f"{CONFIG} is not a path inside {CONFIG}/")


@pytest.mark.parametrize("name", [".", ".."], ids=["dot", "dotdot"])
def test_a_path_that_climbs_out_of_the_config_folder_is_refused(
    origin: Origin, cache: Path, name: str
) -> None:
    crafted = origin.commit_with_entry(name.encode(), parent=origin.rev("HEAD"))
    origin.publish(crafted, f"refs/tags/{RELEASE}")

    message = refusal(lambda: resolve(origin.url, RELEASE, cache))

    assert message == cannot_export(
        RELEASE, f"{CONFIG}/{name} is not a path inside {CONFIG}/"
    )


def test_a_file_stored_with_other_permission_bits_is_exported_as_a_plain_file(
    origin: Origin, cache: Path
) -> None:
    crafted = origin.commit_with_entry(
        b"odd", parent=origin.rev("HEAD"), mode=b"100664"
    )
    origin.publish(crafted, f"refs/tags/{RELEASE}")

    root = resolve(origin.url, RELEASE, cache).config_root

    assert exported(root) == archived(origin, crafted)
    assert exported(root)[f"{CONFIG}/odd"][1] == 0o644


def test_a_ref_with_no_config_folder_is_refused(origin: Origin, cache: Path) -> None:
    commit = origin.commit({path: None for path in CONFIG_FILES})
    origin.tag(RELEASE, at=commit)

    message = refusal(lambda: resolve(origin.url, RELEASE, cache))

    assert message == cannot_export(
        RELEASE, f"it has no {CONFIG} folder", NO_FOLDER_RULE
    )


def test_a_file_name_that_is_not_utf8_is_refused_and_does_not_end_in_a_traceback(
    origin: Origin, cache: Path
) -> None:
    crafted = origin.commit_with_entry(b"\xff\xfe", parent=origin.rev("HEAD"))
    origin.publish(crafted, f"refs/tags/{RELEASE}")

    message = refusal(lambda: resolve(origin.url, RELEASE, cache))

    assert message == (
        "ERROR: git ls-tree printed text that is not valid UTF-8\n"
        "A ref or a file name uses bytes that are not UTF-8, which this tool does not "
        "read."
    )


# ---------------------------------------------------------------------------
# the cache
# ---------------------------------------------------------------------------


def test_a_failed_export_leaves_neither_an_entry_nor_a_partial_folder(
    origin: Origin, cache: Path
) -> None:
    """A stand-in fails the second `unpack-file`, which git never does for a blob it
    listed."""
    commit = new_release(origin)
    unpacked: list[str] = []

    def runner(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        if subcommand(argv) == "unpack-file":
            unpacked.append(argv[-1])
            if len(unpacked) == 2:
                return subprocess.CompletedProcess(
                    list(argv), 128, "", "fatal: disk is full"
                )
        return subprocess_runner(argv, stdin)

    message = refusal(lambda: resolve(origin.url, RELEASE, cache, runner=runner))

    assert message == "ERROR: git unpack-file failed: fatal: disk is full"
    assert len(unpacked) == 2
    assert not (cache / "export" / commit).exists()
    assert not (cache / "export" / f".partial-{commit}").exists()


def test_a_cache_repository_that_cannot_be_made_is_a_named_git_failure(
    origin: Origin, cache: Path
) -> None:
    new_release(origin)
    (cache / "origin.git").write_text(
        "a file where the repository goes", encoding="utf-8"
    )

    message = refusal(lambda: resolve(origin.url, RELEASE, cache))

    assert message.startswith("ERROR: git init failed: ")


def test_a_partial_folder_left_by_a_crash_is_never_used_and_is_replaced(
    origin: Origin, cache: Path
) -> None:
    commit = new_release(origin)
    partial = cache / "export" / f".partial-{commit}"
    (partial / CONFIG).mkdir(parents=True)
    (partial / CONFIG / "left-by-a-crash.txt").write_text(
        "half an export", encoding="utf-8"
    )

    resolution = resolve(origin.url, RELEASE, cache)

    assert exported(resolution.config_root) == archived(origin, commit)
    assert not partial.exists()


def test_an_intact_entry_is_reused_without_fetching_or_exporting_again(
    origin: Origin, cache: Path
) -> None:
    new_release(origin)
    first = resolve(origin.url, RELEASE, cache)
    stamps = {
        path: path.stat().st_mtime_ns
        for path in first.config_root.rglob("*")
        if path.is_file()
    }
    runner = RecordingRunner()

    second = resolve(origin.url, RELEASE, cache, runner=runner)

    assert second == first
    assert "ls-remote" in runner.subcommands()
    assert "fetch" not in runner.subcommands()
    assert "unpack-file" not in runner.subcommands()
    assert {path: path.stat().st_mtime_ns for path in stamps} == stamps


def _change(root: Path) -> str:
    (root / CONFIG / "devcontainer.json").write_bytes(b"changed after the export\n")
    return f"{CONFIG}/devcontainer.json"


def _remove(root: Path) -> str:
    (root / CONFIG / "Dockerfile").unlink()
    return f"{CONFIG}/Dockerfile"


def _add(root: Path) -> str:
    (root / CONFIG / "added.sh").write_bytes(b"echo not in the commit\n")
    return f"{CONFIG}/added.sh"


def _make_executable(root: Path) -> str:
    (root / CONFIG / "data.bin").chmod(0o755)
    return f"{CONFIG}/data.bin"


def _swap_for_a_link(root: Path) -> str:
    path = root / CONFIG / "bundles" / "aws.json"
    path.unlink()
    path.symlink_to(root / CONFIG / "devcontainer.json")
    return f"{CONFIG}/bundles/aws.json"


def _swap_a_script_for_a_link_to_the_same_bytes(root: Path) -> str:
    """A link whose permission bits and whose target's bytes are the file's own.

    Where a link carries the permission bits of an executable file, only the kind of the
    entry tells it from the file, so the check of the kind cannot be dropped.
    """
    path = root / CONFIG / "run.sh"
    twin = root.parent / "twin-of-run.sh"
    twin.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(twin)
    return f"{CONFIG}/run.sh"


@pytest.mark.parametrize(
    "tamper",
    [
        _change,
        _remove,
        _add,
        _make_executable,
        _swap_for_a_link,
        _swap_a_script_for_a_link_to_the_same_bytes,
    ],
    ids=["changed", "removed", "added", "mode", "link", "link to the same bytes"],
)
def test_a_cached_entry_that_was_changed_names_the_file_and_the_folder_to_delete(
    origin: Origin, cache: Path, tamper: Callable[[Path], str]
) -> None:
    commit = new_release(origin)
    root = resolve(origin.url, RELEASE, cache).config_root
    path = tamper(root)

    message = refusal(lambda: resolve(origin.url, RELEASE, cache))

    assert message == changed_export(cache, commit, path)


def test_a_cached_entry_that_was_deleted_is_made_again(
    origin: Origin, cache: Path
) -> None:
    commit = new_release(origin)
    root = resolve(origin.url, RELEASE, cache).config_root
    shutil.rmtree(root)

    resolution = resolve(origin.url, RELEASE, cache)

    assert exported(resolution.config_root) == archived(origin, commit)


# ---------------------------------------------------------------------------
# what is never printed and never passed
# ---------------------------------------------------------------------------


def test_a_password_in_an_https_origin_is_refused_before_git_runs_and_is_in_no_output(
    cache: Path,
) -> None:
    user, secret = secret_text(), secret_text()
    runner = RecordingRunner()
    url = f"https://{user}:{secret}@127.0.0.1:{unused_port()}/repo.git"

    message = refusal(lambda: resolve(url, RELEASE, cache, runner=runner))

    assert message == PASSWORD_REFUSAL
    assert runner.calls == [], (
        "no process is started for an origin that holds a password"
    )
    assert list(cache.iterdir()) == [], "and the cache is not touched"
    assert user not in message and secret not in message


def test_a_user_name_is_given_to_git_in_a_private_file_that_is_gone_when_the_call_ends(
    cache: Path,
) -> None:
    """The user name of an https origin is no argument. It is in a file only this user
    can read, which git is told the path of, and the file is removed when the call
    ends."""
    name = secret_text()
    port = unused_port()
    seen: list[tuple[str, int, str]] = []

    def snapshot(argv: Sequence[str]) -> None:
        """What the file held, and how it was protected, while git ran."""
        for word in argv:
            if word.startswith("include.path="):
                config = Path(word.removeprefix("include.path="))
                seen.append(
                    (
                        config.read_text(encoding="utf-8"),
                        config.stat().st_mode,
                        str(config),
                    )
                )

    runner = RecordingRunner(before=snapshot)
    url = f"https://{name}@127.0.0.1:{port}/repo.git"

    message = refusal(lambda: resolve(url, RELEASE, cache, runner=runner))

    assert message.startswith(
        f"ERROR: cannot read origin (https://127.0.0.1:{port}/repo.git): "
    )
    assert name not in message
    assert all(name not in word for word in runner.words()), (
        "the name is in no argument"
    )
    assert seen, "git was told the name by a file"
    for content, mode, config in seen:
        assert name in content
        assert mode & 0o777 == 0o600, "only this user can read it"
        assert not Path(config).exists(), "it is removed when the call ends"


def test_a_token_as_user_name_is_in_no_argument_and_no_message_even_if_git_quotes_it(
    cache: Path,
) -> None:
    """A stand-in git answers as git does when it has no way to read the password of the
    user it was told: with the user name in the address it names."""
    token = secret_text()
    port = unused_port()
    url = f"https://{token}@127.0.0.1:{port}/repo.git"
    configs: list[str] = []

    def runner(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        assert all(token not in word for word in argv), (
            "a user name that is a token is no argument"
        )
        configs.extend(
            Path(word.removeprefix("include.path=")).read_text(encoding="utf-8")
            for word in argv
            if word.startswith("include.path=")
        )
        stderr = (
            f"fatal: could not read Password for 'https://{token}@127.0.0.1:{port}': "
            "terminal prompts disabled\n"
        )
        return subprocess.CompletedProcess(argv, 128, "", stderr)

    message = refusal(lambda: resolve(url, RELEASE, cache, runner=runner))

    assert configs, (
        "git is told the user name by a file, which lets it ask for the password"
    )
    assert all(token in text for text in configs)
    assert token not in message
    assert message == (
        f"ERROR: cannot read origin (https://127.0.0.1:{port}/repo.git): "
        f"fatal: could not read Password for 'https://127.0.0.1:{port}': "
        f"terminal prompts disabled\n{ORIGIN_REMEDY}"
    )


def test_a_password_in_a_file_url_is_refused_and_origin_is_not_asked(
    origin: Origin, cache: Path
) -> None:
    secret = secret_text()
    new_release(origin)
    runner = RecordingRunner()

    message = refusal(
        lambda: resolve(
            f"file://user:{secret}@localhost{origin.bare}",
            RELEASE,
            cache,
            runner=runner,
        )
    )

    assert message == PASSWORD_REFUSAL
    assert runner.calls == [], (
        "a scheme with no password to hand git is refused as well"
    )
    assert secret not in message


def test_the_resolver_holds_nothing_of_the_password_branch_a_refusal_made_dead() -> (
    None
):
    """A password is refused before anything is made, so no store file is written for
    one: the `credentials` field of `Remote` and the options that point git at a store
    are gone."""
    module = tool_ref_module()

    assert "credentials" not in {
        field.name for field in dataclasses.fields(module.Remote)
    }
    assert "credential.helper" not in inspect.getsource(module), (
        "the options of a store file, and the empty value that dropped the machine's "
        "helpers"
    )


@pytest.mark.parametrize(
    ("text", "git_url", "shown"),
    [
        ("{path}", "{path}", "{path}"),
        (
            "git@github.com:owner/repo.git",
            "git@github.com:owner/repo.git",
            "git@github.com:owner/repo.git",
        ),
        (
            "https://github.com/owner/repo.git",
            "https://github.com/owner/repo.git",
            "https://github.com/owner/repo.git",
        ),
        (
            "ssh://git@github.com/owner/repo.git",
            "ssh://git@github.com/owner/repo.git",
            "ssh://github.com/owner/repo.git",
        ),
        (
            "ssh://git:@github.com/owner/repo.git",
            "ssh://git@github.com/owner/repo.git",
            "ssh://github.com/owner/repo.git",
        ),
        (
            "ssh://:@github.com/owner/repo.git",
            "ssh://github.com/owner/repo.git",
            "ssh://github.com/owner/repo.git",
        ),
        ("/some/path.git", "/some/path.git", "/some/path.git"),
    ],
)
def test_an_origin_is_split_into_what_git_is_given_and_what_is_shown(
    text: str, git_url: str, shown: str
) -> None:
    fill = {"path": "/some/path.git"}

    origin = tool_ref_module().parse_origin(text.format(**fill))

    assert origin.url == git_url.format(**fill)
    assert origin.display == shown.format(**fill)
    assert origin.username_config is None, (
        "no user name here is for git to ask a helper about"
    )


@pytest.mark.parametrize(
    ("text", "context", "written"),
    [
        (
            "http://{secret}@github.com:8080/owner/repo.git",
            "http://github.com:8080",
            "{secret}",
        ),
        (
            "https://azuser@dev.azure.com/org/project/_git/repo",
            "https://dev.azure.com",
            "azuser",
        ),
        (
            "https://azuser:@dev.azure.com/org/project/_git/repo",
            "https://dev.azure.com",
            "azuser",
        ),
        (
            "https://first%20last%40example.com@host/repo",
            "https://host",
            "first last@example.com",
        ),
        ("https://a%22b%5Cc@host/repo", "https://host", 'a\\"b\\\\c'),
    ],
    ids=[
        "a token as the user name",
        "a user name",
        "a user name and an empty password",
        "a user name that is percent-encoded",
        "a quote and a backslash in the user name",
    ],
)
def test_a_user_name_with_no_password_is_in_no_url_and_is_given_to_git_by_a_config_file(
    text: str, context: str, written: str
) -> None:
    secret = secret_text()
    fill = {"secret": secret}

    origin = tool_ref_module().parse_origin(text.format(**fill))

    assert origin.url == origin.display, (
        "git is given the address with no user-info at all"
    )
    assert "@" not in origin.url
    assert secret not in origin.url
    assert origin.username_config == (
        f'[credential "{context}"]\n\tusername = "{written.format(**fill)}"\n'
    ), "the user name is what git reads for the host, decoded and quoted"


def test_a_user_name_is_taken_out_of_what_git_prints_however_the_url_encoded_it() -> (
    None
):
    secret = secret_text()
    origin = tool_ref_module().parse_origin(
        f"https://{secret}%2dx%40y@github.com/owner/repo.git"
    )
    printed = (
        f"fatal: could not read Password for 'https://{secret}-x%40y@github.com': "
        "terminal prompts disabled"
    )

    assert secret not in origin.without_login(printed)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("", EMPTY_ORIGIN),
        ("   \n", UNUSABLE_REFUSAL),
        ("  /some/path.git\n", UNUSABLE_REFUSAL),
        ("https://github.com/owner/repo.git\n", UNUSABLE_REFUSAL),
        ("https://github.com/owner/my repo.git", UNUSABLE_REFUSAL),
        (
            "--upload-pack=touch /tmp/x",
            "ERROR: the URL of origin is not usable: "
            "it starts with '-', which git would read as an option",
        ),
        ("/one\n/two", UNUSABLE_REFUSAL),
        ("https://someone:abc/def@github.com/owner/repo.git", PORT_REFUSAL),
        ("https://github.com:80x/owner/repo.git", PORT_REFUSAL),
        (
            "https://one%0atwo@github.com/owner/repo.git",
            "ERROR: the URL of origin is not usable: its user name holds a control "
            "character",
        ),
        (
            "https://one%ffone@github.com/owner/repo.git",
            "ERROR: the URL of origin is not usable: its user name is not valid UTF-8",
        ),
        (
            "http://[::1",
            "ERROR: the URL of origin is not usable: it is not a URL that can be read",
        ),
    ],
)
def test_an_origin_that_is_empty_or_unsafe_is_refused_before_git_runs(
    cache: Path, text: str, problem: str
) -> None:
    runner = RecordingRunner()

    message = refusal(lambda: resolve(text, RELEASE, cache, runner=runner))

    assert message == problem
    assert runner.calls == []


# ---------------------------------------------------------------------------
# failures of origin, of git and of the folder
# ---------------------------------------------------------------------------


def test_an_origin_that_cannot_be_read_says_what_git_said(
    tmp_path: Path, cache: Path
) -> None:
    missing = tmp_path / "no-such-origin.git"

    message = refusal(lambda: resolve(str(missing), RELEASE, cache))

    assert message == (
        f"ERROR: cannot read origin ({missing}): "
        f"fatal: '{missing}' does not appear to be a git repository\n{ORIGIN_REMEDY}"
    )


def test_an_empty_ref_is_refused(origin: Origin, cache: Path) -> None:
    runner = RecordingRunner()

    message = refusal(lambda: resolve(origin.url, "", cache, runner=runner))

    assert message == (
        "ERROR: tool_ref is empty\n"
        "A profile that sets no tool_ref builds from this checkout and has nothing to "
        "resolve."
    )
    assert runner.calls == []


@pytest.mark.parametrize("folder", ["", "relative/cache"])
def test_a_cache_folder_that_is_not_absolute_is_refused(
    origin: Origin, folder: str
) -> None:
    message = refusal(lambda: resolve(origin.url, RELEASE, Path(folder)))

    assert message == (
        f"ERROR: the tool cache folder '{Path(folder)}' is not an absolute path\n"
        "Set TOOL_CACHE_DIR to one."
    )


def test_a_cache_folder_with_a_control_character_is_refused(origin: Origin) -> None:
    message = refusal(
        lambda: resolve(origin.url, RELEASE, Path("/cache/with\nnewline"))
    )

    assert message == (
        "ERROR: the tool cache folder holds a control character\n"
        "Set TOOL_CACHE_DIR to a path without one."
    )


def test_a_cache_folder_that_cannot_be_used_is_refused_naming_it(
    origin: Origin, cache: Path
) -> None:
    new_release(origin)
    blocked = cache / "a-file"
    blocked.write_text("in the way", encoding="utf-8")

    message = refusal(lambda: resolve(origin.url, RELEASE, blocked))

    assert message.startswith(f"ERROR: cannot use the tool cache ({blocked}): ")
    assert message.endswith(CACHE_REMEDY)


@NEEDS_A_PERMISSION_REFUSAL
def test_a_repository_the_disk_refuses_to_look_into_is_a_cache_that_cannot_be_used(
    origin: Origin, cache: Path
) -> None:
    """A repository folder that cannot be searched is not a missing one: reading it as
    missing would have git make a repository over it."""
    new_release(origin)
    resolve(origin.url, RELEASE, cache)
    repository = cache / tool_ref_module().REPOSITORY_FOLDER
    runner = RecordingRunner()

    with refused(repository):
        error = raised_error(
            lambda: resolve(origin.url, RELEASE, cache, runner=runner),
            tool_ref_module().ToolRefError,
        )

    message = str(error)
    assert message.startswith(f"ERROR: cannot use the tool cache ({cache}): ")
    assert str(repository / "HEAD") in message
    assert os.strerror(errno.EACCES) in message
    assert message.endswith(CACHE_REMEDY)
    assert "init" not in runner.subcommands()


@NEEDS_A_PERMISSION_REFUSAL
def test_an_export_folder_the_disk_refuses_is_a_cache_that_cannot_be_used(
    origin: Origin, cache: Path
) -> None:
    """The entry of a commit is looked up inside the export folder. A folder that
    cannot be searched is named as the cache's refusal, with the entry that could not
    be looked up and not the partial folder a later step would have made."""
    commit = new_release(origin)
    resolve(origin.url, RELEASE, cache)
    entry = cache / "export" / commit

    with refused(cache / "export"):
        error = raised_error(
            lambda: resolve(origin.url, RELEASE, cache),
            tool_ref_module().ToolRefError,
        )

    message = str(error)
    assert message.startswith(f"ERROR: cannot use the tool cache ({cache}): ")
    assert f"'{entry}'" in message
    assert os.strerror(errno.EACCES) in message
    assert message.endswith(CACHE_REMEDY)


@NEEDS_A_PERMISSION_REFUSAL
def test_a_cache_folder_the_disk_refuses_is_named_before_anything_is_fetched(
    origin: Origin, cache: Path
) -> None:
    """The folders of the cache are made before they are looked up, and the made
    one raises the refusal; it is the same on every Python."""
    new_release(origin)
    resolve(origin.url, RELEASE, cache)
    runner = RecordingRunner()

    with refused(cache):
        error = raised_error(
            lambda: resolve(origin.url, RELEASE, cache, runner=runner),
            tool_ref_module().ToolRefError,
        )

    message = str(error)
    assert message.startswith(f"ERROR: cannot use the tool cache ({cache}): ")
    assert os.strerror(errno.EACCES) in message
    assert message.endswith(CACHE_REMEDY)
    assert "fetch" not in runner.subcommands()


def test_a_repository_that_is_a_link_the_disk_refuses_is_named_before_the_lock_is_taken(
    origin: Origin, cache: Path
) -> None:
    """The cache and export folders are made, and the made one raises the refusal. The
    repository is not made there, so the check of the cache's folders is what looks it
    up: from Python 3.14 a link into a name that is too long was read as no folder, the
    lock was taken, and only the look-up inside the repository named it."""
    new_release(origin)
    module = tool_ref_module()
    repository = refused_link(cache / module.REPOSITORY_FOLDER)
    runner = RecordingRunner()

    error = raised_error(
        lambda: resolve(origin.url, RELEASE, cache, runner=runner),
        module.ToolRefError,
    )

    message = str(error)
    assert message.startswith(f"ERROR: cannot use the tool cache ({cache}): ")
    assert f"'{repository}'" in message
    assert os.strerror(errno.ENAMETOOLONG) in message
    assert message.endswith(CACHE_REMEDY)
    assert not (cache / module.LOCK_FILE).exists(), "the lock is not taken"
    assert "init" not in runner.subcommands()


def test_a_partial_export_that_is_a_link_the_disk_refuses_is_named_for_what_it_is(
    origin: Origin, cache: Path
) -> None:
    """A folder an export was started in stands in the way of the next. A link into a
    name that is too long was read from Python 3.14 as no folder, and the folder made in
    its place failed with "File exists", which hides what the disk refused."""
    commit = new_release(origin)
    module = tool_ref_module()
    exports = cache / module.EXPORT_FOLDER
    exports.mkdir(mode=0o700)
    partial = refused_link(exports / f"{module.PARTIAL_PREFIX}{commit}")

    error = raised_error(
        lambda: resolve(origin.url, RELEASE, cache), module.ToolRefError
    )

    message = str(error)
    assert message.startswith(f"ERROR: cannot use the tool cache ({cache}): ")
    assert f"'{partial}'" in message
    assert os.strerror(errno.ENAMETOOLONG) in message
    assert message.endswith(CACHE_REMEDY)


# ---------------------------------------------------------------------------
# who may write the cache
# ---------------------------------------------------------------------------


def writable_by_others(folder: Path, mode: int) -> str:
    return (
        f"ERROR: the tool cache folder {folder} can be written by its group or by "
        f"others (mode {mode:04o})\n"
        "A build runs what the cache holds as root, so only the user who runs the "
        "build may write it.\n"
        f"Remove that access:  chmod go-w {shlex.quote(str(folder))}"
    )


@contextmanager
def umask_of(mask: int) -> Iterator[None]:
    """Run the block with the process umask set to `mask`, and put the old one back."""
    previous = os.umask(mask)
    try:
        yield
    finally:
        os.umask(previous)


@pytest.mark.parametrize("mask", [0o002, 0o000, 0o022], ids=oct)
def test_a_cache_folder_a_build_makes_is_private_whatever_the_umask(
    origin: Origin, cache: Path, mask: int
) -> None:
    fresh = cache / "parent" / "tool-cache"

    with umask_of(mask):
        resolve(origin.url, FLOOR, fresh)

    for folder in (fresh, fresh / "export", fresh / "origin.git"):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700, folder.name
    with umask_of(mask):
        again = resolve(
            origin.url, FLOOR, fresh
        )  # the folders the first build made are not refused
    assert again.kind == "tag"


@pytest.mark.parametrize("mode", [0o770, 0o775, 0o757, 0o777], ids=oct)
def test_a_cache_folder_that_group_or_others_can_write_is_refused_naming_it(
    origin: Origin, cache: Path, mode: int
) -> None:
    cache.chmod(mode)
    runner = RecordingRunner()

    message = refusal(lambda: resolve(origin.url, FLOOR, cache, runner=runner))

    assert message == writable_by_others(cache, mode)
    assert "fetch" not in runner.subcommands(), (
        "nothing is fetched into a folder not to be trusted"
    )


@pytest.mark.parametrize("mode", [0o700, 0o750, 0o755], ids=oct)
def test_a_cache_folder_that_only_its_owner_can_write_is_used(
    origin: Origin, cache: Path, mode: int
) -> None:
    cache.chmod(mode)

    resolution = resolve(origin.url, FLOOR, cache)

    assert resolution.kind == "tag"


@pytest.mark.parametrize("inside", ["export", "origin.git"])
def test_a_folder_inside_the_cache_that_others_can_write_is_refused_naming_it(
    origin: Origin, cache: Path, inside: str
) -> None:
    resolve(origin.url, FLOOR, cache)
    (cache / inside).chmod(0o775)

    message = refusal(lambda: resolve(origin.url, FLOOR, cache))

    assert message == writable_by_others(cache / inside, 0o775)


def test_a_cache_folder_owned_by_another_user_is_refused_naming_it(
    origin: Origin, cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This process cannot make a file that another user owns, so it is told it is
    another user."""
    owner = cache.stat().st_uid
    monkeypatch.setattr(os, "geteuid", lambda: owner + 1)

    message = refusal(lambda: resolve(origin.url, FLOOR, cache))

    assert message == (
        f"ERROR: the tool cache folder {cache} is owned by another user\n"
        "A build runs what the cache holds as root, so only the user who runs the "
        "build may own it.\n"
        "Set TOOL_CACHE_DIR to a folder this user owns."
    )


def test_a_git_that_cannot_be_started_is_a_named_failure(
    origin: Origin, cache: Path
) -> None:
    """A stand-in refuses to start git, which cannot be arranged here without changing
    the host."""

    def runner(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        raise PermissionError("denied")

    message = refusal(lambda: resolve(origin.url, RELEASE, cache, runner=runner))

    assert message == "ERROR: cannot run git: denied"


def test_git_that_is_not_installed_is_a_named_failure(
    origin: Origin, cache: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nowhere = generated_root(tmp_path)
    monkeypatch.setenv("PATH", str(nowhere))

    message = refusal(lambda: resolve(origin.url, RELEASE, cache))

    assert message == "ERROR: git is not installed or not on PATH"


@pytest.mark.parametrize(
    ("command", "status"),
    [("merge-base", 128), ("ls-tree", 1), ("update-ref", 1), ("unpack-file", 1)],
    ids=["merge-base", "ls-tree", "update-ref", "unpack-file"],
)
def test_a_git_command_that_fails_after_its_objects_were_found_is_reported_by_name(
    origin: Origin, cache: Path, command: str, status: int
) -> None:
    """A stand-in fails one command, since git holds every object the command asks
    about.

    Git cannot be made to fail a check of ancestry, a listing of a tree, a pin or an
    unpack of objects it holds, so the runner stands in for that one command and passes
    every other to git. Only `merge-base` may answer 1 (it means "not an ancestor"); for
    every other command a status that is not 0 is a failure, whatever the number is.
    """
    new_release(origin)

    def runner(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        if subcommand(argv) == command:
            return subprocess.CompletedProcess(
                list(argv),
                status,
                "",
                "fatal: the object database is damaged\nsecond line",
            )
        return subprocess_runner(argv, stdin)

    message = refusal(lambda: resolve(origin.url, RELEASE, cache, runner=runner))

    assert (
        message == f"ERROR: git {command} failed: fatal: the object database is damaged"
    )


def test_a_failed_fetch_is_reported_as_an_unreadable_origin(
    origin: Origin, cache: Path
) -> None:
    """A stand-in fails the `fetch`, which a bare repository on disk never refuses to
    serve."""
    new_release(origin)

    def runner(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        if subcommand(argv) == "fetch":
            return subprocess.CompletedProcess(
                list(argv), 128, "", "fatal: early EOF\nmore"
            )
        return subprocess_runner(argv, stdin)

    message = refusal(lambda: resolve(origin.url, RELEASE, cache, runner=runner))

    assert message == (
        f"ERROR: cannot read origin ({origin.url}): fatal: early EOF\n{ORIGIN_REMEDY}"
    )


# ---------------------------------------------------------------------------
# an origin that uses the other object format
# ---------------------------------------------------------------------------


def test_an_origin_that_hashes_with_sha256_resolves_and_exports(
    tmp_path: Path, cache: Path
) -> None:
    origin = seeded_origin(tmp_path, object_format="sha256")
    commit = new_release(origin)

    resolution = resolve(origin.url, RELEASE, cache)

    assert len(resolution.commit) == 64
    assert resolution.commit == commit
    assert exported(resolution.config_root) == archived(origin, commit)
    assert git(cache / "origin.git", "rev-parse", "--show-object-format") == "sha256"


def test_a_sha256_commit_is_found_with_dev(tmp_path: Path, cache: Path) -> None:
    origin = seeded_origin(tmp_path, object_format="sha256")
    commit = origin.rev("HEAD")

    resolution = resolve(origin.url, commit, cache, dev=True)

    assert (resolution.kind, resolution.commit) == ("commit", commit)


# ---------------------------------------------------------------------------
# what is printed
# ---------------------------------------------------------------------------


def test_the_resolution_prints_four_key_value_lines_in_a_fixed_order(
    origin: Origin, cache: Path
) -> None:
    commit = new_release(origin)

    resolution = resolve(origin.url, RELEASE, cache)
    text = tool_ref_module().render(resolution)

    assert text == (
        f"TOOL_REF={RELEASE}\n"
        "TOOL_KIND=tag\n"
        f"TOOL_COMMIT={commit}\n"
        f"TOOL_CONFIG_ROOT={cache / 'export' / commit}\n"
    )


def test_the_floor_is_the_release_the_validator_names() -> None:
    assert tool_ref_module().FLOOR == FLOOR


# ---------------------------------------------------------------------------
# the setting
# ---------------------------------------------------------------------------

_CONFIG_ENV = (
    Path(__file__).resolve().parents[1]
    / ".devcontainer"
    / "remote-docker"
    / "config.env"
)


def sourced_setting(name: str, home: Path, environment: Mapping[str, str]) -> str:
    """What `name` is once `config.env` has been sourced, as a script of the repo
    does."""
    done = subprocess.run(
        ["bash", "-c", '. "$1" && printf %s "${!2}"', "bash", str(_CONFIG_ENV), name],
        capture_output=True,
        text=True,
        check=False,
        timeout=command_timeout(),
        env={"PATH": os.environ["PATH"], "HOME": str(home), **environment},
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def sourced_cache_dir(home: Path, environment: Mapping[str, str]) -> str:
    return sourced_setting("TOOL_CACHE_DIR", home, environment)


def test_config_env_gives_a_resolve_timeout_the_build_accepts_and_the_docs_state(
    tmp_path: Path,
) -> None:
    home = generated_root(tmp_path)
    root = Path(__file__).resolve().parents[1]
    text = (root / "docs" / "environment-files.md").read_text(encoding="utf-8")

    default = sourced_setting("TOOL_RESOLVE_TIMEOUT", home, {})
    chosen = sourced_setting(
        "TOOL_RESOLVE_TIMEOUT", home, {"TOOL_RESOLVE_TIMEOUT": "7"}
    )

    assert default.isdecimal() and default == str(int(default)) and int(default) >= 1, (
        default
    )
    assert chosen == "7"
    assert f"`TOOL_RESOLVE_TIMEOUT`: `{default}` seconds" in text


def test_config_env_puts_the_cache_under_home_unless_the_variable_is_set(
    tmp_path: Path,
) -> None:
    home = generated_root(tmp_path)
    elsewhere = str(generated_root(tmp_path))

    default = sourced_cache_dir(home, {})
    chosen = sourced_cache_dir(home, {"TOOL_CACHE_DIR": elsewhere})

    assert Path(default).is_absolute()
    assert Path(default).parent == home
    assert chosen == elsewhere


def test_the_cache_setting_and_its_rule_are_documented_once() -> None:
    root = Path(__file__).resolve().parents[1]
    mentions = [
        path.relative_to(root).as_posix()
        for path in sorted((root / "docs").glob("*.md"))
        if "TOOL_CACHE_DIR" in path.read_text(encoding="utf-8")
    ]

    assert mentions == ["docs/environment-files.md"]


def test_the_documented_default_and_layout_are_the_ones_the_code_makes(
    tmp_path: Path,
) -> None:
    module = tool_ref_module()
    root = Path(__file__).resolve().parents[1]
    text = (root / "docs" / "environment-files.md").read_text(encoding="utf-8")
    home = generated_root(tmp_path)
    default = Path(sourced_cache_dir(home, {})).relative_to(home).as_posix()
    names = (
        f"`~/{default}`",
        f"`{module.REPOSITORY_FOLDER}`",
        f"`{module.EXPORT_FOLDER}/<commit>/{module.CONFIG_FOLDER}/`",
        f"`{module.EXPORT_FOLDER}/{module.PARTIAL_PREFIX}<commit>/`",
    )

    missing = [name for name in names if name not in text]

    assert missing == []
