"""The unpushed-work guard: every repository under a workspace, reported by what would
be lost.

A workspace volume is destroyed by `make clean PROFILE=<name>` and by
`make rebuild PROFILE=<name>`, and whatever it holds that exists nowhere else goes with
it. This module finds that work. It walks every directory under a workspace that holds
an entry named `.git`, a directory or a gitfile, so a linked worktree and a submodule
count as repositories and so does every clone under `repos/`, and it reports, for each:

- `UNCOMMITTED`: a change `git status` shows, tracked or not and not ignored. The status
  is asked for every untracked file and every change to a submodule on the command line,
  which outranks the repository's own `status.showUntrackedFiles`,
  `diff.ignoreSubmodules` and `.gitmodules` settings, so what git was configured not to
  show is still reported.
- `NO_UPSTREAM`: a local branch with no upstream, or whose upstream no longer exists.
  Git still names the upstream of a branch whose remote branch was deleted, and there is
  nothing left to compare the branch with.
- `UNPUSHED`: commits that no remote ref contains, found for each local branch and for a
  detached HEAD, whether or not the branch has an upstream. A commit that another remote
  ref holds is not missing from the remote. Commits on a detached HEAD that a local
  branch holds belong to the branch.
- `STASHED`: a `git stash` entry, which lives in the repository alone and goes with the
  volume. A stash is the ref `refs/stash` and its log, so that ref is what is asked, and
  its log lists the entries. `git stash list` is not asked, since it refuses to run in a
  bare repository, which is how a bare clone behind a gitfile is read, and it shows
  nothing once the log has expired although the ref still holds the work.
- `UNPUSHED_TAG`: a tag whose commit no remote-tracking ref contains. The guard reads no
  network, so it cannot ask a remote which tags it holds, and a tag has no upstream: the
  definition comes from local data alone. The commit is the one the tag peels to, so a
  lightweight tag, an annotated one and a tag of a tag are read alike. A tag on a commit
  that a remote-tracking ref contains is not reported, whether or not any remote has the
  tag itself, since nothing local tells one from the other; the commit is held either
  way. A tag that peels to a tree or a blob names no commit, and is not judged. As for
  the branches, a repository with no remote has no remote-tracking ref, so each of its
  tags is reported. Every tag is asked for in one call whatever their number. A clone
  fetches the tags of origin with the rest, so a tag that origin holds on a commit that
  no branch of origin contains is reported in every clone of it.
- `UNCHECKED`: a bare repository that no gitfile under the workspace names as its git
  directory, which has no work tree and may hold commits that no remote has. The `.git`
  of a linked worktree names a folder inside it, which does not count. Git cannot say
  there which commits a remote holds, so the guard does not guess: it reports the
  repository by its path and never calls it pushed. The folder may also be the git
  directory of a clone made with `--separate-git-dir` whose work tree is not under the
  workspace, which holds nothing that is lost, so the report does not say to remove it:
  it says to look at it by hand, and that `ALLOW_UNPUSHED=1` skips the guard.

A bare repository that a `.git` gitfile names is the git directory of the repository
that holds the gitfile, and the repository is the one that is checked: the `.bare` of a
bare clone behind `repos/<name>/.git`, and the folder of a clone made with
`--separate-git-dir`, are read through the gitfile and are not reported on their own. A
bare repository has no work tree, so it has no status, and its branches and its HEAD are
checked as those of any repository are. Its remote-tracking refs are what says which
commits a remote holds, so a bare clone that was never given any holds nothing a remote
is known to have.

What the folder of such a repository holds besides its `.git`, its git directory and the
repositories the walk found in it, at any depth, is reported as `UNCOMMITTED`: no
repository tracks it, and it goes with the volume. A link is an entry and is not
followed, and a folder that holds only empty folders has nothing to lose, so it is not
reported. A folder that only holds a repository is read entry by entry, so a file beside
a linked worktree or a nested clone is named by its path from the folder of the bare
repository. A bare repository is read only through a gitfile. A `.git` that is a folder
or a symlink to one, which git reads as bare, as in a clone whose `core.bare` is true,
has files on disk that no status can show, so the guard cannot look there.

A branch belongs to the repository, not to a worktree, and so do the stash and the tags,
so the branches, the stash and the tags that linked worktrees share are reported once,
for the first of them that is walked. A finding names
the repository path and the names that it is about, never what is in a file. Everything
printed is made printable first, so a commit subject or a file name from a repository
this module does not control cannot drive the terminal of the person who reads it.

It runs inside the container from a file: the command that asks for the check sends a
program on the standard input of `docker exec -i ... python3 -`, and that program
plants this checkout's whole `gd_kit` package and this checkout's copy of this module
beside each other in a temporary tree shaped like the repository, then runs this module
from that file. What runs is the copy in the checkout that asked, and the kit it
imports, never what the container was built with. It imports `gd_kit` through
`_find_the_kit`, a bootstrap that walks up from this file's own location to the
directory that holds `packages/gd-kit/src` and puts that directory on the path, and
ends the run with a non-zero status naming the path it looked for when no directory
above the file holds the kit. It starts git without `GIT_DIR`,
`GIT_WORK_TREE`, `GIT_COMMON_DIR`, `GIT_NAMESPACE` and `GIT_INDEX_FILE`, so a process
that has set one of them cannot turn each folder into the repository that it names, or
have each status read an index that hides a change.

Every git call is given a deadline, `WORKSPACE_GUARD_GIT_TIMEOUT_SECONDS` seconds, or
`DEFAULT_GIT_TIMEOUT_SECONDS` when the variable is not set, since one call that never
answers would otherwise hold the make target that runs the guard for good. A call that
does not answer in time is ended with everything it started, since git runs as the
leader of a process group of its own and the whole group is ended, and the guard ends
with 2, naming the repository and the git subcommand and none of what git had printed.
The variable is a positive whole number: any other value is refused by name before git
is run. `docker exec` carries nothing of the environment of the machine that runs it
into the container, so `devcontainer_config.cli` hands the variable over with `-e`, and
`SETTING_ENV_VARS` names each variable it hands over.

The report is cut at a limit, the number in `WORKSPACE_GUARD_REPORT_LIMIT`, or
`DEFAULT_REPORT_LIMIT` when the variable is not set. Like the deadline it is a positive
whole number. It is applied twice. At most that many findings are printed, so a
workspace of many repositories stays short, and at most that many detail lines are
printed under each finding, so one finding that lists a file for each entry of an
un-ignored dependency folder cannot take the report for itself or push every other
finding out of it. The lines under the line that says everything is clean are cut the
same way. A report that was cut ends with one line that says how many findings and how
many detail lines were left out, the detail lines of the findings left out among them,
and names the variable. The summary of a finding holds the true number of what it
lists, and the verdict does not depend on the cut: the status is that of the findings
found, the first line printed is the first finding or the line that says all is clean,
and a finding of a kind that is found only past the cut is counted in the note and still
makes the status 1.

The exit status says which: 0 when everything is pushed, 1 when something is not, and 2
when the guard could not look: no git, a git call that did not answer in time, a setting
that is not a positive whole number, a folder it cannot read, a workspace with no
repository in it, a repository git does not read as the one in its folder. A workspace
that could not be looked at is never reported as clean.
"""

