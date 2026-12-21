"""Resolve the `tool_ref` of a profile against origin and export the image configuration there.

A profile may pin the tooling its container is built from to a git ref (`docs/profiles.md`). The
orchestrator, the Makefile and this package stay the checkout that is run, and the ref decides one
thing: which `.devcontainer/` folder the container is built from. `resolve` turns the ref into a
commit on origin and hands back the folder that holds that commit's `.devcontainer/`, so a build
reads its configuration there and not from the checkout.

The rules, each of which fails with a message that says what to do, and none of which falls back
to another ref or guesses:

- A tag is accepted. A branch moves and a commit is not a release, so either is accepted only when
  `dev` is set, which is `DEV=1` of a make target. A ref of 40 or 64 hexadecimal digits is a
  commit; any other ref is a name that origin must hold as a tag or as a branch, and a name that
  is both is refused as ambiguous. A commit must be reached by a branch or a tag of origin.
- The ref must contain the first release that reads profiles (`FLOOR`, from the table gd-kit keeps
  for each schema version), and origin must hold that release as a tag, since nothing can be
  judged without it.
- The export holds the regular files of `.devcontainer/` and nothing else. A symlink, a submodule
  and a path that is not inside that folder are refused.

The cache is the folder `TOOL_CACHE_DIR` names (`docs/environment-files.md`):

- `origin.git` is a bare repository that the commits are fetched into, never this checkout;
- `export/<commit>/.devcontainer/` is one complete export of one commit. The commit is the key, so
  a tag that moves resolves to a new commit and a new folder, the old one stays, and a name never
  serves content that is not the commit it names;
- `export/.partial-<commit>/` is an export being written. It is renamed to `export/<commit>/` when
  it is whole, so an entry is complete or absent. A partial folder that a crash left is never used:
  the next export of that commit deletes it and starts again.

An existing entry is verified on every use against the tree of its commit, file by file (the id of
the bytes, the permission bits, no file added and none missing, no link). It is built as root, so
it is checked and not trusted: a difference is an error that names the file and the folder to
delete. An intact entry is used without fetching or writing anything. Origin is asked on every
resolve, which is one `git ls-remote` for a tag or a branch, so a name is never served from a
remembered answer.

The URL of origin may carry credentials. They are never put in an argument of any process and never
in a message: git is given the URL without them, and for an http or https URL they are written to a
git credential store file that only this user can read, in a temporary folder that is removed when
the call ends, and git is told to read that store alone. Every git call goes through an injected
`Runner`, so a case drives the real git against a bare repository or stands in for one command.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from gd_kit.profile.model import SCHEMA_FIRST_RELEASE, SCHEMA_VERSION
from gd_kit.runner import CommandError, Runner, run, subprocess_runner

KIND_TAG = "tag"
KIND_BRANCH = "branch"
KIND_COMMIT = "commit"

# The first release that reads profiles, which no ref may be older than.
FLOOR = SCHEMA_FIRST_RELEASE[SCHEMA_VERSION]

# What an export holds, and where the cache keeps what it makes.
CONFIG_FOLDER = ".devcontainer"
REPOSITORY_FOLDER = "origin.git"
EXPORT_FOLDER = "export"
PARTIAL_PREFIX = ".partial-"

# A commit is named by all of its digits; a shorter hexadecimal string is a name like any other.
_COMMIT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_OBJECT_FORMATS = {40: "sha1", 64: "sha256"}
_SHOWN_DIGITS = 12

# git's modes for the entries of a tree that an export refuses, and for the one it makes executable.
# `git ls-tree` reads every other regular file as the plain mode, whatever bits the tree holds, so
# the two permission sets below are every file an export can hold.
_SYMLINK_MODE = "120000"
_SUBMODULE_MODE = "160000"
_EXECUTABLE_MODE = "100755"
_EXECUTABLE_PERMISSION = 0o755
_PLAIN_PERMISSION = 0o644

# The schemes whose user-info is a credential for git to hand to a server. For any other the part
# before a colon is a login name that the transport needs, and a password is never passed on.
_CREDENTIAL_SCHEMES = ("http", "https")
_STORE_FILE_MODE = 0o600

_EXPORT_RULE = (
    "An export holds regular files under .devcontainer/ only, so that no path leads out of the "
    "folder that is built."
)


class ToolRefError(RuntimeError):
    """The ref cannot be resolved or exported. The message says what is wrong and how to fix it."""


def _message(first: str, *more: str) -> str:
    return "\n".join((f"ERROR: {first}", *more))


def _shown(ref: str) -> str:
    """`ref` as a message names it: a commit by its first digits, any other ref whole."""
    return ref[:_SHOWN_DIGITS] if _COMMIT_ID.fullmatch(ref) else ref


def _first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[0] if lines else "git gave no message"


# ---------------------------------------------------------------------------
# the URL of origin
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Remote:
    """Origin's URL split by what may be done with each part of it.

    `url` is what git is given, and holds no password. `display` is what a message says, and holds
    no user-info at all. `credentials` is the one line of a git credential store that carries the
    user-info of an http or https URL, or None; it is kept out of the repr so no log shows it.
    """

    url: str
    display: str
    credentials: str | None = field(default=None, repr=False)


def parse_origin(text: str) -> Remote:
    """The `Remote` that the URL of origin in `text` is.

    A path, an scp-like address and a URL with no user-info are used as they are. Surrounding white
    space is dropped, so what `git remote get-url` printed is accepted as it came.

    Raises:
        ToolRefError: the text is empty, starts with `-` (which git would read as an option), holds
            a control character or is not a URL that can be read.
    """
    url = text.strip()
    if not url:
        raise ToolRefError(
            _message(
                "the URL of origin is empty",
                "This checkout needs an origin remote:  git remote add origin <url>",
            )
        )
    if url.startswith("-"):
        raise ToolRefError(
            _message(
                "the URL of origin is not usable: "
                "it starts with '-', which git would read as an option"
            )
        )
    if not url.isprintable():
        raise ToolRefError(
            _message("the URL of origin is not usable: it holds a control character")
        )
    try:
        parts = urlsplit(url)
    except ValueError as error:
        # The text of urllib's error can quote the address, user-info included, so it is not used.
        raise ToolRefError(
            _message("the URL of origin is not usable: it is not a URL that can be read")
        ) from error
    userinfo, at, host = parts.netloc.rpartition("@")
    if not at:
        return Remote(url, url)
    display = urlunsplit(parts._replace(netloc=host))
    if parts.scheme in _CREDENTIAL_SCHEMES:
        return Remote(display, display, f"{parts.scheme}://{userinfo}@{host}\n")
    user = userinfo.partition(":")[0]
    login = f"{user}@{host}" if user else host
    return Remote(urlunsplit(parts._replace(netloc=login)), display)


@contextmanager
def _credentials_for(remote: Remote) -> Iterator[tuple[str, ...]]:
    """The `-c` options that make git read the credentials of `remote`, or none when it has none.

    The store file is made readable by this user alone, inside a folder only this user can enter,
    and the folder is removed when the block ends, whether it ended well or not.
    """
    if remote.credentials is None:
        yield ()
        return
    with tempfile.TemporaryDirectory(prefix="tool-ref-") as folder:
        store = Path(folder) / "credentials"
        descriptor = os.open(store, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _STORE_FILE_MODE)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(remote.credentials)
        # The empty value first drops the helpers this machine configures, so the store is alone.
        yield (
            "-c",
            "credential.helper=",
            "-c",
            f"credential.helper=store --file={shlex.quote(str(store))}",
        )


# ---------------------------------------------------------------------------
# git
# ---------------------------------------------------------------------------


def _git_failure(name: str, done: subprocess.CompletedProcess[str]) -> ToolRefError:
    return ToolRefError(_message(f"git {name} failed: {_first_line(done.stderr)}"))


@dataclass(frozen=True)
class _Entry:
    """One file of the config folder at a commit: its path, the id of its bytes and its bits."""

    path: str
    identifier: str
    permission: int


class _Git:
    """The git commands of one resolve, through one runner, failing as a `ToolRefError`.

    A command against origin (`ls-remote`, `fetch`) is given the credential options, if any. Every
    other command runs against the cache's bare repository, named with `--git-dir`, so it can never
    act on the checkout this process was started in.
    """

    def __init__(
        self, runner: Runner, remote: Remote, repository: Path, network: Sequence[str]
    ) -> None:
        self._runner = runner
        self._remote = remote
        self._repository = repository
        self._network = tuple(network)

    def _call(
        self, name: str, argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        """`argv`, which is the git command `name`; a git that cannot run is a named failure."""
        try:
            return run(self._runner, argv, stdin)
        except CommandError as error:
            raise ToolRefError(str(error)) from error
        except OSError as error:
            raise ToolRefError(_message(f"cannot run git: {error}")) from error
        except UnicodeDecodeError as error:
            raise ToolRefError(
                _message(
                    f"git {name} printed text that is not valid UTF-8",
                    "A ref or a file name uses bytes that are not UTF-8, which this tool does not "
                    "read.",
                )
            ) from error

    def _stored(
        self,
        name: str,
        *args: str,
        allowed: Collection[int] = (0,),
        directory: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """`git <name> <args>` in the cache repository; an exit status not in `allowed` fails."""
        where = ["-C", str(directory)] if directory is not None else []
        done = self._call(name, ["git", f"--git-dir={self._repository}", *where, name, *args])
        if done.returncode not in allowed:
            raise _git_failure(name, done)
        return done

    def _unreadable(self, done: subprocess.CompletedProcess[str]) -> ToolRefError:
        return ToolRefError(
            _message(
                f"cannot read origin ({self._remote.display}): {_first_line(done.stderr)}",
                "Check the network and this machine's git credentials for origin.",
            )
        )

    def advertised(self, patterns: Sequence[str]) -> dict[str, str]:
        """The refs of origin that match `patterns`, each by its full name; the id it points at.

        `ls-remote` matches a pattern against the end of a name, so a ref that merely ends in one
        is returned too, and the caller reads a name out of the answer and not a prefix of it.
        """
        done = self._call(
            "ls-remote", ["git", *self._network, "ls-remote", self._remote.url, *patterns]
        )
        if done.returncode != 0:
            raise self._unreadable(done)
        refs: dict[str, str] = {}
        for line in done.stdout.splitlines():
            identifier, _, name = line.partition("\t")
            refs[name] = identifier
        return refs

    def ensure_repository(self, object_format: str) -> None:
        """Make the cache's bare repository, in the object format of origin, if it is missing."""
        if (self._repository / "HEAD").is_file():
            return
        argv = ["git", "init", "--quiet", "--bare", f"--object-format={object_format}"]
        done = self._call("init", [*argv, str(self._repository)])
        if done.returncode != 0:
            raise _git_failure("init", done)

    def fetch(self, refspecs: Sequence[str], *, prune: bool = False) -> None:
        """Fetch `refspecs` from origin into the cache repository; `prune` drops what it lost."""
        options = ["--quiet", *(["--prune"] if prune else [])]
        done = self._call(
            "fetch",
            [
                "git",
                f"--git-dir={self._repository}",
                *self._network,
                "fetch",
                *options,
                self._remote.url,
                *refspecs,
            ],
        )
        if done.returncode != 0:
            raise self._unreadable(done)

    def has_commit(self, identifier: str) -> bool:
        done = self._stored(
            "rev-parse", "--verify", "--quiet", f"{identifier}^{{commit}}", allowed=(0, 1)
        )
        return done.returncode == 0

    def keep(self, commit: str) -> None:
        """Name `commit` by a ref of the cache, so a clean-up of the repository never drops it."""
        self._stored("update-ref", f"refs/cache/{commit}", commit)

    def containing(self, commit: str) -> list[str]:
        """The branches and tags that origin holds and that reach `commit`."""
        done = self._stored(
            "for-each-ref", "--contains", commit, "--format=%(refname)", "refs/heads", "refs/tags"
        )
        return done.stdout.split()

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        done = self._stored("merge-base", "--is-ancestor", ancestor, descendant, allowed=(0, 1))
        return done.returncode == 0

    def tree(self, commit: str) -> list[tuple[str, str, str]]:
        """The `(mode, id, path)` of every file below the config folder at `commit`.

        The pathspec makes git list that folder and nothing else, so a file elsewhere in the
        repository, and a folder whose name only starts like the config folder's, is not listed.
        """
        done = self._stored("ls-tree", "-r", "-z", commit, "--", CONFIG_FOLDER)
        entries = []
        for record in done.stdout.split("\0"):
            if record:
                fields, _, path = record.partition("\t")
                mode, _, rest = fields.partition(" ")
                entries.append((mode, rest.rpartition(" ")[2], path))
        return entries

    def unpack(self, identifier: str, directory: Path) -> Path:
        """Write the bytes of the blob `identifier` to a new file in `directory`; its path.

        `unpack-file` writes the blob as it is, with no filter and no end-of-line conversion, which
        no text-mode `cat-file` through the runner can promise, and names the file it made.
        """
        done = self._stored("unpack-file", identifier, directory=directory)
        return directory / done.stdout.strip()


