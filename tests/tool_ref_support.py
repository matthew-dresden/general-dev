"""Shared helpers for the tool_ref suites: a real origin, a recording runner, a run of
the command.

`devcontainer_config.tool_ref` resolves a ref against origin, so its suites need an
origin that answers the way a hosted one does. They make it the way a developer would: a
bare repository under `tmp_path` that a working clone pushes real commits and tags to,
so every answer is git's own and no call of git is faked. `Origin` builds it, and
`RecordingRunner` wraps the production runner and keeps what each call was given, so a
case can say what was not run, what was never an argument and what a call was handed
while it ran.

`tool_ref_module` imports the module when a case runs and `pytest.fail`s naming it while
it does not exist, so a case written before the module fails on its assertion and never
on collection.
"""

from __future__ import annotations

import base64
import functools
import http.server
import importlib
import io
import os
import socket
import socketserver
import subprocess
import sys
import tarfile
import threading
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from types import ModuleType, TracebackType
from typing import Protocol

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.executables import resolve_executable
from gd_kit.profile.model import SCHEMA_VERSION, TOOL_REF_FLOOR
from gd_kit.runner import subprocess_runner
from gitfixtures import generated_root
from profile_select_support import child_environment

MODULE = "devcontainer_config.tool_ref"

# The release a ref may not be older than, read from the table the validator keeps, so a
# case never spells it a second time.
FLOOR = TOOL_REF_FLOOR[SCHEMA_VERSION]

# What comes before the version of a release tag of the series the floor is in, and a
# release tag of that series that is later than the floor, for the cases that need a tag
# a profile may pin.
RELEASE_PREFIX = FLOOR.rstrip("0123456789.")
RELEASE = f"{RELEASE_PREFIX}2.0.1"

CONFIG = ".devcontainer"

# What the seeded origin holds: a config folder with a nested folder, a script that is
# executable, a file that keeps its carriage returns and a binary one that is not text,
# and files outside the folder, which an export must leave out: one at the top and one
# in a folder whose name only starts like the config folder's.
CONFIG_FILES: Mapping[str, bytes] = {
    f"{CONFIG}/devcontainer.json": b'{"name": "tool"}\n',
    f"{CONFIG}/Dockerfile": b"FROM scratch\r\nRUN true\r\n",
    f"{CONFIG}/bundles/aws.json": b'{"features": {}}\n',
    f"{CONFIG}/run.sh": b"#!/bin/sh\nexit 0\n",
    f"{CONFIG}/data.bin": b"\xff\xfe\x00\r\n\r",
}
OUTSIDE_FILES: Mapping[str, bytes] = {
    "README.md": b"outside the config folder\n",
    f"{CONFIG}-extra/notes.txt": b"beside the config folder\n",
}
EXECUTABLE = (f"{CONFIG}/run.sh",)

_TIMEOUT_ENV_VAR = "TOOL_REF_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0


def command_timeout() -> float:
    """The seconds one git or child process of a case may take, read from the
    environment."""
    return read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)


class Resolved(Protocol):
    """What a resolution holds, as the cases read it; the module's `Resolution` has
    these."""

    @property
    def ref(self) -> str: ...

    @property
    def kind(self) -> str: ...

    @property
    def commit(self) -> str: ...

    @property
    def config_root(self) -> Path: ...


def tool_ref_module() -> ModuleType:
    """`devcontainer_config.tool_ref`, imported now; the case fails naming it until it
    exists."""
    try:
        return importlib.import_module(MODULE)
    except ModuleNotFoundError as error:
        if error.name != MODULE:
            raise
        pytest.fail(f"{MODULE} does not exist yet", pytrace=False)


def secret_text() -> str:
    """A value that no output may hold; made for each run, so no literal credential is
    written."""
    return f"s3cr3t{uuid.uuid4().hex}"