from __future__ import annotations

import contextlib
import locale
import os
import signal
import sys
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, NoReturn

if TYPE_CHECKING:
    from gd_kit.launch import CompletedProcess

UNCOMMITTED = "uncommitted"
NO_UPSTREAM = "no-upstream"
UNPUSHED = "unpushed"
STASHED = "stashed"
UNPUSHED_TAG = "unpushed-tag"
UNCHECKED = "unchecked"

EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_ERROR = 2


def _find_the_kit() -> None:
    """Put the gd_kit sources on `sys.path`, found from this file's own location.

    Walks up from this file (its `realpath`) to the directory that holds
    `packages/gd-kit/src`, and puts that directory on `sys.path`. The working
    directory and the environment are never read: the kit is found beside this file or
    the run ends.

    Raises:
        SystemExit: no directory above this file holds the kit; the message names the
            path that was looked for.
    """
    tail = os.path.join("packages", "gd-kit", "src")
    directory = os.path.dirname(os.path.realpath(__file__))
    while not os.path.isdir(os.path.join(directory, tail)):
        parent = os.path.dirname(directory)
        if parent == directory:
            raise SystemExit(
                f"workspace_guard.py: no gd_kit beside {os.path.realpath(__file__)}: "
                f"no directory above it holds {tail}"
            )
        directory = parent
    sys.path.insert(0, os.path.join(directory, tail))