# ---------------------------------------------------------------------------
# what origin says
# ---------------------------------------------------------------------------


def _peeled(advertised: Mapping[str, str], name: str) -> str | None:
    """The commit that the tag `name` reaches: the peeled id of an annotated tag, else its own."""
    return advertised.get(f"{name}^{{}}") or advertised.get(name)


def _not_on_origin(ref: str, remote: Remote) -> ToolRefError:
    if _COMMIT_ID.fullmatch(ref):
        what = (
            "No branch or tag there reaches that commit. Check the id, or push the branch that "
            "holds it."
        )
        listing = "git ls-remote origin"
    else:
        what = "It is neither a tag nor a branch there. Check the spelling, or push it."
        listing = "git ls-remote --tags origin"
    return ToolRefError(
        _message(
            f"tool_ref '{_shown(ref)}' is not on origin ({remote.display})",
            what,
            f"List what origin has:  {listing}",
        )
    )


def _needs_dev(ref: str, kind: str) -> ToolRefError:
    if kind == KIND_BRANCH:
        first = f"tool_ref '{ref}' is a branch on origin, and a branch moves"
    else:
        first = (
            f"tool_ref '{_shown(ref)}' is a commit, and only a release tag may be pinned "
            "without DEV=1"
        )
    return ToolRefError(
        _message(
            first,
            f"A profile pins a release tag such as {FLOOR}. To build from a branch or a commit "
            "while developing the tooling:  make build PROFILE=<name> DEV=1",
        )
    )