def unused_port() -> int:
    """A port nothing listens on, so a connection to it is refused at once."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


def git(root: Path, *args: str, input_bytes: bytes | None = None) -> str:
    """`git -C <root> <args>`, which must succeed; its stdout without the final
    newline."""
    done = subprocess.run(
        [resolve_executable("git"), "-C", str(root), *args],
        input=input_bytes,
        capture_output=True,
        check=False,
        timeout=command_timeout(),
    )
    if done.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed in {root}: "
            f"{done.stderr.decode('utf-8', 'replace')}"
        )
    return done.stdout.decode("utf-8").rstrip("\n")


class Origin:
    """A bare repository standing for origin, and the working clone that pushes to
    it."""

    def __init__(self, root: Path, object_format: str = "sha1") -> None:
        self.bare = root / "origin.git"
        self.work = root / "work"
        for folder, flags in ((self.bare, ["--bare"]), (self.work, [])):
            subprocess.run(
                [
                    resolve_executable("git"),
                    "init",
                    "--quiet",
                    f"--object-format={object_format}",
                    *flags,
                    str(folder),
                ],
                check=True,
                capture_output=True,
                timeout=command_timeout(),
            )
        for key, value in (
            ("user.email", "tool-ref-test@example.invalid"),
            ("user.name", "tool-ref-test"),
            ("commit.gpgsign", "false"),
            ("tag.gpgsign", "false"),
        ):
            git(self.work, "config", key, value)
        git(self.work, "remote", "add", "origin", str(self.bare))

    @property
    def url(self) -> str:
        """What the resolver is told origin is: the path of the bare repository."""
        return str(self.bare)

    def rev(self, revision: str) -> str:
        """The id `revision` names in the working clone."""
        return git(self.work, "rev-parse", revision)

    def commit(
        self,
        files: Mapping[str, bytes | None],
        *,
        executable: Collection[str] = (),
        message: str = "change",
    ) -> str:
        """Write `files` (None removes one), commit everything and return the new
        commit's id."""
        for relative, content in files.items():
            path = self.work / relative
            if content is None:
                path.unlink()
                self._remove_empty_folders(path.parent)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            path.chmod(0o755 if relative in executable else 0o644)
        return self._commit_all(message)

    def _remove_empty_folders(self, folder: Path) -> None:
        """Remove `folder` and its parents below the clone while they are empty, as git
        does."""
        while folder != self.work and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent

    def commit_symlink(self, relative: str, target: str) -> str:
        """Commit a symbolic link at `relative` that points at `target`."""
        path = self.work / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
        return self._commit_all("link")

    def commit_submodule(self, relative: str) -> str:
        """Commit a submodule entry (a gitlink) at `relative` that names this clone's
        head."""
        git(
            self.work,
            "update-index",
            "--add",
            "--cacheinfo",
            f"160000,{self.rev('HEAD')},{relative}",
        )
        # No `add -A`: the folder of the submodule is not in the working tree, so it
        # would take the entry just made for a deleted submodule and drop it.
        git(self.work, "commit", "--quiet", "-m", "submodule")
        return self.rev("HEAD")

    def commit_orphan(self, files: Mapping[str, bytes]) -> str:
        """A commit with no parent, so it holds none of the history before it; HEAD is
        unchanged."""
        previous = git(self.work, "rev-parse", "HEAD")
        git(self.work, "checkout", "--quiet", "--orphan", "orphan")
        git(self.work, "rm", "--quiet", "-r", "-f", "--ignore-unmatch", ".")
        head = self.commit(files, message="orphan")
        git(self.work, "checkout", "--quiet", "--detach", previous)
        git(self.work, "branch", "--quiet", "-D", "orphan")
        return head

    def commit_with_entry(
        self, name: bytes, *, parent: str, mode: bytes = b"100644"
    ) -> str:
        """A commit on `parent` whose `.devcontainer` holds one entry called `name`,
        made by hand.

        `name` and `mode` are written into the tree as they are, so an entry git itself
        would never let a checkout make (`..`, bytes that are not UTF-8, a mode other
        than the two it uses) reaches origin. The commit is not on any branch.
        """
        blob = git(self.work, "hash-object", "-w", "--stdin", input_bytes=b"entry\n")
        inner = self._tree(mode, name, blob)
        outer = self._tree(b"40000", CONFIG.encode(), inner)
        return git(self.work, "commit-tree", outer, "-p", parent, "-m", "crafted")

    def _tree(self, mode: bytes, name: bytes, identifier: str) -> str:
        """A tree object of one entry, written as bytes because `mktree` would correct
        the entry."""
        entry = mode + b" " + name + b"\0" + bytes.fromhex(identifier)
        return git(
            self.work,
            "hash-object",
            "-t",
            "tree",
            "-w",
            "--literally",
            "--stdin",
            input_bytes=entry,
        )

    def _commit_all(self, message: str) -> str:
        git(self.work, "add", "-A")
        git(self.work, "commit", "--quiet", "--allow-empty", "-m", message)
        return self.rev("HEAD")

    def tag(self, name: str, *, at: str | None = None, annotated: bool = False) -> None:
        """Tag `at` (HEAD when not given) as `name` on origin, moving the tag when it
        exists."""
        flags = ["-a", "-m", f"release {name}"] if annotated else []
        git(self.work, "tag", "--force", *flags, name, *([at] if at else []))
        git(self.work, "push", "--quiet", "--force", "origin", f"refs/tags/{name}")

    def branch(self, name: str, *, at: str | None = None) -> None:
        """Point the branch `name` on origin at `at` (HEAD when not given)."""
        git(
            self.work,
            "push",
            "--quiet",
            "--force",
            "origin",
            f"{at or 'HEAD'}:refs/heads/{name}",
        )

    def delete_branch(self, name: str) -> None:
        git(self.work, "push", "--quiet", "origin", f":refs/heads/{name}")

    def publish(self, commit: str, ref: str) -> None:
        """Make `ref` on origin name `commit`, a commit that no branch of the clone
        holds."""
        git(self.work, "push", "--quiet", "--force", "origin", f"{commit}:{ref}")