_find_the_kit()

# The variable that sets how many seconds one git call may take, the variable that sets
# the most findings, and the most detail lines under a finding, that the report prints,
# and what each is when its variable is not set. `SETTING_ENV_VARS` are the variables of
# the environment of this process that `devcontainer_config.cli` hands to the container.
GIT_TIMEOUT_ENV_VAR = "WORKSPACE_GUARD_GIT_TIMEOUT_SECONDS"
DEFAULT_GIT_TIMEOUT_SECONDS = 60
REPORT_LIMIT_ENV_VAR = "WORKSPACE_GUARD_REPORT_LIMIT"
DEFAULT_REPORT_LIMIT = 50
SETTING_ENV_VARS = (GIT_TIMEOUT_ENV_VAR, REPORT_LIMIT_ENV_VAR)

_GIT = "git"
_GIT_ENTRY = ".git"

# The ref that holds the latest stash, whose log holds every entry.
_STASH_REF = "refs/stash"

# The refs of the tags, and what each is asked for: its ref, then the type and the id of
# the object the ref names, then those of the object it peels to, which are empty for a
# lightweight tag. `*` peels through every tag of a tag, down to the first object that
# is not a tag.
_TAGS_REF = "refs/tags"
_TAG_FIELDS = (
    "%(refname)%09%(objecttype)%09%(objectname)%09%(*objecttype)%09%(*objectname)"
)
_COMMIT = "commit"

# What a bare repository's folder holds that a folder that is not one does not: the
# head, the objects and the refs, with no `.git` around them.
_BARE_HEAD = "HEAD"
_BARE_FOLDERS = ("objects", "refs")

# What `git` is told to read the `.git` of the folder it runs in, a directory or a
# gitfile, and nothing around it.
_OWN_GIT_DIR = f"--git-dir={_GIT_ENTRY}"

# The variables that name the repository, the work tree, the namespace or the index that
# git acts on. Git is started without them, so that what the process around the guard
# has set cannot make every folder the one repository it names, or every status read
# the one index.
_REPOSITORY_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
    "GIT_INDEX_FILE",
)

# What the status is asked for on the command line, which outranks the repository's own
# settings.
_STATUS_ARGUMENTS = (
    "status",
    "--porcelain",
    "--untracked-files=all",
    "--ignore-submodules=none",
)


class GuardError(Exception):
    """A workspace or a repository that could not be inspected, named without any file
    content."""


@dataclass(frozen=True)
class Finding:
    """One thing that would be lost: where, what kind, and the names it is about."""

    repository: str
    kind: str
    summary: str
    details: tuple[str, ...] = ()


@dataclass(frozen=True)
class Report:
    """What was walked under `workspace`, and what was found in it."""

    workspace: str
    repositories: tuple[str, ...]
    findings: tuple[Finding, ...]


@dataclass(frozen=True)
class Settings:
    """What the person who runs the guard can set."""

    git_timeout_seconds: int
    report_limit: int


def _whole_number(text: str) -> int | None:
    """`text` as a number when it is digits and nothing else, and None when it is not:
    no sign, no space, no fraction, no exponent, no digit of another script, and no more
    digits than the interpreter reads."""
    if not (text.isascii() and text.isdecimal()):
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _positive_whole_number(
    variable: str, environment: Mapping[str, str], default: int
) -> int:
    """The positive whole number that `variable` holds in `environment`, `default` when
    it is not set. A variable that is set to nothing is set, and is refused."""
    text = environment.get(variable)
    if text is None:
        return default
    number = _whole_number(text)
    if number is None or number < 1:
        raise GuardError(
            f"{variable} is set to something that is not a positive whole number; set "
            f"it to one, or unset it to use the default of {default}"
        )
    return number