def _older_than_the_floor(ref: str) -> ToolRefError:
    return ToolRefError(
        _message(
            f"tool_ref '{_shown(ref)}' is older than {FLOOR}, "
            "the first release that reads profiles",
            f"Pin {FLOOR} or a later release.",
        )
    )


def _classify(ref: str, advertised: Mapping[str, str], remote: Remote) -> tuple[str, str]:
    """The kind of `ref` and the commit it names, from what origin advertised."""
    if _COMMIT_ID.fullmatch(ref):
        return KIND_COMMIT, ref
    tag = _peeled(advertised, f"refs/tags/{ref}")
    branch = advertised.get(f"refs/heads/{ref}")
    if tag and branch:
        raise ToolRefError(
            _message(
                f"tool_ref '{ref}' is both a tag and a branch on origin, so it names two things",
                "A profile cannot say which one it means. Rename or delete one of them on origin.",
            )
        )
    if tag:
        return KIND_TAG, tag
    if branch:
        return KIND_BRANCH, branch
    raise _not_on_origin(ref, remote)


def _locate(git: _Git, remote: Remote, ref: str, dev: bool) -> tuple[str, str, str]:
    """The kind of `ref`, its commit and the commit of the floor tag, from one ask of origin."""
    floor_name = f"refs/tags/{FLOOR}"
    patterns = [floor_name, f"{floor_name}^{{}}"]
    if not _COMMIT_ID.fullmatch(ref):
        patterns += [f"refs/tags/{ref}", f"refs/tags/{ref}^{{}}", f"refs/heads/{ref}"]
    advertised = git.advertised(patterns)
    kind, commit = _classify(ref, advertised, remote)
    if kind != KIND_TAG and not dev:
        raise _needs_dev(ref, kind)
    floor = _peeled(advertised, floor_name)
    if floor is None:
        raise ToolRefError(
            _message(
                f"origin has no tag {FLOOR}, so tool_ref cannot be checked against it",
                "Fetch tags into origin or use the origin this repository is released from.",
            )
        )
    return kind, commit, floor


