"""The clone a pinned build seeds is at the commit the resolver found, whatever origin
did since.

The resolver names a commit, and the build reads the configuration of that commit from
the export the resolver made. The volume is then cloned from origin by the name of the
ref, and a name can move between the two: a tag is moved, a branch is pushed to, a
branch is made with the name of the tag. So the clone is detached at the commit the
resolver found, and a clone that cannot be is a failure of the seed, never a volume that
holds other tooling than the one that was built from.

The lines are the ones `rdc_origin_checkout_steps` prints
(`tests/seed_steps_support.py`), run with real git against a real bare repository that
is read over `file://`, so a clone holds what origin advertises and not every object of
the folder.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from gitfixtures import generated_root
from seed_steps_support import origin_checkout_steps, run_steps
from tool_ref_support import CONFIG, CONFIG_FILES, RELEASE, Origin, git, seeded_origin

BRANCH = "feature/pin"


@pytest.fixture
def origin(tmp_path: Path) -> Origin:
    return seeded_origin(tmp_path)


def a_commit(origin: Origin, name: str) -> str:
    """A commit on the clone that pushes to origin, which changes the config folder."""
    return origin.commit(
        {f"{CONFIG}/devcontainer.json": f'{{"name": "{name}"}}\n'.encode()}
    )


def seeded(
    origin: Origin, tmp_path: Path, ref: str, kind: str, commit: str
) -> tuple[str, int, Path]:
    """The steps for `ref` run once; what git said, the exit status and the workspace
    they made."""
    home = generated_root(tmp_path)
    workspace = home / "workspace"
    steps = origin_checkout_steps(
        ref, f"file://{origin.bare}", str(workspace), kind, commit
    )
    done = run_steps(steps, home)
    return done.stderr, done.returncode, workspace


def head_of(workspace: Path) -> str:
    return git(workspace, "rev-parse", "HEAD")


@pytest.mark.parametrize("annotated", [False, True], ids=["lightweight", "annotated"])
def test_a_tag_that_has_not_moved_is_cloned_and_detached_at_its_commit(
    origin: Origin, tmp_path: Path, annotated: bool
) -> None:
    resolved = a_commit(origin, "resolved")
    origin.tag(RELEASE, annotated=annotated)

    stderr, status, workspace = seeded(origin, tmp_path, RELEASE, "tag", resolved)

    assert status == 0, stderr
    assert head_of(workspace) == resolved


def test_a_tag_that_moved_on_to_a_later_commit_is_still_detached_at_the_resolved_one(
    origin: Origin, tmp_path: Path
) -> None:
    resolved = a_commit(origin, "resolved")
    origin.tag(RELEASE)
    later = a_commit(origin, "later")
    origin.tag(RELEASE, at=later)

    stderr, status, workspace = seeded(origin, tmp_path, RELEASE, "tag", resolved)

    assert status == 0, stderr
    assert head_of(workspace) == resolved
    assert head_of(workspace) != later, (
        "the tag now names the later commit, which is not built"
    )


def test_a_branch_made_with_the_name_of_the_tag_does_not_win(
    origin: Origin, tmp_path: Path
) -> None:
    resolved = a_commit(origin, "resolved")
    origin.tag(RELEASE)
    later = a_commit(origin, "later")
    origin.branch(RELEASE, at=later)

    stderr, status, workspace = seeded(origin, tmp_path, RELEASE, "tag", resolved)

    assert status == 0, stderr
    assert head_of(workspace) == resolved, (
        "git clones the branch of that name, not the tag"
    )


def test_a_branch_that_was_pushed_to_is_detached_at_the_resolved_commit(
    origin: Origin, tmp_path: Path
) -> None:
    resolved = a_commit(origin, "resolved")
    origin.branch(BRANCH, at=resolved)
    later = a_commit(origin, "later")
    origin.branch(BRANCH, at=later)

    stderr, status, workspace = seeded(origin, tmp_path, BRANCH, "branch", resolved)

    assert status == 0, stderr
    assert head_of(workspace) == resolved


def test_a_tag_moved_to_history_that_lacks_the_resolved_commit_fails_the_seed(
    origin: Origin, tmp_path: Path
) -> None:
    resolved = a_commit(origin, "resolved")
    origin.tag(RELEASE)
    elsewhere = origin.commit_orphan(CONFIG_FILES)
    origin.tag(RELEASE, at=elsewhere)

    stderr, status, _ = seeded(origin, tmp_path, RELEASE, "tag", resolved)

    assert status != 0, (
        "a volume that holds other tooling than the one built from is not made"
    )
    assert resolved in stderr, stderr


def test_a_commit_is_cloned_by_no_name_and_detached_at_it(
    origin: Origin, tmp_path: Path
) -> None:
    resolved = a_commit(origin, "resolved")
    origin.branch(BRANCH, at=resolved)

    stderr, status, workspace = seeded(origin, tmp_path, resolved, "commit", resolved)

    assert status == 0, stderr
    assert head_of(workspace) == resolved


def test_the_lines_are_one_clone_and_one_detach_for_every_kind_a_commit_is_given() -> (
    None
):
    commit = "c" * 40

    lines = {
        kind: origin_checkout_steps(
            "the-ref", "file:///origin.git", "/workspace", kind, commit
        )
        for kind in ("tag", "branch", "commit")
    }

    assert lines["tag"] == [
        "git -c credential.helper=store clone --branch 'the-ref' 'file:///origin.git' "
        "'/workspace'",
        f"git -C '/workspace' checkout --detach '{commit}'",
    ]
    assert lines["branch"] == lines["tag"]
    assert lines["commit"] == [
        "git -c credential.helper=store clone 'file:///origin.git' '/workspace'",
        f"git -C '/workspace' checkout --detach '{commit}'",
    ]


def test_a_clone_that_pins_no_commit_is_the_one_line_it_always_was() -> None:
    lines = origin_checkout_steps(
        "main", "file:///origin.git", "/workspace", "branch", ""
    )

    assert lines == [
        "git -c credential.helper=store clone --branch 'main' 'file:///origin.git' "
        "'/workspace'"
    ]