def settings_from(environment: Mapping[str, str]) -> Settings:
    """The settings that `environment` holds, with the defaults for those it does not.

    Raises:
        GuardError: a setting is not a positive whole number, which names the variable.
    """
    return Settings(
        git_timeout_seconds=_positive_whole_number(
            GIT_TIMEOUT_ENV_VAR, environment, DEFAULT_GIT_TIMEOUT_SECONDS
        ),
        report_limit=_positive_whole_number(
            REPORT_LIMIT_ENV_VAR, environment, DEFAULT_REPORT_LIMIT
        ),
    )


def settings_to_hand_on() -> dict[str, str]:
    """Each of `SETTING_ENV_VARS` that the environment of this process holds, with its
    value, one that is set to nothing included.

    This is what `devcontainer_config.cli` hands to the guard in its container, since
    `docker exec` carries none of the environment of this process there. The guard
    refuses a value that is empty by name, which it can only do when it is handed one.
    """
    return {name: os.environ[name] for name in SETTING_ENV_VARS if name in os.environ}


def _subcommand(arguments: Sequence[str]) -> str:
    """The git subcommand of `arguments`: the first word that is not an option, since a
    call may be given `--git-dir=...` before it."""
    return next(word for word in arguments if not word.startswith("-"))


def _as_text(output: bytes) -> str:
    """What the child printed, decoded the way a text-mode child is read: the
    interpreter's preferred encoding, with what it cannot decode replaced."""
    return output.decode(locale.getpreferredencoding(False), errors="replace")


def run_in_own_group(
    argv: Sequence[str], *, env: Mapping[str, str], timeout: int
) -> CompletedProcess[str]:
    """Run `argv` as the leader of a process group of its own, for at most `timeout`
    seconds, and return what it printed.

    The start goes through `gd_kit.launch.launch_background`, which refuses a command
    that is not a sequence of `str` and starts a bare name by the absolute path found
    on `PATH`. The child is started in a session of its own: when the deadline passes,
    the whole group is ended, and the leader is waited for, and the same happens on any
    other way out, since a helper that left the group could hold the pipes open for
    good. What the child printed is decoded as the interpreter's preferred encoding,
    with anything that cannot be decoded replaced, as it was when the child was read
    as text.

    Raises:
        TimeoutExpired: `argv` did not end within `timeout` seconds.
    """
    from gd_kit.launch import PIPE, CompletedProcess, launch_background

    with launch_background(
        argv,
        env=env,
        stdout=PIPE,
        stderr=PIPE,
        start_new_session=True,
    ) as leader:
        try:
            stdout, stderr = leader.communicate(timeout=timeout)
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(leader.pid, signal.SIGKILL)
            leader.wait()
            raise
        return CompletedProcess(
            argv,
            leader.returncode,
            _as_text(stdout),
            _as_text(stderr),
        )


@dataclass(frozen=True)
class Git:
    """`git -C <repository> <arguments>`, each call given `timeout_seconds`."""

    timeout_seconds: int

    def __call__(
        self, repository: str, *arguments: str, accept: tuple[int, ...] = (0,)
    ) -> CompletedProcess[str]:
        """Run git, started without `_REPOSITORY_VARIABLES`.

        Raises:
            GuardError: git could not be run, did not answer in time, or ended with a
                status outside `accept`. A call that did not answer is ended, and the
                message holds none of what git had printed.
        """
        from gd_kit.launch import PROGRAM_NOT_FOUND, TimeoutExpired

        environment = {
            name: value
            for name, value in os.environ.items()
            if name not in _REPOSITORY_VARIABLES
        }
        subcommand = _subcommand(arguments)
        try:
            done = run_in_own_group(
                [_GIT, "-C", repository, *arguments],
                env=environment,
                timeout=self.timeout_seconds,
            )
        except TimeoutExpired:
            raise GuardError(
                f"git {subcommand} did not answer in {repository} within "
                f"{self.timeout_seconds} second(s); set {GIT_TIMEOUT_ENV_VAR} to a "
                "larger number to wait longer"
            ) from None
        except PROGRAM_NOT_FOUND as error:
            raise GuardError(
                f"git could not be run in {repository}: {error}"
            ) from error
        except OverflowError:
            raise GuardError(
                f"{GIT_TIMEOUT_ENV_VAR} is more seconds than this system can wait for"
            ) from None
        except OSError as error:
            raise GuardError(
                f"git could not be run in {repository}: {error}"
            ) from error
        if done.returncode not in accept:
            said = done.stderr.strip().splitlines()
            raise GuardError(
                f"git {subcommand} failed in {repository} (exit {done.returncode}): "
                f"{said[0] if said else 'it said nothing'}"
            )
        return done