def _fetch(git: _Git, remote: Remote, ref: str, kind: str, commit: str, floor: str) -> None:
    """Have `commit` and `floor` in the cache repository, and `commit` proved to be origin's."""
    if kind == KIND_COMMIT:
        # A commit cannot be asked for by name. Every branch and tag is brought in, the ones origin
        # no longer has are dropped, and the commit counts only if one that is left reaches it.
        git.fetch(("+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"), prune=True)
        if not git.has_commit(commit) or not git.containing(commit):
            raise _not_on_origin(ref, remote)
    else:
        missing = [item for item in dict.fromkeys((commit, floor)) if not git.has_commit(item)]
        if missing:
            git.fetch(missing)
    git.keep(commit)
    git.keep(floor)


# ---------------------------------------------------------------------------
# the cache
# ---------------------------------------------------------------------------


@contextmanager
def _using(cache: Path) -> Iterator[None]:
    """Turn a failure of the file system under the cache folder into a `ToolRefError`."""
    try:
        yield
    except OSError as error:
        raise ToolRefError(
            _message(
                f"cannot use the tool cache ({cache}): {error}",
                "Set TOOL_CACHE_DIR to a folder this user can read and write.",
            )
        ) from error


def _blob_id(path: Path, id_length: int) -> str:
    """The id git gives the bytes in `path`: the hash of `blob <size>`, a NUL and the bytes."""
    content = path.read_bytes()
    digest = hashlib.new(_OBJECT_FORMATS[id_length], usedforsecurity=False)
    digest.update(b"blob %d\0" % len(content))
    digest.update(content)
    return digest.hexdigest()