def seeded_origin(
    tmp_path: Path,
    *,
    object_format: str = "sha1",
    floor: bool = True,
    annotated_floor: bool = False,
) -> Origin:
    """An origin whose first commit holds the config files and carries the floor tag."""
    origin = Origin(generated_root(tmp_path), object_format)
    origin.commit(
        {**CONFIG_FILES, **OUTSIDE_FILES}, executable=EXECUTABLE, message="seed"
    )
    if floor:
        origin.tag(FLOOR, annotated=annotated_floor)
    origin.branch("main")
    return origin


# ---------------------------------------------------------------------------
# an origin served over http that asks for a password
# ---------------------------------------------------------------------------


class HttpOrigin:
    """The bare repository of an `Origin`, served over http to the accounts it is told
    of.

    It is git's dumb protocol, which is a static folder of files, so what is asked of it
    is real git's own request for `info/refs` and for objects. A request with no
    `Authorization` header, or with a user and a password that `accounts` does not
    allow, is answered 401 the way a private host answers, and git then asks its
    credential helpers. `accounts` maps a user name to its password, or to None for a
    user whom any password, an empty one included, lets in (the way a host takes a token
    as the user name). `seen` lists, in order, the `(user, password)` of each request
    that carried credentials, so a case can say what git sent.
    """

    def __init__(self, origin: Origin, accounts: Mapping[str, str | None]) -> None:
        self.seen: list[tuple[str, str]] = []
        self._origin = origin
        self._accounts = dict(accounts)
        self._server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0),
            functools.partial(_Handler, directory=str(origin.bare.parent), served=self),
        )
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        port: int = self._server.server_address[1]
        return port

    def url(self, userinfo: str = "") -> str:
        """The URL of the repository, with `userinfo` (`user` or `user:password`) when
        given."""
        prefix = f"{userinfo}@" if userinfo else ""
        return f"http://{prefix}127.0.0.1:{self.port}/{self._origin.bare.name}"

    def allows(self, user: str, password: str) -> bool:
        wanted = self._accounts.get(user, "")
        return user in self._accounts and (wanted is None or password == wanted)

    def __enter__(self) -> HttpOrigin:
        git(self._origin.bare, "update-server-info")
        self._thread.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=command_timeout())