def _unreadable(error: OSError) -> NoReturn:
    """The walk's answer to a folder it cannot list: a repository in it would go
    unchecked."""
    raise GuardError(f"cannot read {error.filename}: {error.strerror}")


@dataclass(frozen=True)
class Survey:
    """What a walk of a workspace found: the work trees to check, and the bare
    repositories."""

    repositories: tuple[str, ...]
    bare: tuple[str, ...]


def _is_bare(subfolders: Sequence[str], files: Sequence[str]) -> bool:
    return _BARE_HEAD in files and all(name in subfolders for name in _BARE_FOLDERS)


def survey(workspace: str) -> Survey:
    """Every folder under `workspace`, itself included, that holds a `.git`, parents
    first, and every bare repository.

    A bare repository is a folder that holds `HEAD`, `objects` and `refs` and is not
    inside a `.git`, which the walk does not enter. A folder that holds a `.git` is a
    work tree whatever else it holds. The git directory that a gitfile names is one of
    the bare repositories here, and `scan` tells it from the others.
    """
    if not os.path.isdir(workspace):
        raise GuardError(f"{workspace} is not a directory")
    repositories: list[str] = []
    bare: list[str] = []
    for folder, subfolders, files in os.walk(workspace, onerror=_unreadable):
        subfolders.sort()
        if _GIT_ENTRY in files or _GIT_ENTRY in subfolders:
            repositories.append(folder)
        elif _is_bare(subfolders, files):
            bare.append(folder)
        if _GIT_ENTRY in subfolders:
            subfolders.remove(_GIT_ENTRY)
    return Survey(tuple(repositories), tuple(bare))


def _path_output(done: CompletedProcess[str]) -> str:
    """The path that a git command printed: its output without the newline that ends it,
    and nothing else, so a name that ends in a space is read as it is."""
    return done.stdout.removesuffix("\n")


def _has_gitfile(repository: str) -> bool:
    """Whether the `.git` of this folder is a gitfile, which names a git directory, and
    not a folder."""
    return os.path.isfile(os.path.join(repository, _GIT_ENTRY))


def _is_bare_repository(git: Git, repository: str) -> bool:
    """Whether git reads the repository of this folder as a bare one, which has no work
    tree."""
    answer = git(repository, "rev-parse", "--is-bare-repository").stdout.strip()
    return answer == "true"


def _own_git_dir(git: Git, repository: str) -> str:
    """The real path of the git directory that the `.git` of this folder names.

    The `.git` is read by itself, which git does not hand to the repository around it,
    so a `.git` that is not a repository is an error here and never the answer for the
    one it sits in.
    """
    done = git(repository, _OWN_GIT_DIR, "rev-parse", "--absolute-git-dir")
    return os.path.realpath(_path_output(done))


def _require_repository(git: Git, repository: str) -> None:
    """Fail unless git reads this folder as a repository of its own.

    Git looks for a repository upward from where it is told to run. A `.git` that is not
    one, an empty folder or a gitfile that points nowhere, would send it to the
    repository around it, and the guard would answer for the wrong one.
    """
    top = _path_output(git(repository, "rev-parse", "--show-toplevel"))
    if os.path.realpath(top) != os.path.realpath(repository):
        raise GuardError(
            f"the .git in {repository} is not a repository git reads: it answers with "
            f"{top}"
        )


def _uncommitted(git: Git, repository: str) -> list[Finding]:
    changes = git(repository, *_STATUS_ARGUMENTS).stdout.splitlines()
    if not changes:
        return []
    summary = f"{len(changes)} uncommitted change(s)"
    return [Finding(repository, UNCOMMITTED, summary, tuple(changes))]


