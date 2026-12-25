"""Hook content, installation and push-range derivation for a git repository.

`hook_body` renders both the pre-commit and the pre-push hook from one template, each
carrying an authorship marker naming this module, so `install_hooks` can tell its own
work apart from a developer's own hook later. Each hook does one thing, `exec make
<target>`, so a repository needs only those two make targets and nothing else from this
package: pre-commit execs `make hooks-run`, and pre-push execs `make hooks-run-push`, a
different target, because it has to scan a range that only pre-push knows. The hook also
names, in a comment, the make target that installed it. That target is the repository's
own, so the kit does not name it: it is a parameter (`install_target`) of every function
that renders or compares a hook. The name ends up in a line of a shell script, so one
that is not a plain target name is refused before anything is written.
`ranges_from_push_refs` reads git's own pre-push stdin contract, one `<local ref> <local
sha> <remote ref> <remote sha>` line per ref being pushed, and turns it into the
`<a>..<b>` ranges `gd_kit.secrets_scan.scan_range` understands.

Two of git's four fields carry a signal beyond "a ref moved": an all-zero local object
id means the ref is being deleted, so there is nothing to scan; an all-zero remote
object id means the remote has never seen this branch, so there is no single remote
object to subtract. The correct range for that case is every commit reachable from the
local tip that is not already reachable from some remote-tracking ref this repository
knows about, not every commit reachable from the local tip outright, which would re-scan
a new branch's entire inherited history on its first push. That base is the merge base
of the local tip with every local remote-tracking ref together: a commit derived that
way is, by construction, an ancestor of every one of those refs, so excluding its
ancestors never excludes a commit that is not, in fact, already on some remote. When
this repository knows no remote-tracking ref at all, or shares no ancestry with any of
them, nothing is provably already pushed, and the base falls back to the empty tree
object id, the "nothing to diff against" idiom `gd_kit.gitcmd.empty_tree_object_id`
derives, because two-dot range syntax needs a real revision on its left side and the
empty tree is exactly that. That fallback is deliberately the conservative direction: it
scans more than strictly necessary rather than risking a skip, because the first push of
a branch is precisely the one carrying the most unreviewed history.

`install_hooks` renders the expected content for both hooks and writes only what is not
already there, which is what makes a second install idempotent instead of an
unconditional rewrite. It refuses to overwrite a hook that does not carry a known
authorship marker: a developer's own pre-commit hook is their work, and clobbering it to
install a security control is the kind of surprise that gets the control uninstalled.
The marker lines known to one call are a closed set, each a whole line and exactly as
written: the one this module writes, and the earlier marker lines the caller gives
(`earlier_markers`, `--earlier-marker`), so that a hook an earlier writer left behind is
upgraded rather than refused. The kit knows no earlier writer of its own and names no
consumer: which names earlier releases of a repository used is that repository's to say.
A marker the caller gives is one non-blank line with no line break, or it is refused
before anything is written, since an empty one would match the blank lines of any hook.
A marker is not recognized by its shape: another tool's `# Written by <module>; do not
hand-edit.` line, an indented copy of ours, or a line with anything added is not ours,
and the hook that holds it stays untouched. `hooks_status` answers the same "does this
match" question without writing, so a drift check cannot itself introduce drift. A hook
already on disk is not guaranteed to be valid UTF-8, it is a developer's own file until
the marker says otherwise, so both functions read it through `_read_hook_text`, which
turns an undecodable file into a `GitHooksError` instead of letting a bare
`UnicodeDecodeError` escape, and a hook path the disk refuses to look up into one that
names the refusal, since a hook that cannot be looked up is not one that is absent.

The subprocess wrapper and the empty-tree derivation are not reimplemented here: both
are `gd_kit.gitcmd`, parameterized by `error_type`, so this module's failures come back
as `GitHooksError`. That includes the merge-base call, whose "no common ancestor" exit
code is the one outcome `run_git` is told to tolerate.

The module is also a command, `python3 -m gd_kit.githooks`, so a repository calls the
kit and writes no glue. `install --install-target <target>` writes the hooks, `check
--install-target <target>` reports which hooks still match what `install` would write,
and `pre-push` reads git's pre-push standard input, derives each range and scans it with
every generic detector the kit ships. `--root` names the repository and defaults to the
one the working directory is in. An exit of 0 is clean, 1 is a finding or a drifted
hook, and 2 is a command that could not run, with `ERROR:` and a remedy on standard
error.

The hooks are written under `.git/hooks`, but git runs the hooks of `core.hooksPath`
when that is set, wherever it is set: the repository's configuration, the user's or the
system's, or `GIT_CONFIG_COUNT` and its keys and values in the environment of the
process. Then the installed hooks run only if the hooks of that directory run them, and
no file can say whether they do: a commit guard's launchers run the repository's own
hooks from their own code, so reading a script for a path would call a working
arrangement broken. `install` and `check` therefore ask git, with `git rev-parse
--git-path hooks`, which directory it runs, and when that is not `.git/hooks` they print
one note, after their usual output, naming the directory, where `core.hooksPath` is set
(`git config --show-origin`) and what to do about it. The note names where `install`
writes, and offers to point `core.hooksPath` there, only where `.git` is a directory. In
a linked worktree or a submodule `.git` is a file, `core.hooksPath` may be unset, and
git runs the hooks of the repository that holds it, so the note names that directory
alone. The note is information: `install` writes where it always did, the exit status is
the one the command would have had, and a git that cannot answer is an error that names
what git said, raised before anything is written.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from gd_kit import pathlook, secrets_scan
from gd_kit.gitcmd import END_OF_OPTIONS, empty_tree_object_id, repository_root, run_git

# The order `install_hooks` writes hooks in and `hooks_status` reports on;
# also the order the former Makefile inline loop used, preserved here so
# nothing downstream observes a change in ordering.
HOOK_NAMES: tuple[str, ...] = ("pre-commit", "pre-push")

# The make target each hook execs. Keyed by hook name rather than inferred
# from it, so adding a third hook later is one entry here, not a naming
# convention every caller has to guess at.
_HOOK_TARGETS: dict[str, str] = {
    "pre-commit": "hooks-run",
    "pre-push": "hooks-run-push",
}

# The module that writes hooks, named once: the marker line below is built from it, and
# so is the refusal that names it.
_MODULE_NAME = "gd_kit.githooks"

# Named once and reused by both `hook_body` (to write it) and `install_hooks` (to
# recognize it on an existing file), so the two never drift into checking for different
# text.
_AUTHOR_MARKER = f"# Written by {_MODULE_NAME}; do not hand-edit."


def _require_marker_lines(earlier_markers: tuple[str, ...]) -> None:
    """Refuse an `earlier_markers` that is not a tuple of one-line, non-blank markers.

    A marker is compared against whole lines of a hook, so one that is empty or only
    whitespace would match the blank lines of any hook, and one that holds a line break
    could match no line at all. Only a tuple is accepted: a string is a sequence of
    one-character markers, and a sequence that can be read only once, a generator for
    one, would be used up here before the hooks are compared.

    Raises:
        GitHooksError: if `earlier_markers` is not a tuple, or a marker in it is not a
            string, or not a single line (by `str.splitlines`, which is how a hook is
            split into lines) with something other than whitespace in it.
    """
    if not isinstance(earlier_markers, tuple):
        raise GitHooksError(
            "ERROR: earlier markers must be a tuple of lines, not "
            f"{type(earlier_markers).__name__}\n"
            "A string would be read as one marker for each character, and a "
            "generator would be used up by this check before the hooks are compared.\n"
            "Pass a tuple as `earlier_markers`, one whole marker line for each "
            "earlier writer."
        )
    for marker in earlier_markers:
        if not isinstance(marker, str):
            raise GitHooksError(
                f"ERROR: earlier marker {marker!r} is not a string\n"
                "A marker is the text of one line of a hook.\n"
                "Pass each earlier marker in `earlier_markers` as a string."
            )
        if marker.splitlines() != [marker] or not marker.strip():
            raise GitHooksError(
                f"ERROR: earlier marker {marker!r} is not one non-blank line\n"
                "A marker is recognized as a whole line of a hook, so one that is "
                "empty or only whitespace would match the blank lines of any hook, "
                "and one with a line break could match no line.\n"
                "Pass each earlier marker as the exact text of one line, without a "
                "line break, in `earlier_markers` or after `--earlier-marker`."
            )


def _carries_a_known_marker(text: str, earlier_markers: tuple[str, ...]) -> bool:
    """Whether some whole line of `text` is the marker this module writes or one of
    `earlier_markers`.

    The known markers are a closed set, compared against whole lines exactly. Nothing
    else qualifies, however much it resembles one, because a foreign tool's hook is not
    ours to overwrite.
    """
    known = {_AUTHOR_MARKER, *earlier_markers}
    return any(line in known for line in text.splitlines())


_HOOK_TEMPLATE = (
    "#!/usr/bin/env sh\n"
    f"{_AUTHOR_MARKER}\n"
    '# Installed by "make {install_target}". Runs the same checks "make {target}" '
    "runs.\n"
    "exec make {target}\n"
)

# What a make target name the caller supplies may be. The name is written into a comment
# line of a shell script, so it starts with a letter or a digit, which also keeps it
# from reading as an option, and holds only characters that can neither end the comment
# nor change the line's meaning.
_TARGET_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# The setting that moves the directory git runs hooks from, and the two ways `git
# config --show-origin` names where a value was set: `file:<path>` for a configuration
# file, and `command line:` for `-c` and for GIT_CONFIG_COUNT with its keys and values.
_HOOKS_PATH_SETTING = "core.hooksPath"
_FILE_ORIGIN_PREFIX = "file:"
_COMMAND_LINE_ORIGIN = "command line:"

# `git config --get` exits with this when the setting is not set at all: an answer, not
# a failure.
_CONFIG_NOT_SET_EXIT_CODE = 1

# git pads an unset object id with zeros to the hash algorithm's length (40
# for SHA-1, 64 for SHA-256); matching on "one or more zero digits" instead
# of a hard-coded length is what makes this work under either.
_ZERO_OBJECT_ID = re.compile(r"^0+$")

_PUSH_REF_FIELD_COUNT = 4

# `git merge-base`'s own exit code when the named commits share no common
# ancestor at all, a valid non-error result (see `_not_on_any_remote_base`):
# the one outcome `run_git` is told to tolerate, every other failure raising.
_MERGE_BASE_NO_COMMON_ANCESTOR_EXIT_CODE = 1


class GitHooksError(RuntimeError):
    """Raised when hook content cannot be rendered, installed, or reported on.

    Every raise site in this module names what it was doing and what the
    operator should do about it, the same `ERROR:` / remediation shape
    `gd_kit.secrets_scan.SecretScanError` uses, so a caller (a CLI) can
    convert either into an exit code and a message the same way.
    """


def _require_target_name(install_target: str) -> None:
    """Refuse an `install_target` that is not a plain make target name.

    Raises:
        GitHooksError: if `install_target` does not match `_TARGET_NAME`.
    """
    if _TARGET_NAME.fullmatch(install_target) is None:
        raise GitHooksError(
            f"ERROR: install target {install_target!r} is not a make target name\n"
            "The hook names the target that installed it in a comment line of a shell "
            "script, so the name must start with a letter or a digit and hold only "
            "letters, digits, '.', '_' and '-'.\n"
            "Pass the name of the make target that runs the install."
        )


def hook_body(hook_name: str, *, install_target: str) -> str:
    """The full text of the `hook_name` hook, rendered from one shared template.

    Both `pre-commit` and `pre-push` come from `_HOOK_TEMPLATE`, differing
    only in which make target they exec; nothing about the
    shebang, the authorship marker, or the installed-by comment can drift
    between the two, because there is only one place either is written.
    `install_target` is the repository's make target that installs the hooks,
    named in the installed-by comment; the kit does not name it.

    Raises:
        GitHooksError: if `hook_name` is not one of `HOOK_NAMES`, or if
            `install_target` is not a plain make target name.
    """
    _require_target_name(install_target)
    target = _HOOK_TARGETS.get(hook_name)
    if target is None:
        raise GitHooksError(
            f"ERROR: unknown hook name: {hook_name!r}\n"
            f"hook_body only renders content for {', '.join(HOOK_NAMES)}.\n"
            "Pass one of those names, or add the new hook to HOOK_NAMES and "
            "_HOOK_TARGETS together before calling this again."
        )
    return _HOOK_TEMPLATE.format(install_target=install_target, target=target)


def _hooks_dir(root: Path) -> Path:
    """Where hooks live under `root`; the one place both callers derive this path."""
    return root / ".git" / "hooks"


def _read_hook_text(path: Path, *, then: str) -> str | None:
    """`path`'s decoded text if it exists, `None` if it does not.

    Both `install_hooks` and `hooks_status` need "read whatever hook is
    already on disk, if any, as text", differing only in what the operator
    does once the file is out of the way (`then`, the end of the remediation
    sentence); that shape lives here once so a hook that is not valid UTF-8 --
    a developer's own hook is under no obligation to be one -- becomes a
    `GitHooksError` naming the file and a remedy in exactly one place, not
    two, and never an unhandled `UnicodeDecodeError`.

    Raises:
        GitHooksError: if `path` is one the disk refuses to look up (a hooks folder
            this user may not search, a name too long), which is not a hook that is
            absent; or if `path` exists but its content cannot be decoded as UTF-8.
    """
    try:
        present = pathlook.is_file(path)
    except OSError as exc:
        raise GitHooksError(
            f"ERROR: cannot look up {path}\n"
            f"The OS reported: {exc}\n"
            f"{pathlook.remedy_for(exc, path.parent)}, then {then}."
        ) from exc
    if not present:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise GitHooksError(
            f"ERROR: {path} is not valid UTF-8\n"
            f"The existing content of {path} could not be decoded: {exc}\n"
            f"Move {path} aside or remove it yourself, then {then}."
        ) from exc


def install_hooks(
    root: Path, *, install_target: str, earlier_markers: tuple[str, ...] = ()
) -> tuple[Path, ...]:
    """Write both hooks under `root`'s `.git/hooks`, executable; the paths written.

    `install_target` is the repository's make target that runs this install:
    the hooks name it, and the remedies below tell the operator to re-run it.
    `earlier_markers` are the marker lines an earlier writer of these hooks put in
    them, each a whole line, so that a hook that writer left behind is upgraded; the kit
    knows none of its own.

    Idempotent: a hook already holding exactly the content
    `hook_body` would render is left untouched rather than rewritten, so a
    second install leaves byte-identical content and a byte-identical
    mtime.

    Refuses to overwrite a hook that carries neither this module's authorship marker
    nor one of `earlier_markers` (see the module docstring): a hook this module never
    wrote is a developer's own work, not this control's to replace.

    Raises:
        GitHooksError: if `install_target` is not a plain make target name; if
            `earlier_markers` is not a tuple of one-line, non-blank markers; if
            `.git/hooks` cannot be created or written to; if a hook's path is one
            the disk refuses to look up; if an existing hook's content cannot be
            decoded as UTF-8; or if an existing hook's content carries no known
            authorship marker.
    """
    _require_marker_lines(earlier_markers)
    bodies = {
        name: hook_body(name, install_target=install_target) for name in HOOK_NAMES
    }
    hooks_dir = _hooks_dir(root)
    try:
        hooks_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise GitHooksError(
            f"ERROR: cannot create {hooks_dir}\n"
            f"install_hooks needs this directory to exist and be writable, and "
            f"the OS reported: {exc}\n"
            f"Confirm {root} is a git checkout with a writable .git directory, "
            "then retry."
        ) from exc

    written: list[Path] = []
    for hook_name in HOOK_NAMES:
        expected = bodies[hook_name]
        path = hooks_dir / hook_name
        existing = _read_hook_text(path, then=f"re-run 'make {install_target}'")
        if existing is not None:
            if existing == expected:
                written.append(path)
                continue
            if not _carries_a_known_marker(existing, earlier_markers):
                raise GitHooksError(
                    f"ERROR: {path} was not written by {_MODULE_NAME}\n"
                    "install_hooks refuses to overwrite a hook it did not author, "
                    "in case it is a developer's own hook.\n"
                    "A hook an earlier writer left behind is upgraded when that "
                    "writer's marker line is given: `earlier_markers`, or after "
                    "`--earlier-marker` on the command line.\n"
                    f"Otherwise move {path} aside or remove it yourself, then re-run "
                    f"'make {install_target}'."
                )
        try:
            path.write_text(expected, encoding="utf-8")
            path.chmod(0o755)
        except OSError as exc:
            raise GitHooksError(
                f"ERROR: cannot write {path}\n"
                f"install_hooks needs to write this file and make it executable, "
                f"and the OS reported: {exc}\n"
                f"Confirm {hooks_dir} is writable, then retry."
            ) from exc
        written.append(path)
    return tuple(written)


def hooks_status(root: Path, *, install_target: str) -> dict[str, bool]:
    """Whether each hook under `root` currently matches what `install_hooks` would
    write.

    `install_target` is the one `install_hooks` is given: the hook text names
    it, so a hook installed under another target counts as drifted.

    Read-only: this never writes, so running it to look for
    drift cannot itself introduce drift. A missing hook counts as not
    matching, the same as one whose content has been edited. It takes no earlier
    markers, because a hook that carries one is not what `install_hooks` would write
    and so reads as drift.

    Raises:
        GitHooksError: if `install_target` is not a plain make target name, if a
            hook's path is one the disk refuses to look up, or if an existing hook's
            content cannot be decoded as UTF-8.
    """
    hooks_dir = _hooks_dir(root)
    status: dict[str, bool] = {}
    for hook_name in HOOK_NAMES:
        expected = hook_body(hook_name, install_target=install_target)
        existing = _read_hook_text(hooks_dir / hook_name, then="check again")
        status[hook_name] = existing is not None and existing == expected
    return status


def _directory_git_runs_hooks_from(root: Path) -> Path:
    """The directory git runs the hooks of `root` from, resolved.

    Asked of git, never read out of a configuration file: `git rev-parse --git-path
    hooks` applies `core.hooksPath` from every place it can be set and prints a relative
    path relative to its working directory, which `run_git` makes `root`, so the same
    base git itself resolves it against.

    Raises:
        GitHooksError: if the `git` binary is not on PATH, or if git cannot answer, for
            example because the configuration it reads is malformed.
    """
    stdout = run_git(
        ["rev-parse", "--git-path", "hooks"],
        root=root,
        error_type=GitHooksError,
        not_installed_message=lambda: (
            "ERROR: git is not installed\n"
            f"The hooks check needs the git binary to ask which directory runs the "
            f"hooks of {root} and none was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        ),
        failure_message=lambda stderr: (
            f"ERROR: cannot find the directory git runs the hooks of {root} from\n"
            f"'git rev-parse --git-path hooks' reported: {stderr}\n"
            f"Fix the git configuration it names ({_HOOKS_PATH_SETTING} is the "
            "setting that moves the hooks directory), then retry. Nothing was written."
        ),
    )
    return (root / os.fsdecode(stdout).removesuffix("\n")).resolve()


def _hooks_path_origin(root: Path) -> str | None:
    """Where `git config --show-origin` says `core.hooksPath` is set, as git prints it;
    `None` when the setting is not set.

    The setting can be unset while git still runs another directory, in a linked
    worktree for one, so an unset setting is an answer and not an error.

    Raises:
        GitHooksError: if the `git` binary is not on PATH, or if git cannot read the
            configuration.
    """
    stdout = run_git(
        ["config", "-z", "--show-origin", "--get", _HOOKS_PATH_SETTING],
        root=root,
        error_type=GitHooksError,
        tolerated_exit_code=_CONFIG_NOT_SET_EXIT_CODE,
        not_installed_message=lambda: (
            "ERROR: git is not installed\n"
            f"The hooks check needs the git binary to ask where {_HOOKS_PATH_SETTING} "
            f"is set for {root} and none was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        ),
        failure_message=lambda stderr: (
            f"ERROR: cannot find where {_HOOKS_PATH_SETTING} is set for {root}\n"
            f"'git config --show-origin --get {_HOOKS_PATH_SETTING}' reported: "
            f"{stderr}\n"
            "Fix the git configuration it names, then retry. Nothing was written."
        ),
    )
    if stdout is None:
        return None
    return os.fsdecode(stdout.split(b"\0", 1)[0])


def _describe_origin(origin: str, root: Path) -> str:
    """A `--show-origin` origin as words: a file named by its absolute path, the
    environment of this process, or what git printed for a source this module does not
    know."""
    if origin == _COMMAND_LINE_ORIGIN:
        return "set through the environment of this process"
    if origin.startswith(_FILE_ORIGIN_PREFIX):
        return f"set in {root / origin.removeprefix(_FILE_ORIGIN_PREFIX)}"
    return f"set in {origin}"


def _installs_under_dot_git(root: Path) -> bool:
    """Whether `install_hooks` writes to `.git/hooks` of `root`: `.git` is a directory.

    In a linked worktree or a submodule `.git` is a file, so there is no such directory
    and `install_hooks` cannot write to it. A `.git` the disk refuses to look up counts
    as no directory, by design and the same on every Python (`os.path.isdir` answers no
    for any refusal): the note then leaves out where install writes, which drops a
    claim and adds none.
    """
    return os.path.isdir(root / ".git")


def _alternatives(options: Sequence[str]) -> str:
    """`options` as one phrase: `a`, `a or b`, or `a, b, or c`."""
    *others, last = options
    if not others:
        return last
    if len(others) == 1:
        return f"{others[0]} or {last}"
    return f"{', '.join(others)}, or {last}"


def _hooks_path_note(root: Path) -> str | None:
    """One note saying which hooks directory git runs, or `None` when it is the one
    `install_hooks` writes to.

    The two are compared resolved, so a `core.hooksPath` that spells `.git/hooks`
    another way (relative, or through a symlink) is the same directory and earns no
    note. The note says what is so and what follows from it: that git runs another
    directory, where the setting comes from when it is set, that the hooks installed
    elsewhere run only if the hooks of that directory run them, and what to do about it.
    It says where `install_hooks` writes, and offers to point the setting there, only
    where `.git` is a directory, and offers to unset the setting only when it is set. It
    never reads the hooks of that directory, so it says neither that they are broken nor
    that they work.

    Raises:
        GitHooksError: if git cannot say which directory it runs, or where the setting
            is set.
    """
    git_runs = _directory_git_runs_hooks_from(root)
    written = _hooks_dir(root)
    if git_runs == written.resolve():
        return None
    origin = _hooks_path_origin(root)
    writes = _installs_under_dot_git(root)
    first = f"note: git runs the hooks of {git_runs}"
    lines = [f"{first}, not those of {written}." if writes else f"{first}."]
    if origin is not None:
        lines.append(f"{_HOOKS_PATH_SETTING} is {_describe_origin(origin, root)}.")
    installed = (
        f"The hooks that install writes to {written}"
        if writes
        else "Hooks installed in any other directory"
    )
    lines.append(f"{installed} run only if the hooks of {git_runs} run them.")
    remedies: list[str] = []
    if origin is not None:
        if writes:
            remedies.append(f"point {_HOOKS_PATH_SETTING} at .git/hooks")
        remedies.append("unset it")
    remedies.append(f"make the hooks of {git_runs} run the installed ones")
    lines.append(f"To change that, {_alternatives(remedies)}.")
    return "\n".join(lines)


def _remote_tracking_object_ids(root: Path) -> tuple[str, ...]:
    """The object id of every local remote-tracking ref under `root`, in git's own
    order.

    Reads `git for-each-ref refs/remotes/`: exactly the refs a prior `git
    fetch` (or `git clone`) has made this repository aware of. A ref this
    repository has never fetched contributes nothing, which is deliberate
    (see `_not_on_any_remote_base`): this function answers "what does this
    checkout already know is on some remote", not "what actually is."

    Raises:
        GitHooksError: if the `git` binary is not on PATH, or if git cannot
            list refs under `root`.
    """
    stdout = run_git(
        ["for-each-ref", "--format=%(objectname)", "refs/remotes/"],
        root=root,
        error_type=GitHooksError,
        not_installed_message=lambda: (
            "ERROR: git is not installed\n"
            f"ranges_from_push_refs needs the git binary to list remote-tracking "
            f"refs under {root} and none was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        ),
        failure_message=lambda stderr: (
            f"ERROR: cannot list remote-tracking refs under {root}\n"
            f"'git for-each-ref refs/remotes/' reported: {stderr}\n"
            "Run this from inside a git checkout, or pass the checkout root "
            "explicitly instead of relying on discovery."
        ),
    )
    text = stdout.decode("utf-8")
    return tuple(line for line in text.splitlines() if line)


def _not_on_any_remote_base(
    root: Path, local_sha: str, remote_ids: tuple[str, ...]
) -> str:
    """The base for a range covering only commits absent from every known remote ref.

    `remote_ids` is every local remote-tracking ref's object id
    (`_remote_tracking_object_ids`), passed in rather than looked up here so
    one push touching several new branches asks git for that list once, not
    once per ref.

    When `remote_ids` is empty, this repository knows of no remote-tracking
    ref at all, so nothing is provably already pushed; the base is the
    empty tree, so the range covers every commit reachable from `local_sha`
    (see the module docstring's "err toward scanning more" rule).
    Otherwise the base is `git merge-base local_sha <every remote id>`: a
    commit that is, by construction, an ancestor of `local_sha` and of
    every remote-tracking ref together, so excluding its ancestors can
    never exclude a commit that is not in fact already on some remote. If
    `local_sha` shares no ancestor with the remote refs at all -- `git
    merge-base` itself exits 1 for that, not an error -- nothing is
    provably shared either, and the same empty-tree fallback applies.

    Raises:
        GitHooksError: if the `git` binary is not on PATH, or if git fails
            to compute a merge base for a reason other than "no common
            ancestor".
    """
    if not remote_ids:
        return empty_tree_object_id(root, error_type=GitHooksError)
    stdout = run_git(
        ["merge-base", END_OF_OPTIONS, local_sha, *remote_ids],
        root=root,
        error_type=GitHooksError,
        tolerated_exit_code=_MERGE_BASE_NO_COMMON_ANCESTOR_EXIT_CODE,
        not_installed_message=lambda: (
            "ERROR: git is not installed\n"
            "ranges_from_push_refs needs the git binary to derive the "
            f"not-on-any-remote base for {local_sha} under {root} and none "
            "was found on PATH.\n"
            "Install git and ensure it is on PATH, then retry."
        ),
        failure_message=lambda stderr: (
            f"ERROR: cannot derive the not-on-any-remote base for {local_sha} under "
            f"{root}\n"
            f"'git merge-base' reported: {stderr}\n"
            "Confirm the local and remote-tracking refs both exist in this "
            "repository, for example with 'git rev-parse <ref>', then retry."
        ),
    )
    if stdout is None:
        return empty_tree_object_id(root, error_type=GitHooksError)
    return stdout.decode("utf-8").strip()


def ranges_from_push_refs(stdin_text: str, root: Path) -> tuple[str, ...]:
    """One `<a>..<b>` scan-able range per ref in `stdin_text` that is not a delete.

    `stdin_text` is exactly what git's pre-push hook contract puts on
    stdin: one `<local ref> <local sha> <remote ref> <remote sha>` line per
    ref being pushed. For an ordinary update this yields
    `<remote sha>..<local sha>`; for a ref the remote has never seen (an
    all-zero remote object id) it yields the not-on-any-remote form instead
    (`_not_on_any_remote_base`, see the module docstring), because there is
    no single remote object to subtract; for a deleted ref (an all-zero
    local object id) it yields nothing, because there is no local tip to
    scan. Several refs in one push yield one range per ref, in the order
    git supplied them; the remote-tracking refs this
    repository knows about are looked up at most once per call, reused for
    every all-zero-remote line in the same push.

    Raises:
        GitHooksError: if any non-blank line does not split into exactly
            four whitespace-separated fields.
    """
    ranges: list[str] = []
    remote_ids: tuple[str, ...] | None = None
    for line_number, raw_line in enumerate(stdin_text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        tokens = line.split()
        if len(tokens) != _PUSH_REF_FIELD_COUNT:
            raise GitHooksError(
                f"ERROR: malformed push-ref line {line_number}: {raw_line!r}\n"
                "ranges_from_push_refs expects git's pre-push hook contract: "
                "four whitespace-separated fields per line, '<local ref> "
                "<local sha> <remote ref> <remote sha>'.\n"
                "This text comes from git itself on stdin; report this as a "
                "bug rather than editing it by hand."
            )
        _local_ref, local_sha, _remote_ref, remote_sha = tokens
        if _ZERO_OBJECT_ID.match(local_sha):
            continue
        if _ZERO_OBJECT_ID.match(remote_sha):
            if remote_ids is None:
                remote_ids = _remote_tracking_object_ids(root)
            base = _not_on_any_remote_base(root, local_sha, remote_ids)
        else:
            base = remote_sha
        ranges.append(f"{base}..{local_sha}")
    return tuple(ranges)


# --- The command ---
#
# `python3 -m gd_kit.githooks` installs the hooks, checks them, and runs what the
# pre-push hook runs, so a repository that has no detector of its own calls the kit
# instead of writing glue.

_EXIT_CLEAN = 0
_EXIT_FINDING = 1
_EXIT_ERROR = 2

_COMMAND_INSTALL = "install"
_COMMAND_CHECK = "check"
_COMMAND_PRE_PUSH = "pre-push"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"python3 -m {_MODULE_NAME}",
        description=(
            "Install the pre-commit and pre-push hooks, check them, or run the "
            "pre-push scan. Exit 0 if clean, 1 if a hook has drifted or a secret was "
            "found, 2 if the command could not run."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    install = commands.add_parser(
        _COMMAND_INSTALL,
        help="write both hooks under .git/hooks",
        description="Write both hooks, executable. A second run leaves them "
        "byte-identical, and a hook this module did not write is refused rather than "
        "overwritten. When git runs the hooks of another directory (core.hooksPath), "
        "one note after the output names it.",
    )
    check = commands.add_parser(
        _COMMAND_CHECK,
        help="report whether each hook matches what install would write",
        description="Print `<hook>: match` or `<hook>: drift` for each hook and write "
        "nothing. When git runs the hooks of another directory (core.hooksPath), one "
        "note after the output names it.",
    )
    pre_push = commands.add_parser(
        _COMMAND_PRE_PUSH,
        help="scan the range of every ref git lists on standard input",
        description="Read git's pre-push standard input, derive the range of each ref "
        "and scan every commit in it with every generic detector.",
    )
    for command in (install, check):
        command.add_argument(
            "--install-target",
            required=True,
            metavar="TARGET",
            help="the make target of this repository that runs the install; the hooks "
            "name it",
        )
    install.add_argument(
        "--earlier-marker",
        action="append",
        default=[],
        dest="earlier_markers",
        metavar="LINE",
        help="a marker line an earlier writer put in its hooks, exactly as that line "
        "reads, so a hook that carries it is upgraded and not refused; give it once "
        "for each such line",
    )
    for command in (install, check, pre_push):
        command.add_argument(
            "--root",
            type=Path,
            default=None,
            help="a directory inside the repository (default: the working directory)",
        )
    return parser


def _install(root: Path, install_target: str, earlier_markers: tuple[str, ...]) -> int:
    # Asked first, so a git that cannot answer stops the command before a hook is
    # written.
    note = _hooks_path_note(root)
    for path in install_hooks(
        root, install_target=install_target, earlier_markers=earlier_markers
    ):
        print(f"installed {path.relative_to(root)}")
    if note is not None:
        print(note)
    return _EXIT_CLEAN


def _check(root: Path, install_target: str) -> int:
    note = _hooks_path_note(root)
    status = hooks_status(root, install_target=install_target)
    for hook_name in HOOK_NAMES:
        print(f"{hook_name}: {'match' if status[hook_name] else 'drift'}")
    if note is not None:
        print(note)
    return _EXIT_CLEAN if all(status.values()) else _EXIT_FINDING


def _pre_push(root: Path) -> int:
    detectors = secrets_scan.select_detectors()
    found = False
    for revision_range in ranges_from_push_refs(sys.stdin.read(), root):
        scan = secrets_scan.scan_range(root, revision_range, detectors)
        print(secrets_scan.render_range_report(scan))
        found = found or bool(scan.findings)
    return _EXIT_FINDING if found else _EXIT_CLEAN


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return its exit status; see the module docstring."""
    arguments = _parser().parse_args(argv)
    try:
        root = repository_root(arguments.root or Path.cwd(), error_type=GitHooksError)
        if arguments.command == _COMMAND_INSTALL:
            return _install(
                root, arguments.install_target, tuple(arguments.earlier_markers)
            )
        if arguments.command == _COMMAND_CHECK:
            return _check(root, arguments.install_target)
        return _pre_push(root)
    except (GitHooksError, secrets_scan.SecretScanError) as error:
        print(error, file=sys.stderr)
        return _EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