def _present(root: Path) -> dict[str, os.stat_result]:
    """Every entry below `root` that is not a folder, by path from `root`; no link is followed."""
    found: dict[str, os.stat_result] = {}
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for item in entries:
                status = item.stat(follow_symlinks=False)
                if stat.S_ISDIR(status.st_mode):
                    pending.append(Path(item.path))
                else:
                    found[Path(item.path).relative_to(root).as_posix()] = status
    return found


def _changed(cache: Path, commit: str, path: str) -> ToolRefError:
    return ToolRefError(
        _message(
            f"the cached export for {commit} was changed ({path})",
            f"Delete {cache / EXPORT_FOLDER / commit} and build again.",
        )
    )


class _Cache:
    """The cache folder: where the repository and the exports are, and how an export is made."""

    def __init__(self, root: Path) -> None:
        if not root.is_absolute():
            raise ToolRefError(
                _message(
                    f"the tool cache folder '{root}' is not an absolute path",
                    "Set TOOL_CACHE_DIR to one.",
                )
            )
        if not str(root).isprintable():
            raise ToolRefError(
                _message(
                    "the tool cache folder holds a control character",
                    "Set TOOL_CACHE_DIR to a path without one.",
                )
            )
        self.root = root
        self.repository = root / REPOSITORY_FOLDER
        self._exports = root / EXPORT_FOLDER

    def prepare(self) -> None:
        with _using(self.root):
            self._exports.mkdir(parents=True, exist_ok=True)

    def entry(self, commit: str) -> Path:
        return self._exports / commit

    def verify(self, commit: str, manifest: Sequence[_Entry]) -> None:
        """Check the entry of `commit` against `manifest`; the first file that differs is named."""
        entry = self.entry(commit)
        expected = {item.path: item for item in manifest}
        with _using(self.root):
            present = _present(entry)
            for path in sorted(expected.keys() | present.keys()):
                wanted, status = expected.get(path), present.get(path)
                if (
                    wanted is None
                    or status is None
                    or not stat.S_ISREG(status.st_mode)
                    or stat.S_IMODE(status.st_mode) != wanted.permission
                    or _blob_id(entry / path, len(wanted.identifier)) != wanted.identifier
                ):
                    raise _changed(self.root, commit, path)

    def export(self, git: _Git, commit: str, manifest: Sequence[_Entry]) -> None:
        """Write the files of `manifest` to a partial folder and rename it to the entry's name."""
        partial = self._exports / f"{PARTIAL_PREFIX}{commit}"
        with _using(self.root):
            if partial.exists():
                shutil.rmtree(partial)
            partial.mkdir()
            try:
                for item in manifest:
                    target = partial / item.path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    git.unpack(item.identifier, partial).replace(target)
                    target.chmod(item.permission)
                partial.rename(self.entry(commit))
            except BaseException:
                shutil.rmtree(partial, ignore_errors=True)
                raise