def _entries_of(folder: str, prefix: str) -> list[tuple[str, str]]:
    """The entries of `folder` other than a `.git`, each as its path and its name from
    the first folder that was read, last name first so that a stack pops them in
    order."""
    try:
        names = sorted(os.listdir(folder), reverse=True)
    except OSError as error:
        _unreadable(error)
    return [
        (os.path.join(folder, name), f"{prefix}{name}")
        for name in names
        if name != _GIT_ENTRY
    ]


def _holds_a_file_or_link(entry: str) -> bool:
    """Whether `entry` is a file, a link or anything but a folder, or is a folder that
    holds one at any depth. A folder that holds only folders has nothing in it to
    lose."""
    pending = [entry]
    while pending:
        current = pending.pop()
        if os.path.islink(current) or not os.path.isdir(current):
            return True
        try:
            names = os.listdir(current)
        except OSError as error:
            _unreadable(error)
        pending.extend(os.path.join(current, name) for name in names)
    return False


def _stray_entries(folder: str, git_dir: str, walked: Collection[str]) -> list[str]:
    """The entries under `folder` that no repository tracks, each named by its path from
    `folder`, in the order of their path components.

    An entry is skipped when it is the git directory or a repository the walk found: git
    reads those, and a repository is checked on its own. A folder that only holds a
    repository is not one of those, so it is read in turn, and a file beside the
    repository in it is named. A link is one entry and is not followed, since what it
    points at is read where it is. A folder that holds no file and no link at any depth
    is not an entry. The folders are read with a stack of the entries that are left, so
    that no depth of folders is too deep to read.
    """
    stray: list[str] = []
    pending = _entries_of(folder, "")
    while pending:
        entry, name = pending.pop()
        real = os.path.realpath(entry)
        if real == git_dir or real in walked:
            continue
        if any(path.startswith(real + os.sep) for path in walked):
            if not os.path.islink(entry):
                pending.extend(_entries_of(entry, f"{name}/"))
            continue
        if _holds_a_file_or_link(entry):
            stray.append(name)
    return stray


def _beside_a_bare_repository(
    repository: str, git_dir: str, walked: Collection[str]
) -> list[Finding]:
    """The entries of the folder of a bare repository that no repository tracks.

    A bare repository has no work tree, so a file in its folder is in no commit and in
    no status, and `git_dir` is the only thing there that git reads. Everything else is
    reported, except the `.git`, the git directory and every repository the walk found,
    at any depth: a linked worktree and a nested clone are checked on their own.
    """
    stray = _stray_entries(repository, git_dir, walked)
    if not stray:
        return []
    summary = (
        f"{len(stray)} entry(ies) beside a bare repository that no repository tracks"
    )
    return [Finding(repository, UNCOMMITTED, summary, tuple(stray))]


def _exists(git: Git, repository: str, ref: str) -> bool:
    return (
        git(
            repository, "rev-parse", "--verify", "--quiet", ref, accept=(0, 1)
        ).returncode
        == 0
    )


def _in_no_remote_ref(
    git: Git, repository: str, *tips: str, also_not: Sequence[str] = ()
) -> list[str]:
    """One line for each commit of `tips` that no remote ref, and no `also_not`, holds.

    The lines are counted, so `--no-show-signature` is on the command line: a repository
    whose `log.showSignature` is set, as VS Code copies it from the host into a
    container, would otherwise print the verdict on each signed commit as lines of its
    own.
    """
    done = git(
        repository,
        "log",
        "--no-show-signature",
        "--format=%h %s",
        *tips,
        "--not",
        "--remotes",
        *also_not,
    )
    return done.stdout.splitlines()


def _branches(git: Git, repository: str) -> list[Finding]:
    fields = "%(refname)%09%(refname:short)%09%(upstream)%09%(upstream:short)"
    rows = git(
        repository, "for-each-ref", f"--format={fields}", "refs/heads"
    ).stdout.splitlines()
    findings: list[Finding] = []
    for row in rows:
        ref, name, upstream, upstream_name = row.split("\t")
        if not upstream:
            findings.append(
                Finding(repository, NO_UPSTREAM, f"branch {name} has no upstream")
            )
        elif not _exists(git, repository, upstream):
            summary = (
                f"branch {name} has an upstream, {upstream_name}, that no longer exists"
            )
            findings.append(Finding(repository, NO_UPSTREAM, summary))
        commits = _in_no_remote_ref(git, repository, ref)
        if commits:
            summary = (
                f"branch {name} holds {len(commits)} commit(s) that no remote ref "
                "contains"
            )
            findings.append(Finding(repository, UNPUSHED, summary, tuple(commits)))
    return findings


