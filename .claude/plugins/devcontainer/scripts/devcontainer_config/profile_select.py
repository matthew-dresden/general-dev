"""Select the profile a make target acts on, and say what a build needs to know about
it.

A container is built from one profile (`docs/profiles.md`), kept at
`$GD_PROFILES_DIR/profiles/<name>/profile.json` in a private git repository. `resolve`
turns the three inputs a make target is given, `PROFILE`, `GD_PROFILES_DIR` and
`ENGINE`, into a `Selection`: the profile's file and git ref, the git ref its tooling is
pinned to (empty when it pins none), the engine and instance it runs on, and the names
of its container and volumes. `render` prints a selection as the `KEY=VALUE` lines bash
reads, the way `resolve-instance` prints its address block, so the decisions are made
here, in Python with an injected `Runner`, and the shell only reads the answer.

`resolve` refuses, with a failure that names the variable and says how to fix it,
everything a build must not start without, in this order:

- `PROFILE` or `GD_PROFILES_DIR` is not set, or is not a usable value. A profile name
  must follow the grammar of `gd_kit.semver`, not be reserved and not end in `-claude`
  (decision D18, which `gd_kit.profile.validate.name_problems` enforces for every check
  of a name), and it is checked first, so no path is built from a name that could leave
  the profiles folder. Every problem with the inputs is reported together, so one run
  says all of what is missing.
- `GD_PROFILES_DIR` is not a directory inside a git repository, since the profile's ref
  and the guard below come from git.
- The profile does not exist (the failure lists the ones that do), or is not valid (the
  failure lists every problem, as `make profile-check` does).
- `ENGINE` names a different engine from the profile's, since one run addresses one
  engine.
- The profile's own folder has uncommitted changes, or commits that are not pushed,
  unless `FORCE` is `1`. Only `profiles/<name>/` is looked at, so a change to another
  profile does not count. The container records the profile's ref, and a ref that does
  not describe the file the build read would be a false record. The guard also refuses a
  profile file that git does not show as changed and that is still not the committed
  one: a file that `.gitignore` hides, or that carries a skip-worktree or
  assume-unchanged flag.
- The profile's folder has no commit, since there is no ref to record, which `FORCE`
  does not change.

The ref is the last commit that touched `profiles/<name>/` (decision D23), which is the
commit the guard checked, so it is on origin whenever the guard passed. A commit that
touches another profile alone is not that commit. The ref is the highest
`profiles/<name>/vX.Y.Z` tag on that commit when there is one.

`locate` is the part of that which only reads: the inputs, the clone, the file and its
validity. A command that reads the profile and records nothing from it,
`profile-validate` and the copy `profile-init` makes, stops there, so it sees the file
as it stands whatever git says of it, and `resolve` is `locate` with the engine and the
guard added. `name_input_problems` is the one check of a name that a variable holds, for
`PROFILE` and for the `FROM` of `profile-init`.

`known_profiles`, `refused_profiles` and `profile_rows` serve the listing. The rows
merge the profiles the repository holds with the containers the engines report, so a
profile with no container is `absent` and a container whose profile file is gone is an
`unknown profile`. A folder that holds a `profile.json` under a name the schema refuses
is a row of its own, `name refused`, with the problems `name_problems` gives for the
name, so a profile that cannot be built is not missing from the listing. The rows are
for display: `resolve` and `locate` refuse a refused name whatever the listing shows.

Nothing here prints a value. A profile holds names only, and a name that looks like a
credential is quoted as `<redacted>` wherever a message repeats it.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from gd_kit.profile import Profile, load_profile
from gd_kit.profile.model import ENGINE_LOCAL
from gd_kit.profile.redaction import credential_kind, quoted
from gd_kit.profile.validate import name_problems
from gd_kit.runner import CommandError, Runner, run, subprocess_runner
from gd_kit.semver import Release, parse_version

from devcontainer_config import containers, repo

# The environment variables a make target is selected by, named once for every reader.
PROFILES_DIR_ENV = "GD_PROFILES_DIR"
PROFILE_ENV = "PROFILE"
ENGINE_ENV = "ENGINE"
FORCE_ENV = "FORCE"

# What a profile name is asked for, which finishes the sentence "Name the profile to
# ..." when the variable is not set: the selection acts on it, `profile-init` copies it
# or creates it.
PURPOSE_ACT_ON = "act on"
PURPOSE_COPY = "copy"
PURPOSE_CREATE = "create"

# The value of `FORCE` that means it: the shell tests `[ "${FORCE:-0}" != "1" ]`, so
# this does too.
FORCE_ON = "1"

# Where a profile lives under the profiles repository, and the folder its tags are named
# for.
PROFILES_FOLDER = "profiles"
PROFILE_FILENAME = "profile.json"
_TAG_VERSION_MARKER = "v"

# What a row says in place of a container's state.
ABSENT = "absent"
NAME_REFUSED = "name refused"
UNKNOWN_PROFILE = "unknown profile"
UNREACHABLE = "unreachable"

# The names a commit is printed as: SHA-1 or SHA-256, in lower-case hexadecimal.
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

# What `git log` is told so that the settings of the person who runs it do not change
# what it prints: the verdict on a signed commit (`log.showSignature`), the names that
# point at a commit (`log.decorate`) and color (`color.ui`). The command line outranks
# the configuration. A command that only names a commit is plumbing (`rev-list`), which
# reads none of them.
_PLAIN_LOG = ("--no-show-signature", "--no-decorate", "--no-color")


class ProfileSelectError(RuntimeError):
    """The selection cannot be used. The message says what is wrong and how to fix
    it."""


@dataclass(frozen=True)
class Selection:
    """What a build needs to know about the profile it was asked to build.

    The container and volume names are derived from the pinned project name and the
    profile, by the functions of `repo` that the override configuration reads too, so
    they cannot disagree.

    `profile_ref` is the commit of the profile's own folder, and `tool_ref` is the git
    ref the profile pins the container's tooling to: the profile's text of it, and empty
    when the profile pins none, so a build that reads the key tells a pinned profile
    from one that is not. The two are named apart because they are two things.
    """

    profile: str
    profile_file: Path
    profile_ref: str
    tool_ref: str
    engine: str
    instance: str

    @property
    def project_name(self) -> str:
        return repo.PROJECT_NAME

    @property
    def container_name(self) -> str:
        return repo.container_name(self.profile)

    @property
    def workspace_volume(self) -> str:
        return repo.workspace_volume(self.profile)

    @property
    def claude_volume(self) -> str:
        return repo.claude_volume(self.profile)

    def keys(self) -> tuple[tuple[str, str], ...]:
        """Every key and its value, in the order they are printed.

        `INSTANCE` is empty for a profile on the local engine, so a caller that reads
        the lines replaces whatever instance its environment held with the profile's own
        answer.
        """
        return (
            ("PROJECT_NAME", self.project_name),
            ("PROFILE", self.profile),
            ("PROFILE_FILE", str(self.profile_file)),
            ("PROFILE_REF", self.profile_ref),
            ("TOOL_REF", self.tool_ref),
            ("ENGINE", self.engine),
            ("INSTANCE", self.instance),
            ("CONTAINER_NAME", self.container_name),
            ("WORKSPACE_VOLUME", self.workspace_volume),
            ("CLAUDE_VOLUME", self.claude_volume),
        )


def render(selection: Selection) -> str:
    """The `KEY=VALUE` lines of `selection`, one per line, each ended by a newline."""
    return "".join(f"{key}={value}\n" for key, value in selection.keys())


# ---------------------------------------------------------------------------
# the inputs
# ---------------------------------------------------------------------------


def _profiles_dir_problems(profiles_dir: str | None) -> list[str]:
    """What is wrong with the value of `GD_PROFILES_DIR` itself, before any path is
    read.

    A variable that is set to nothing is as good as one that is not set: make passes
    `PROFILE=` through as an empty value.
    """
    if not profiles_dir:
        return [
            f"ERROR: {PROFILES_DIR_ENV} is not set\n"
            "It is the root of the git repository that holds your profiles, where a "
            "profile is\n"
            f"{PROFILES_FOLDER}/<name>/{PROFILE_FILENAME}. Set it in the environment, "
            f"for example:\n  export {PROFILES_DIR_ENV}=<path to your profiles "
            "repository>"
        ]
    if not profiles_dir.isprintable():
        return [
            f"ERROR: {PROFILES_DIR_ENV} holds a control character\n"
            "It is printed back as part of a KEY=VALUE line, so a newline or another "
            "character "
            "that does not print cannot be in it."
        ]
    return []


def name_input_problems(variable: str, value: str | None, purpose: str) -> list[str]:
    """What is wrong with the value of a variable that names a profile, before a path is
    built.

    `variable` is the one the message names, `PROFILE` or the `FROM` of `profile-init`,
    and `purpose` finishes the sentence "Name the profile to ..." for a variable that is
    not set. The name is checked against the one grammar `gd_kit` holds, so a name that
    could leave the profiles folder never reaches a path.
    """
    if not value:
        return [
            f"ERROR: {variable} is not set\nName the profile to {purpose}: "
            f"{variable}=<name>"
        ]
    return [
        f"ERROR: {variable} is not usable: {problem}\n"
        "A profile name is the name of its folder in the profiles repository."
        for problem in name_problems(value)
    ]


def _root_of(profiles_dir: str) -> Path:
    """The absolute path of `GD_PROFILES_DIR`, so what is printed does not depend on the
    cwd."""
    return Path(os.path.abspath(profiles_dir))


def _checked_inputs(
    profiles_dir: str | None, profile: str | None, variable: str, purpose: str
) -> tuple[Path, str]:
    """The absolute `GD_PROFILES_DIR` and the profile name `variable` holds, once both
    are usable.

    Every problem with either is in the one failure, so a run says all of what is
    missing.

    Raises:
        ProfileSelectError: either value is not set or not usable.
    """
    profile_problems = name_input_problems(variable, profile, purpose)
    directory_problems = _profiles_dir_problems(profiles_dir)
    if not profile and profiles_dir and not directory_problems:
        profile_problems.append(_available(_root_of(profiles_dir)))
    problems = [*profile_problems, *directory_problems]
    # A value that is None or empty is a problem, so the two tests below only tell the
    # type checker what `problems` already guarantees.
    if problems or not profile or not profiles_dir:
        raise ProfileSelectError("\n".join(problems))
    return _root_of(profiles_dir), profile


def _unreadable(folder: Path, error: OSError) -> ProfileSelectError:
    """The failure for a folder the disk refuses to read: it names the folder, as given,
    and the variable.

    The name of a folder a person chose is printed as it is only when `shown_name` says
    so, so a caller that names an entry of the profiles folder gives the entry as that
    function shows it.
    """
    return ProfileSelectError(
        f"ERROR: cannot read {folder}: {error.strerror or type(error).__name__}\n"
        f"{PROFILES_DIR_ENV} is the root of the profiles repository, which holds "
        f"{PROFILES_FOLDER}/<name>/{PROFILE_FILENAME}. Make the folder readable and "
        f"the folders above it searchable, or point {PROFILES_DIR_ENV} at your "
        "profiles repository."
    )


def _mode_of(path: Path) -> int | None:
    """The mode the disk reports for `path`, or None when nothing is there.

    Nothing is there when the name is not (`FileNotFoundError`) or a part of the path
    that should be a folder is not one (`NotADirectoryError`). Any other refusal is
    raised as the `OSError` it is, because it says nothing of whether the path exists.

    `Path.is_file`, `Path.is_dir` and `Path.exists` are not used for a path whose
    refusal has to be reported, because what they do with one depends on the Python
    version: a permission error is raised before Python 3.14, so an `except OSError`
    around them reports it, and from 3.14 any `OSError` is read as "not there", so the
    same code goes on as if the path were absent. A folder with no search permission
    holds a file that cannot be looked up, which is not the same as a file that is not
    there.
    """
    try:
        return path.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None


def is_file(path: Path) -> bool:
    """Whether `path` is a regular file: no when nothing is there, an error when the
    disk refuses.

    This is the one look-up of a file that every check of a path a person controls
    shares, so each reports a refusal the same way on every Python version (see
    `_mode_of`).

    Raises:
        OSError: the disk refuses to look `path` up (a permission error, a loop of
            links, a name that is too long), so whether it is a file is not known.
    """
    mode = _mode_of(path)
    return mode is not None and stat.S_ISREG(mode)


def _is_directory(folder: Path) -> bool:
    """Whether `folder` is a directory: no when nothing is there, a failure when the
    disk refuses.

    A root with no search permission has a `profiles` folder that cannot be looked up,
    which is not the same as one that is not there (see `_mode_of`).

    Raises:
        ProfileSelectError: the disk refuses to look `folder` up.
    """
    try:
        mode = _mode_of(folder)
    except OSError as error:
        raise _unreadable(folder, error) from error
    return mode is not None and stat.S_ISDIR(mode)


def _require_directory(root: Path) -> None:
    if not _is_directory(root):
        raise ProfileSelectError(
            f"ERROR: {PROFILES_DIR_ENV}={quoted(str(root))} is not a directory"
        )


def _is_usable(name: str) -> bool:
    """Whether the schema accepts `name` as the name of a profile."""
    return not name_problems(name)


def _folders_holding_a_profile_file(
    folder: Path, *, usable_name: bool
) -> tuple[str, ...]:
    """The entries of `folder` that hold a `profile.json`, sorted by name, among those
    whose name the schema accepts (`usable_name`) or among those whose name it refuses.

    The entries of the other kind are not looked into, so a folder that cannot be
    searched is only a failure for the question that is about it.

    Raises:
        ProfileSelectError: the disk refuses to list `folder` or to look inside an entry
            of the kind asked for, and the failure names the one it refused, with the
            name of an entry as `shown_name` prints it.
    """
    try:
        entries = sorted(
            (
                entry
                for entry in folder.iterdir()
                if _is_usable(entry.name) == usable_name
            ),
            key=lambda entry: entry.name,
        )
    except OSError as error:
        raise _unreadable(folder, error) from error
    names: list[str] = []
    for entry in entries:
        try:
            holds_a_profile = is_file(entry / PROFILE_FILENAME)
        except OSError as error:
            raise _unreadable(folder / shown_name(entry.name), error) from error
        if holds_a_profile:
            names.append(entry.name)
    return tuple(names)


def _names_in(folder: Path) -> tuple[str, ...]:
    """The profiles in `folder`, sorted: folders that follow the name grammar and hold a
    file.

    Raises:
        ProfileSelectError: the disk refuses to list `folder` or to look inside an entry
            of it whose name follows the grammar.
    """
    return _folders_holding_a_profile_file(folder, usable_name=True)


def _refused_in(folder: Path) -> tuple[str, ...]:
    """The folders in `folder`, sorted, that hold a `profile.json` under a name the
    schema refuses.

    Raises:
        ProfileSelectError: the disk refuses to list `folder` or to look inside an entry
            of it whose name the schema refuses.
    """
    return _folders_holding_a_profile_file(folder, usable_name=False)


def _holds(root: Path, name: str) -> bool:
    """Whether the `profiles` folder of `root` has a profile folder named exactly
    `name`.

    The folder is listed and not looked up by path, because a disk that folds case would
    answer `mixed` with a folder called `Mixed`, a name the grammar forbids, where a
    disk that keeps case reports no such profile.
    """
    folder = root / PROFILES_FOLDER
    return _is_directory(folder) and name in _names_in(folder)


def _profiles_folder(profiles_dir: str | None) -> Path:
    """The `profiles` folder of the repository `GD_PROFILES_DIR` names, once it is known
    to be there.

    Raises:
        ProfileSelectError: the variable is not set or not a usable value, is not a
            directory, holds no `profiles` folder, or the disk refuses to look the root
            or the `profiles` folder up.
    """
    problems = _profiles_dir_problems(profiles_dir)
    if problems or not profiles_dir:  # the second test is what `problems` already says
        raise ProfileSelectError("\n".join(problems))
    root = _root_of(profiles_dir)
    _require_directory(root)
    folder = root / PROFILES_FOLDER
    if not _is_directory(folder):
        raise ProfileSelectError(
            f"ERROR: {folder} does not exist\n"
            f"{PROFILES_DIR_ENV} is the root of the profiles repository, which holds "
            f"{PROFILES_FOLDER}/<name>/{PROFILE_FILENAME}."
        )
    return folder


def _available(root: Path) -> str:
    """A line that says which profiles `root` holds, for a failure that names one that
    is not."""
    folder = root / PROFILES_FOLDER
    names = _names_in(folder) if _is_directory(folder) else ()
    if names:
        return f"Available profiles: {', '.join(names)}"
    return f"{folder} holds no {PROFILE_FILENAME} yet."


def known_profiles(profiles_dir: str | None) -> tuple[str, ...]:
    """The names of the profiles `GD_PROFILES_DIR` holds, sorted.

    A folder is a profile when its name follows the profile grammar and it holds
    `profile.json`; whether the file is valid is `resolve`'s question, so a profile that
    is not valid is still listed. A folder that holds a `profile.json` under a name the
    schema refuses is not a profile: `refused_profiles` names those.

    Raises:
        ProfileSelectError: the variable is not set or not a usable value, is not a
            directory, holds no `profiles` folder, or the disk refuses to look the root
            or the `profiles` folder up or to list the latter.
    """
    return _names_in(_profiles_folder(profiles_dir))


def known_profiles_from_environment() -> tuple[str, ...]:
    """`known_profiles` for the `GD_PROFILES_DIR` the process environment holds."""
    return known_profiles(os.environ.get(PROFILES_DIR_ENV))


def refused_profiles(profiles_dir: str | None) -> tuple[str, ...]:
    """The folder names under `GD_PROFILES_DIR` that hold a `profile.json` and that the
    schema refuses as the name of a profile, sorted.

    These are the folders `known_profiles` leaves out, and `name_problems` says why for
    each. A folder with no `profile.json` is not one, whatever it is called.

    Raises:
        ProfileSelectError: what `known_profiles` raises, and the disk refuses to look
            inside a folder whose name the schema refuses, since whether it holds a
            `profile.json` is then not known.
    """
    return _refused_in(_profiles_folder(profiles_dir))


def refused_profiles_from_environment() -> tuple[str, ...]:
    """`refused_profiles` for the `GD_PROFILES_DIR` the process environment holds."""
    return refused_profiles(os.environ.get(PROFILES_DIR_ENV))


def shown_name(name: str) -> str:
    """`name` as a message or a table prints it: as it is, unless it holds a character
    that does not print, which is quoted, or looks like a credential, which is withheld
    (`quoted`).

    A name a person chose is printed back in a listing, and a folder that the schema
    refuses may be named anything.
    """
    if name.isprintable() and credential_kind(name) is None:
        return name
    return quoted(name)


# ---------------------------------------------------------------------------
# git
# ---------------------------------------------------------------------------


def _git(runner: Runner, root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """`git -C <root> <args>`; a git that cannot start is a named failure, any exit is
    returned."""
    try:
        return run(runner, ["git", "-C", str(root), *args])
    except CommandError as error:
        raise ProfileSelectError(str(error)) from error


def _first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[0] if lines else "no message"


# What git answers, as the first line of its message, for a folder that is in no
# repository: this text alone, or followed by a parenthesis that says how far it looked.
# Any other first line is git refusing to work in the folder for another reason (another
# user owns it, or a `.git` file points nowhere, which git words as `...repository:
# <path>`), and is reported as git said it.
_NOT_A_REPOSITORY_ANSWER = "fatal: not a git repository"


def _require_git_repository(runner: Runner, root: Path) -> None:
    """Refuse a root that git does not work in, naming the cause the disk or git gives.

    Git cannot work in a folder the disk will not search, and saying that the folder is
    not a repository would send a person to point the variable at the clone they already
    have. The same goes for a clone that git refuses for another reason, so what git
    said is reported then.

    Raises:
        ProfileSelectError: the disk refuses to look up the `profiles` folder of `root`,
            git says `root` is not inside a repository, or git refuses to work in it and
            says why.
    """
    toplevel = _git(runner, root, "rev-parse", "--show-toplevel")
    if toplevel.returncode == 0:
        return
    # raises when the disk, and not git, is the cause
    _is_directory(root / PROFILES_FOLDER)
    said = _first_line(toplevel.stderr)
    if said != _NOT_A_REPOSITORY_ANSWER and not said.startswith(
        f"{_NOT_A_REPOSITORY_ANSWER} ("
    ):
        raise ProfileSelectError(
            f"ERROR: git will not work in {PROFILES_DIR_ENV}={quoted(str(root))}\n"
            f"git said: {said}\n"
            "A container records the git ref of its profile and a build refuses a "
            "profile that is "
            "not committed and pushed, so git has to work in the profiles repository.\n"
            "Fix what git reports, then run the command again."
        )
    raise ProfileSelectError(
        f"ERROR: {PROFILES_DIR_ENV}={quoted(str(root))} is not inside a git "
        "repository\n"
        "A container records the git ref of its profile and a build refuses a profile "
        "that is not committed and pushed, so the profiles repository must be a "
        "clone.\n"
        f"Point {PROFILES_DIR_ENV} at the root of that clone."
    )


def _refuse_a_file_that_is_not_the_committed_one(
    runner: Runner, root: Path, name: str
) -> None:
    """Refuse a profile file that git shows no change in and that is not the committed
    one.

    `git status` never lists a file that `.gitignore` hides, and it skips a file that
    carries a skip-worktree or assume-unchanged flag, so a clean status does not say the
    file read is the one at HEAD. The content hash of the file is compared with the blob
    HEAD holds at that path.

    Raises:
        ProfileSelectError: the file is not at HEAD, or differs from it, or git cannot
            say.
    """
    path = f"{PROFILES_FOLDER}/{name}/{PROFILE_FILENAME}"
    way_out = (
        f"Commit and push it, or build deliberately anyway: {FORCE_ENV}={FORCE_ON}"
    )
    # `HEAD:./<path>` is relative to the folder git is run in, which may be below the
    # root of the repository, as `status -- <pathspec>` is.
    committed = _git(runner, root, "rev-parse", "--verify", "--quiet", f"HEAD:./{path}")
    if committed.returncode != 0:
        raise ProfileSelectError(
            f"ERROR: {path} is not committed\n"
            "Git has no such file at HEAD, as when .gitignore hides it, and the "
            "container "
            "records the profile's git ref, which does not hold this file.\n" + way_out
        )
    held = _git(runner, root, "hash-object", "--", path)
    if held.returncode != 0:
        raise ProfileSelectError(
            f"ERROR: cannot read the content hash of {path}\ngit said: "
            f"{_first_line(held.stderr)}"
        )
    if held.stdout.strip() != committed.stdout.strip():
        raise ProfileSelectError(
            f"ERROR: {path} differs from the committed file although git status shows "
            "no change\n"
            "A skip-worktree or assume-unchanged flag hides an edit from git status, "
            "and a symbolic link is not the file committed. The container records the "
            "profile's git "
            "ref, which does not describe this file.\n" + way_out
        )


def _is_detached(runner: Runner, root: Path) -> bool:
    """Whether HEAD of the profiles repository names a commit and no branch."""
    return _git(runner, root, "symbolic-ref", "--quiet", "HEAD").returncode != 0


def _no_upstream_advice(runner: Runner, root: Path) -> str:
    """What to do about commits that cannot be compared with an upstream: give the
    branch one.

    A detached HEAD has no branch to give one, and `git push --set-upstream origin HEAD`
    fails there, so the advice is to check a branch out first.
    """
    force = f"build deliberately anyway: {FORCE_ENV}={FORCE_ON}"
    if _is_detached(runner, root):
        return (
            "The profiles repository is on a detached HEAD, which has no upstream: "
            "check out a branch (git -C <repository> checkout <branch>), push it with "
            f"git -C <repository> push --set-upstream origin <branch>, or {force}"
        )
    return (
        "Give the branch an upstream (git -C <repository> push --set-upstream origin "
        "HEAD), "
        f"or {force}"
    )


def _refuse_unsaved_changes(runner: Runner, root: Path, name: str) -> None:
    """Refuse when `profiles/<name>/` has changes that are uncommitted or commits not
    pushed.

    Raises:
        ProfileSelectError: there are such changes, or git cannot say whether there are,
            which it cannot for a branch with no upstream.
    """
    pathspec = f"{PROFILES_FOLDER}/{name}/"
    way_out = (
        f"Commit and push it, or build deliberately anyway: {FORCE_ENV}={FORCE_ON}"
    )
    status = _git(runner, root, "status", "--porcelain", "--", pathspec)
    if status.returncode != 0:
        raise ProfileSelectError(
            f"ERROR: cannot read the git status of {pathspec}\n"
            f"git said: {_first_line(status.stderr)}"
        )
    if status.stdout.strip():
        changes = "\n".join(
            f"  {line}" for line in status.stdout.rstrip("\n").splitlines()
        )
        raise ProfileSelectError(
            f"ERROR: {pathspec} has uncommitted changes\n{changes}\n"
            "The container records the profile's git ref, which does not describe "
            "these changes.\n" + way_out
        )
    _refuse_a_file_that_is_not_the_committed_one(runner, root, name)
    ahead = _git(
        runner,
        root,
        "log",
        "--oneline",
        *_PLAIN_LOG,
        "@{upstream}..HEAD",
        "--",
        pathspec,
    )
    if ahead.returncode != 0:
        raise ProfileSelectError(
            f"ERROR: cannot tell whether the commits of {pathspec} are pushed\n"
            f"git said: {_first_line(ahead.stderr)}\n"
            + _no_upstream_advice(runner, root)
        )
    if ahead.stdout.strip():
        commits = "\n".join(f"  {line}" for line in ahead.stdout.strip().splitlines())
        raise ProfileSelectError(
            f"ERROR: {pathspec} has commits that are not pushed\n{commits}\n"
            "The container records the profile's git ref, which others cannot fetch "
            "until it is pushed.\nPush them, or build deliberately anyway: "
            f"{FORCE_ENV}={FORCE_ON}"
        )


def _profile_commit(runner: Runner, root: Path, name: str) -> str:
    """The last commit that touched `profiles/<name>/`: the commit the guard checked.

    It is not HEAD. The guard looks at the profile's own folder, so a commit that
    touches only another profile can be unpushed while the guard passes, and the ref a
    container records must be one that a clone elsewhere can fetch.

    Raises:
        ProfileSelectError: git cannot answer, or no commit touched the folder.
    """
    pathspec = f"{PROFILES_FOLDER}/{name}/"
    last = _git(runner, root, "rev-list", "-1", "HEAD", "--", pathspec)
    commit = last.stdout.strip()
    if last.returncode != 0:
        raise ProfileSelectError(
            f"ERROR: cannot read the last commit of {pathspec}\n"
            f"git said: {_first_line(last.stderr)}\n"
            "The profiles repository needs at least one commit."
        )
    if not commit:
        raise ProfileSelectError(
            f"ERROR: {pathspec} has no commit yet, so there is no ref to record\n"
            "A container records the commit that holds its profile, and no commit "
            f"holds this folder. {FORCE_ENV}={FORCE_ON} does not change that. Commit "
            "the profile:\n"
            f"  git -C <repository> add {pathspec}\n"
            "  git -C <repository> commit"
        )
    if _COMMIT.fullmatch(commit) is None:
        raise ProfileSelectError(
            f"ERROR: cannot read the last commit of {pathspec}\ngit said: not a commit"
        )
    return commit


def _profile_ref(runner: Runner, root: Path, name: str) -> str:
    """The highest `profiles/<name>/vX.Y.Z` tag on the profile's commit, else the commit
    itself."""
    commit = _profile_commit(runner, root, name)
    prefix = f"{PROFILES_FOLDER}/{name}/{_TAG_VERSION_MARKER}"
    tags = _git(runner, root, "tag", "--points-at", commit, "--list", f"{prefix}*")
    if tags.returncode != 0:
        raise ProfileSelectError(
            f"ERROR: cannot list the tags on the commit of {PROFILES_FOLDER}/{name}/\n"
            f"git said: {_first_line(tags.stderr)}"
        )
    versions = [
        version
        for tag in tags.stdout.split()
        if tag.startswith(prefix)
        and (version := parse_version(tag.removeprefix(prefix)))
    ]
    if versions:
        return Release(prefix, max(versions)).tag
    return commit


# ---------------------------------------------------------------------------
# resolve
# ---------------------------------------------------------------------------


def _unknown_profile(root: Path, name: str) -> ProfileSelectError:
    return ProfileSelectError(
        f"ERROR: no profile named {quoted(name)} under "
        f"{root / PROFILES_FOLDER}\n{_available(root)}"
    )


def _engine_disagreement(
    name: str, profile_engine: str, instance: str | None, engine: str
) -> str:
    runs_on = (
        f"the local engine ({quoted(profile_engine)})"
        if instance is None
        else f"the remote instance {quoted(profile_engine)}"
    )
    return (
        f"ERROR: {ENGINE_ENV}={quoted(engine)} disagrees with the profile "
        f"{quoted(name)}\n"
        f'The profile runs on {runs_on}, its "engine" field, and {ENGINE_ENV} names '
        f"{quoted(engine)}. One run addresses one engine.\n"
        f"Unset {ENGINE_ENV}, or set it to {quoted(profile_engine)}."
    )


@dataclass(frozen=True)
class Located:
    """A profile found in the profiles repository: the repository, the file and what it
    holds."""

    root: Path
    path: Path
    profile: Profile


def locate(
    *,
    profiles_dir: str | None,
    profile: str | None,
    variable: str = PROFILE_ENV,
    purpose: str = PURPOSE_ACT_ON,
    runner: Runner = subprocess_runner,
) -> Located:
    """The valid profile `profile` names under `GD_PROFILES_DIR`, or the failure that
    says why.

    This is what `resolve` starts from, and it asks nothing about the state of the
    profile's folder in git or about an engine: a caller that only reads the file,
    `profile-validate` and the copy `profile-init` makes, sees the file as it stands.
    `variable` and `purpose` say which variable the name came from, for the message of a
    name that is not set or not usable.

    Raises:
        ProfileSelectError: an input is missing or unusable, the directory is not a git
            repository, the root or the `profiles` folder cannot be read, or the profile
            does not exist.
        ProfileError: the profile file is not valid; the error lists every problem.
    """
    root, name = _checked_inputs(profiles_dir, profile, variable, purpose)
    _require_directory(root)
    _require_git_repository(runner, root)
    if not _holds(root, name):
        raise _unknown_profile(root, name)
    path = root / PROFILES_FOLDER / name / PROFILE_FILENAME
    loaded = load_profile(path)
    if loaded.name != name:
        raise ProfileSelectError(
            f"ERROR: the folder {quoted(name)} holds a profile called "
            f"{quoted(loaded.name)}\n"
            f"A profile is named by the folder that holds {PROFILE_FILENAME}, not by a "
            "link to another folder. Name the profile by its own folder."
        )
    return Located(root, path, loaded)


def locate_from_environment(runner: Runner = subprocess_runner) -> Located:
    """`locate` for the `PROFILE` and `GD_PROFILES_DIR` the process environment
    holds."""
    environment = os.environ
    return locate(
        profiles_dir=environment.get(PROFILES_DIR_ENV),
        profile=environment.get(PROFILE_ENV),
        runner=runner,
    )


def resolve(
    *,
    profiles_dir: str | None,
    profile: str | None,
    engine: str | None,
    force: bool,
    runner: Runner = subprocess_runner,
) -> Selection:
    """The `Selection` for `PROFILE`, `GD_PROFILES_DIR` and `ENGINE`, or the failure
    that says why.

    `engine` is the caller's `ENGINE`, if it set one, and must agree with the profile;
    the selection's engine is always the profile's. `force` skips the guard against an
    uncommitted or unpushed profile, and nothing else.

    Raises:
        ProfileSelectError: an input is missing or unusable, the directory is not a git
            repository, the profile does not exist, the engine disagrees, the guard
            refuses, or git cannot answer.
        ProfileError: the profile file is not valid; the error lists every problem.
    """
    located = locate(profiles_dir=profiles_dir, profile=profile, runner=runner)
    root, path, loaded = located.root, located.path, located.profile
    name = loaded.name
    instance = loaded.engine.instance
    profile_engine = ENGINE_LOCAL if instance is None else instance
    if engine and engine != profile_engine:
        raise ProfileSelectError(
            _engine_disagreement(name, profile_engine, instance, engine)
        )
    if not force:
        _refuse_unsaved_changes(runner, root, name)
    return Selection(
        profile=name,
        profile_file=path,
        profile_ref=_profile_ref(runner, root, name),
        tool_ref=loaded.tool_ref or "",
        engine=profile_engine,
        instance="" if instance is None else instance,
    )


def resolve_from_environment(
    runner: Runner = subprocess_runner, *, allow_unsaved: bool = False
) -> Selection:
    """`resolve` for the `PROFILE`, `GD_PROFILES_DIR`, `ENGINE` and `FORCE` the process
    holds.

    These are the variables a make target is given. `FORCE` skips the guard only when it
    is exactly `1`, as the shell's own test does.

    `allow_unsaved` is for a target that acts on a container that exists and builds or
    pushes nothing from the profile file: it skips the same guard, and nothing else,
    because such a target records no ref for an edit to falsify. It leaves `FORCE`
    alone, which also decides what the container script's own guards do.
    """
    environment = os.environ
    return resolve(
        profiles_dir=environment.get(PROFILES_DIR_ENV),
        profile=environment.get(PROFILE_ENV),
        engine=environment.get(ENGINE_ENV),
        force=allow_unsaved or environment.get(FORCE_ENV) == FORCE_ON,
        runner=runner,
    )


# ---------------------------------------------------------------------------
# the rows
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProfileRow:
    """A profile or a container as `profile-list` shows it. A field that does not apply
    is None.

    `state` is the container's state, or `absent` for a profile with no container,
    `unknown profile` for a container whose profile file is gone, or `unreachable` for
    an engine that could not answer. A folder whose name the schema refuses is a
    `RefusedProfileRow`.
    """

    profile: str | None
    state: str
    engine: str | None
    container: str | None
    ref: str | None


@dataclass(frozen=True)
class RefusedProfileRow(ProfileRow):
    """A folder that holds a `profile.json` under a name the schema refuses.

    Its `state` is `name refused`, no engine, container or ref applies, and `profile` is
    the folder's name as `shown_name` prints it. `problems` is what `name_problems`
    says of the name, the text every other check of a name gives.
    """

    problems: tuple[str, ...]


def _refused_row(name: str) -> RefusedProfileRow:
    return RefusedProfileRow(
        shown_name(name), NAME_REFUSED, None, None, None, tuple(name_problems(name))
    )


def profile_rows(
    known: Collection[str],
    refused: Collection[str],
    engines: Sequence[containers.EngineContainers],
) -> list[ProfileRow]:
    """One row per container, one per profile that has none and one per folder with a
    name the schema refuses, by profile name.

    A container belongs to a known profile when its `devcontainer.profile` label names
    one, and is an `unknown profile` when the label names none that exists or is
    missing, as on a container built before profiles. A profile is `absent` when no
    answering engine holds a container for it: an engine that could not answer is a row
    of its own, after the rest, because nothing can be said about what it holds. Rows of
    one profile keep the order of the engines. A folder in `refused` is not a profile,
    so no container belongs to it: it is a `name refused` row of its own.
    """
    present: list[ProfileRow] = []
    found: set[str] = set()
    unreachable: list[ProfileRow] = []
    for engine in engines:
        if engine.containers is None:
            unreachable.append(ProfileRow(None, UNREACHABLE, engine.engine, None, None))
            continue
        for container in engine.containers:
            profile = container.profile or None
            state = UNKNOWN_PROFILE
            if profile is not None and profile in known:
                found.add(profile)
                state = container.state
            present.append(
                ProfileRow(
                    profile, state, engine.engine, container.name, container.ref or None
                )
            )
    absent = [
        ProfileRow(name, ABSENT, None, None, None)
        for name in sorted(set(known) - found)
    ]
    by_profile = sorted(
        [*present, *absent, *(_refused_row(name) for name in refused)],
        key=lambda row: (row.profile is None, row.profile or ""),
    )
    return [*by_profile, *unreachable]