class _Handler(http.server.SimpleHTTPRequestHandler):
    """A static folder that answers 401 until the request carries credentials its host
    allows."""

    def __init__(
        self,
        request: socket.socket,
        client_address: tuple[str, int],
        server: socketserver.BaseServer,
        *,
        directory: str,
        served: HttpOrigin,
    ) -> None:
        self._served = served
        super().__init__(request, client_address, server, directory=directory)

    def do_GET(self) -> None:
        header = self.headers.get("Authorization")
        if header is not None:
            user, _, password = (
                base64.b64decode(header.split()[1]).decode().partition(":")
            )
            self._served.seen.append((user, password))
            if self._served.allows(user, password):
                super().do_GET()
                return
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="origin"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        """Keep the server quiet: what it saw is in `seen`."""


# ---------------------------------------------------------------------------
# what a call was given
# ---------------------------------------------------------------------------

_OPTIONS_WITH_A_VALUE = ("-c", "-C")


def subcommand(argv: Sequence[str]) -> str:
    """The git subcommand of `argv`: the first word after `git` that is not one of its
    options."""
    index = 1
    while argv[index].startswith("-"):
        index += 2 if argv[index] in _OPTIONS_WITH_A_VALUE else 1
    return argv[index]


class RecordingRunner:
    """The production runner, keeping every call; `before` sees a call as it starts."""

    def __init__(self, before: Callable[[Sequence[str]], None] | None = None) -> None:
        self.calls: list[tuple[tuple[str, ...], str | None]] = []
        self._before = before

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((tuple(argv), stdin))
        if self._before is not None:
            self._before(argv)
        return subprocess_runner(argv, stdin)

    def subcommands(self) -> list[str]:
        return [subcommand(argv) for argv, _ in self.calls]

    def words(self) -> list[str]:
        """Every word of every argument list, and every standard input, as one list."""
        spoken = [word for argv, _ in self.calls for word in argv]
        return spoken + [stdin for _, stdin in self.calls if stdin is not None]


# ---------------------------------------------------------------------------
# what an export holds
# ---------------------------------------------------------------------------

Files = dict[str, tuple[bytes, int]]


def exported(root: Path) -> Files:
    """Every regular file below `root`, by path from `root`, with its bytes and
    permission bits."""
    found: Files = {}
    for folder, _, names in os.walk(root):
        for name in names:
            path = Path(folder) / name
            if path.is_symlink() or not path.is_file():
                continue
            found[path.relative_to(root).as_posix()] = (
                path.read_bytes(),
                path.stat().st_mode & 0o777,
            )
    return found


def archived(origin: Origin, commit: str) -> Files:
    """What `git archive` makes of the config folder at `commit`: the reference for an
    export."""
    done = subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(origin.work),
            "-c",
            "tar.umask=0022",
            "archive",
            "--format=tar",
            commit,
            CONFIG,
        ],
        capture_output=True,
        check=True,
        timeout=command_timeout(),
    )
    found: Files = {}
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        for member in archive:
            if member.isreg():
                content = archive.extractfile(member)
                assert content is not None
                found[member.name] = (content.read(), member.mode & 0o777)
    return found


# ---------------------------------------------------------------------------
# a run of the command
# ---------------------------------------------------------------------------


class CliRun:
    """What one run of `tool-resolve` did."""

    def __init__(self, code: int, stdout: str, stderr: str) -> None:
        self.code = code
        self.stdout = stdout
        self.stderr = stderr


def run_cli(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    args: Sequence[str],
    stdin: str,
) -> CliRun:
    """`devcontainer_config.cli.main(args)` with `stdin` as its standard input."""
    cli = importlib.import_module("devcontainer_config.cli")
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    with pytest.raises(SystemExit) as raised:
        cli.main(list(args))
    code = raised.value.code
    assert isinstance(code, int)
    captured = capsys.readouterr()
    return CliRun(code, captured.out, captured.err)


def run_module(args: Sequence[str], stdin: str) -> subprocess.CompletedProcess[str]:
    """`python3 -m devcontainer_config.cli <args>` in a child process, as make runs
    it."""
    return subprocess.run(
        [sys.executable, "-m", "devcontainer_config.cli", *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=child_environment({}),
        check=False,
        timeout=command_timeout(),
    )