def _stashes(git: Git, repository: str) -> list[Finding]:
    """The finding for the stash of this repository, one detail line for each entry of
    its log, or none when the repository holds no stash.

    The ref is checked first, since the log of a ref that does not exist is an error. A
    ref whose log has expired is still a stash, with no entry to name and so no number
    to give. The summary holds the number of entries, which a report that is cut leaves
    the true value of.
    """
    if not _exists(git, repository, _STASH_REF):
        return []
    log = git(
        repository,
        "reflog",
        "show",
        "--no-show-signature",
        "--format=%gd: %gs",
        _STASH_REF,
    )
    entries = tuple(log.stdout.splitlines())
    held = (
        f"{len(entries)} stash entry(ies)"
        if entries
        else "stashed changes whose log has expired"
    )
    summary = f"{held}, which exist only in this repository"
    return [Finding(repository, STASHED, summary, entries)]


def _tagged_commits(git: Git, repository: str) -> dict[str, str]:
    """The id of the commit each tag of the repository names, by tag name, in the order
    git lists the tags; a tag that names no commit is left out.

    One call lists every tag with the object its ref names and the object it peels to,
    so a lightweight tag and an annotated one are read alike and no call is made for
    each tag.
    """
    listed = git(
        repository, "for-each-ref", f"--format={_TAG_FIELDS}", _TAGS_REF
    ).stdout.splitlines()
    commits: dict[str, str] = {}
    for row in listed:
        ref, kind, named, peeled_kind, peeled = row.split("\t")
        commit = named if kind == _COMMIT else peeled if peeled_kind == _COMMIT else ""
        if commit:
            commits[ref.removeprefix(f"{_TAGS_REF}/")] = commit
    return commits


def _unpushed_tags(git: Git, repository: str) -> list[Finding]:
    """The finding for the tags of this repository whose commit no remote-tracking ref
    contains, one detail line for each tag.

    The commits that some tag reaches and no remote-tracking ref does are listed in one
    call, and each tag is looked up in them. No tag, no call.
    """
    commits = _tagged_commits(git, repository)
    if not commits:
        return []
    held_by_no_remote = set(
        git(repository, "rev-list", "--tags", "--not", "--remotes").stdout.split()
    )
    names = tuple(
        name for name, commit in commits.items() if commit in held_by_no_remote
    )
    if not names:
        return []
    summary = f"{len(names)} tag(s) whose commit no remote ref contains"
    return [Finding(repository, UNPUSHED_TAG, summary, names)]


def _detached(git: Git, repository: str) -> list[Finding]:
    on_a_branch = (
        git(repository, "symbolic-ref", "--quiet", "HEAD", accept=(0, 1)).returncode
        == 0
    )
    if on_a_branch:
        return []
    commits = _in_no_remote_ref(git, repository, "HEAD", also_not=("--branches",))
    if not commits:
        return []
    summary = (
        f"HEAD is detached and holds {len(commits)} commit(s) that no branch or remote "
        "ref contains"
    )
    return [Finding(repository, UNPUSHED, summary, tuple(commits))]


def _unchecked(repository: str) -> Finding:
    """The finding for a bare repository: git cannot say there which commits a remote
    holds."""
    summary = (
        "bare repository that cannot be checked, so what it holds is never called "
        "pushed"
    )
    advice = (
        "the guard cannot look inside it, so look at it by hand: it may be the git "
        "directory of a clone that is already pushed, or a repository that holds work "
        "found nowhere else. ALLOW_UNPUSHED=1 skips this guard"
    )
    return Finding(repository, UNCHECKED, summary, (advice,))