def _manifest(git: _Git, ref: str, commit: str) -> list[_Entry]:
    """The files of the config folder at `commit`, each checked to be one an export may hold.

    Raises:
        ToolRefError: the folder is missing, or holds a symlink, a submodule or a path that is not
            inside it: the folder itself as a file, or an entry named `.` or `..`.
    """

    def refused(reason: str, rule: str = _EXPORT_RULE) -> ToolRefError:
        return ToolRefError(
            _message(f"tool_ref '{_shown(ref)}' cannot be exported: {reason}", rule)
        )

    entries: list[_Entry] = []
    for mode, identifier, path in git.tree(commit):
        parts = path.split("/")
        if mode == _SYMLINK_MODE:
            raise refused(f"{path} is a symlink")
        if mode == _SUBMODULE_MODE:
            raise refused(f"{path} is a submodule")
        if len(parts) < 2 or {".", ".."} & set(parts):
            raise refused(f"{path} is not a path inside {CONFIG_FOLDER}/")
        permission = _EXECUTABLE_PERMISSION if mode == _EXECUTABLE_MODE else _PLAIN_PERMISSION
        entries.append(_Entry(path, identifier, permission))
    if not entries:
        raise refused(
            f"it has no {CONFIG_FOLDER} folder",
            "The build reads its configuration from .devcontainer/, so a ref without it cannot "
            "be built.",
        )
    return entries


# ---------------------------------------------------------------------------
# the resolution
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Resolution:
    """What a ref came to: its kind, its commit and the folder that holds the export of it.

    `config_root` holds `.devcontainer/`, so a build that reads the configuration from it reads
    `<config_root>/.devcontainer/devcontainer.json`.
    """

    ref: str
    kind: str
    commit: str
    config_root: Path

    def keys(self) -> tuple[tuple[str, str], ...]:
        return (
            ("TOOL_REF", self.ref),
            ("TOOL_KIND", self.kind),
            ("TOOL_COMMIT", self.commit),
            ("TOOL_CONFIG_ROOT", str(self.config_root)),
        )


def render(resolution: Resolution) -> str:
    """The `KEY=VALUE` lines of `resolution`, one per line, each ended by a newline."""
    return "".join(f"{key}={value}\n" for key, value in resolution.keys())


def resolve(
    ref: str,
    *,
    origin: str,
    cache_dir: Path,
    dev: bool = False,
    runner: Runner = subprocess_runner,
) -> Resolution:
    """Resolve `ref` against the origin at `origin` and export its config folder into the cache.

    `origin` is the URL as `git remote get-url origin` prints it, and `cache_dir` is the absolute
    folder `TOOL_CACHE_DIR` names. `dev` allows a branch or a commit.

    Raises:
        ToolRefError: for every refusal in the module docstring, an origin that cannot be read, a
            cache that cannot be used or was changed, and a git that cannot run.
    """
    if not ref:
        raise ToolRefError(
            _message(
                "tool_ref is empty",
                "A profile that sets no tool_ref builds from this checkout and has nothing to "
                "resolve.",
            )
        )
    remote = parse_origin(origin)
    cache = _Cache(cache_dir)
    if _COMMIT_ID.fullmatch(ref) and not dev:
        raise _needs_dev(ref, KIND_COMMIT)
    with _credentials_for(remote) as network:
        git = _Git(runner, remote, cache.repository, network)
        kind, commit, floor = _locate(git, remote, ref, dev)
        cache.prepare()
        git.ensure_repository(_OBJECT_FORMATS[len(floor)])
        _fetch(git, remote, ref, kind, commit, floor)
        if not git.is_ancestor(floor, commit):
            raise _older_than_the_floor(ref)
        manifest = _manifest(git, ref, commit)
        if cache.entry(commit).exists():
            cache.verify(commit, manifest)
        else:
            cache.export(git, commit, manifest)
    return Resolution(ref, kind, commit, cache.entry(commit))
