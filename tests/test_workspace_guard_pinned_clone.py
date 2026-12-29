"""The unpushed-work guard over the clone a pinned build makes: a tag that no branch
contains.

A profile that pins a `tool_ref` is built from a clone of origin at that ref, whatever
the engine. The seed clones origin, by the name of the ref for a tag or a branch, and
then detaches HEAD at the commit the resolver found (`rdc_origin_checkout_steps` in
`.devcontainer/remote-docker/container.sh`), so the volume holds a detached HEAD. The
guard that `make check` runs, and that `make clean` and `make rebuild` run before they
remove the volume, reads a detached HEAD's commits as unpushed when no remote-tracking
ref and no local branch contains them.

A clone of origin holds every branch of origin as a remote-tracking ref, and every tag
of origin as a tag, which names no remote. So a release tag on a commit that a branch of
origin contains is not unpushed work, and a tag whose commit no branch contains is: the
guard reads no network, so a tag that origin holds on a commit no branch of origin
contains cannot be told from one made here and never pushed. These cases prove it
against two real repositories, an origin and the clone of it, made with real git and the
lines the seed runs, which are the ones the function prints
(`tests/seed_steps_support.py`), and run the guard:

- a tag on `main`: the guard finds nothing, and its exit status is 0;
- a tag that no branch contains: the guard finds the detached HEAD, naming the commit,
  and the tag, naming it, and its exit status is 1, which is why a clean or a rebuild of
  such a container needs `ALLOW_UNPUSHED=1`;
- a clone at a tag that a branch contains, of an origin that also has a tag that no
  branch contains: the guard finds the other tag, since the clone fetched it;
- the first two for the commit form of the seed.

These cases are the proof that `docs/profiles.md` states.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from gd_kit.executables import resolve_executable
from gitfixtures import commit_text, generated_root, init_repo, rev_parse
from profile_select_support import git, subprocess_timeout
from seed_steps_support import origin_checkout_steps, run_steps
from test_workspace_guard import Report, branch_of, guard, pairs, scan

# What the seed names the folder of the clone in the workspace: any one name will do
# here, since the guard reads every repository under the workspace and a name is only
# what a finding calls it.
CLONE_FOLDER = "general-dev"

TAG_ON_A_BRANCH = "release-on-a-branch"
TAG_ON_NO_BRANCH = "release-on-no-branch"
TAG_ONLY_COMMIT_SUBJECT = "a commit that only a tag holds"


class Origin:
    """A repository that stands for origin: a branch with a release tag on it, and a
    commit that no branch holds, which a second tag names unless the case says
    `without_a_tag_no_branch_holds`. Every clone of origin fetches the tags it has."""

    def __init__(
        self, tmp_path: Path, *, without_a_tag_no_branch_holds: bool = False
    ) -> None:
        self.path = generated_root(tmp_path)
        init_repo(self.path)
        commit_text(self.path, "README.md", "seed\n", "seed")
        self.branch = branch_of(self.path)
        git(self.path, "tag", TAG_ON_A_BRANCH)
        self.tag_on_a_branch = rev_parse(self.path, "HEAD")
        git(self.path, "checkout", "--quiet", "--detach")
        self.tag_only = commit_text(
            self.path, "only-the-tag.txt", "x\n", TAG_ONLY_COMMIT_SUBJECT
        )
        if not without_a_tag_no_branch_holds:
            git(self.path, "tag", TAG_ON_NO_BRANCH)
        git(self.path, "checkout", "--quiet", self.branch)


def is_detached(clone: Path) -> bool:
    """True when HEAD of `clone` is not on a branch."""
    done = subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(clone),
            "symbolic-ref",
            "--quiet",
            "HEAD",
        ],
        capture_output=True,
        check=False,
        timeout=subprocess_timeout(),
    )
    return done.returncode != 0


def seeded_workspace(
    origin: Origin, tmp_path: Path, ref: str, kind: str, commit: str
) -> Path:
    """The workspace of a container the seed made: the lines the seed runs, which the
    function that prints them gives, run over a clone of origin read as a URL, as a
    container reads it."""
    workspace = generated_root(tmp_path)
    steps = origin_checkout_steps(
        ref, f"file://{origin.path}", str(workspace / CLONE_FOLDER), kind, commit
    )
    done = run_steps(steps, workspace)
    assert done.returncode == 0, done.stderr
    return workspace


def clone_at_a_tag(origin: Origin, tmp_path: Path, tag: str) -> Path:
    """The workspace of a container seeded as a tag, whose commit the resolver found."""
    return seeded_workspace(
        origin, tmp_path, tag, "tag", rev_parse(origin.path, f"{tag}^{{commit}}")
    )


def clone_at_a_commit(origin: Origin, tmp_path: Path, commit: str) -> Path:
    """The workspace of a container seeded as a commit."""
    return seeded_workspace(origin, tmp_path, commit, "commit", commit)


def exit_status(workspace: Path, capsys: pytest.CaptureFixture[str]) -> int:
    """What `make check` gets from the guard: its exit status over the workspace."""
    status: int = guard().main([str(workspace)])
    capsys.readouterr()
    return status


def test_the_origin_the_cases_use_has_a_tag_a_branch_holds_and_a_tag_none_does(
    tmp_path: Path,
) -> None:
    origin = Origin(tmp_path)

    on_a_branch = git(
        origin.path, "branch", "--contains", origin.tag_on_a_branch
    ).split()
    on_no_branch = git(origin.path, "branch", "--contains", origin.tag_only).split()

    assert origin.branch in on_a_branch
    assert on_no_branch == [], f"the second tag is on {on_no_branch}"
    assert git(origin.path, "rev-parse", TAG_ON_NO_BRANCH).strip() == origin.tag_only


def test_a_clone_at_a_tag_that_a_branch_of_origin_holds_is_clean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    origin = Origin(tmp_path, without_a_tag_no_branch_holds=True)
    workspace = clone_at_a_tag(origin, tmp_path, TAG_ON_A_BRANCH)

    assert is_detached(workspace / CLONE_FOLDER), "a clone at a tag is a detached HEAD"
    report: Report = scan(workspace)

    assert report.findings == ()
    assert exit_status(workspace, capsys) == 0


def test_a_clone_at_a_tag_that_no_branch_holds_reads_as_unpushed_work(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    origin = Origin(tmp_path)
    workspace = clone_at_a_tag(origin, tmp_path, TAG_ON_NO_BRANCH)

    assert is_detached(workspace / CLONE_FOLDER)
    report = scan(workspace)

    assert pairs(report) == [(CLONE_FOLDER, "unpushed"), (CLONE_FOLDER, "unpushed-tag")]
    detached = next(item for item in report.findings if item.kind == "unpushed")
    assert "detached" in detached.summary
    assert any(TAG_ONLY_COMMIT_SUBJECT in detail for detail in detached.details)
    tags = next(item for item in report.findings if item.kind == "unpushed-tag")
    assert tags.details == (TAG_ON_NO_BRANCH,)
    assert exit_status(workspace, capsys) == 1


def test_a_clone_at_a_commit_that_a_branch_of_origin_holds_is_clean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    origin = Origin(tmp_path, without_a_tag_no_branch_holds=True)
    workspace = clone_at_a_commit(origin, tmp_path, origin.tag_on_a_branch)

    assert scan(workspace).findings == ()
    assert exit_status(workspace, capsys) == 0


def test_a_clone_at_a_commit_that_no_branch_holds_reads_as_unpushed_work(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    origin = Origin(tmp_path)
    workspace = clone_at_a_commit(origin, tmp_path, origin.tag_only)

    report = scan(workspace)

    assert pairs(report) == [(CLONE_FOLDER, "unpushed"), (CLONE_FOLDER, "unpushed-tag")]
    assert exit_status(workspace, capsys) == 1


def test_a_tag_of_origin_that_no_branch_holds_is_reported_by_every_clone_that_has_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The clone fetched the tag with the rest, and nothing the clone holds says that
    origin has it, so a clone at a tag that a branch holds reports the other tag: the
    guard errs towards reporting, and `ALLOW_UNPUSHED=1` is the way past it."""
    origin = Origin(tmp_path)
    workspace = clone_at_a_tag(origin, tmp_path, TAG_ON_A_BRANCH)

    report = scan(workspace)

    assert pairs(report) == [(CLONE_FOLDER, "unpushed-tag")]
    (finding,) = report.findings
    assert finding.details == (TAG_ON_NO_BRANCH,)
    assert exit_status(workspace, capsys) == 1