def _shared_git_dir(git: Git, repository: str) -> str:
    """The git directory that linked worktrees of one repository share."""
    common = _path_output(git(repository, "rev-parse", "--git-common-dir"))
    return os.path.realpath(os.path.join(repository, common))


def scan(workspace: str, git_timeout_seconds: int) -> Report:
    """Every repository under `workspace`, and what each holds that exists nowhere else.

    Each git call is given `git_timeout_seconds` to answer.

    Raises:
        GuardError: the workspace has no repository, or one could not be looked at.
    """
    git = Git(git_timeout_seconds)
    found = survey(workspace)
    repositories = found.repositories
    if not repositories and not found.bare:
        raise GuardError(
            f"there is no git repository under {workspace}, so nothing was checked and "
            "nothing can be called safe"
        )
    walked = frozenset(os.path.realpath(path) for path in (*repositories, *found.bare))
    shared_reported: set[str] = set()
    git_dirs_named: set[str] = set()
    findings: list[Finding] = []
    for repository in repositories:
        bare = _has_gitfile(repository) and _is_bare_repository(git, repository)
        if not bare:
            _require_repository(git, repository)
        git_dir = _own_git_dir(git, repository)
        git_dirs_named.add(git_dir)
        if bare:
            findings.extend(_beside_a_bare_repository(repository, git_dir, walked))
        else:
            findings.extend(_uncommitted(git, repository))
        shared = _shared_git_dir(git, repository)
        if shared not in shared_reported:
            shared_reported.add(shared)
            findings.extend(_branches(git, repository))
            findings.extend(_stashes(git, repository))
            findings.extend(_unpushed_tags(git, repository))
        findings.extend(_detached(git, repository))
    findings.extend(
        _unchecked(path)
        for path in found.bare
        if os.path.realpath(path) not in git_dirs_named
    )
    return Report(workspace, repositories, tuple(findings))


def _printable(text: str) -> str:
    return "".join(char if char.isprintable() else "?" for char in text)


def _left_out(findings: int, details: int) -> str:
    """The line that ends a report that was cut: what was left out, and how to see
    it."""
    return (
        f"{findings} finding(s) and {details} detail line(s) left out of this report; "
        f"set {REPORT_LIMIT_ENV_VAR} to a larger number to see them"
    )


def render(report: Report, limit: int) -> str:
    """The report as text: a line for each finding that starts with its repository's
    path, with the details under it.

    At most `limit` findings are printed, and at most `limit` detail lines under each,
    and the line that says everything is clean has its list of repositories cut at
    `limit` as well. A report that was cut ends with a line that counts the findings and
    the detail lines left out, the detail lines of a finding that was left out among
    them. What is printed is cut and the report is not: the findings are those that
    were found, and the first line is the first of them.
    """
    lines: list[str] = []
    findings_left = 0
    details_left = 0
    if report.findings:
        for finding in report.findings[:limit]:
            lines.append(f"{finding.repository}: {finding.summary}")
            lines.extend(f"    {detail}" for detail in finding.details[:limit])
            details_left += max(len(finding.details) - limit, 0)
        for finding in report.findings[limit:]:
            findings_left += 1
            details_left += len(finding.details)
    else:
        lines.append(
            f"every repository under {report.workspace} is clean and pushed "
            f"({len(report.repositories)} checked):"
        )
        lines.extend(f"  {path}" for path in report.repositories[:limit])
        details_left += max(len(report.repositories) - limit, 0)
    if findings_left or details_left:
        lines.append(_left_out(findings_left, details_left))
    return "".join(f"{_printable(line)}\n" for line in lines)


def main(arguments: Sequence[str]) -> int:
    """Check the workspace named by the one argument; print the report, return the exit
    status."""
    if len(arguments) != 1:
        print(
            "workspace-guard takes one argument, the workspace folder to check",
            file=sys.stderr,
        )
        return EXIT_ERROR
    try:
        settings = settings_from(os.environ)
        report = scan(arguments[0], settings.git_timeout_seconds)
    except GuardError as error:
        print(f"workspace-guard: {_printable(str(error))}", file=sys.stderr)
        return EXIT_ERROR
    sys.stdout.write(render(report, settings.report_limit))
    return EXIT_FINDINGS if report.findings else EXIT_CLEAN


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
