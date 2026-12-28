"""The one place the kit starts a process.

A process started from an argument list is the program its first word names. Every start
in the kit goes through `launch` (text), `launch_bytes` (raw bytes) or
`launch_background` (a child that is not waited for), so that word is looked at in one
place, before anything starts:

- every word is a `str`, and the first names a program. A word of another type is
  `LaunchError`, which names its position and its type and never its value, since a
  word can be a value that is not for a message;
- an absolute path is started as given;
- a bare name is looked up once, at the call, by `executables.resolve_executable`, and
  the path it found is what starts. A name that is not on `PATH` is
  `ExecutableNotFoundError`, and the relative entries of `PATH` are never searched;
- a relative path that holds a separator (`./tool`, `bin/tool`) is `LaunchError`: what
  it names depends on the directory the caller happens to be in.

There is no shell, and no option to ask for one: an argument reaches the program as the
text it is, whatever characters it holds. A command that exits non-zero is returned and
not raised, since what an exit status means is the caller's to say. `launch` decodes
output as UTF-8 and refuses what is not (`UnicodeDecodeError`) and never replaces it.
`launch_bytes` returns the bytes, for output that is a path or a stream a caller reads
itself. The launcher adds no deadline: `timeout`, where a caller gives one, ends the
child and is raised as `TimeoutExpired`, the error of the standard library, which this
module hands on with `CompletedProcess` so that a caller does not import `subprocess`.

`launch_background` checks and resolves the command the same way and returns the
running child at once, for a caller that holds it for as long as it works: a forward
whose output it reads, a daemon whose output is a log. It takes only what those callers
hand a child: where its three streams go (`stdin`, `stdout`, `stderr`), the whole
environment of the child (`env`), and `start_new_session`. The child is the caller's to
read from, wait for and end. `Popen` and the three constants that name a stream's
destination (`PIPE`, `DEVNULL`, `STDOUT`) are handed on like `CompletedProcess`, for
the same reason.

Nothing is cached and nothing is read when the module is imported: `PATH` is read at
every call.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping, Sequence
from typing import IO, Any

from gd_kit.executables import ExecutableNotFoundError, resolve_executable

# What a finished process is, what a command that outlives its deadline raises, what a
# running process is and the three constants that say where one of its streams goes:
# the standard library's own, so a caller reads a result, catches a timeout and holds a
# child as it always has, and no caller imports `subprocess` for any of them.
CompletedProcess = subprocess.CompletedProcess
TimeoutExpired = subprocess.TimeoutExpired
Popen = subprocess.Popen
PIPE = subprocess.PIPE
DEVNULL = subprocess.DEVNULL
STDOUT = subprocess.STDOUT

# What a runner raises when the program it was asked to start is not there: the error
# for a bare name that is on no absolute entry of `PATH`, and the operating system's for
# an absolute path that is gone. A caller that words a missing program for its own
# command catches these.
PROGRAM_NOT_FOUND = (ExecutableNotFoundError, FileNotFoundError)

# How `launch` decodes what a program prints. It does not depend on the locale, so
# output decodes the same on every host.
_TEXT_ENCODING = "utf-8"


class LaunchError(ValueError):
    """A command was refused before anything started; the message says which part."""


def _separated(program: str) -> bool:
    """Whether `program` names a directory as well as a file."""
    return os.sep in program or (os.altsep is not None and os.altsep in program)


def _command(argv: Sequence[str]) -> list[str]:
    """`argv` as it is started: the first word an absolute path.

    Raises:
        LaunchError: `argv` is not a sequence of `str`, has no program, or names the
            program by a relative path that holds a separator.
        ExecutableNotFoundError: the program is a bare name that no absolute entry of
            `PATH` holds.
    """
    if isinstance(argv, str):
        raise LaunchError(
            "argv is one str and not a sequence of them, so it names no program; "
            "nothing was started"
        )
    words = list(argv)
    for position, word in enumerate(words):
        if not isinstance(word, str):
            raise LaunchError(
                f"argv[{position}] is {type(word).__name__}, not str; "
                "nothing was started"
            )
    if not words or not words[0]:
        raise LaunchError("argv names no program; nothing was started")
    program = words[0]
    if os.path.isabs(program):
        return words
    if _separated(program):
        raise LaunchError(
            f"{program!r} is a relative path, which names a program by the directory "
            "the caller is in; give a bare name to look up on PATH or an absolute "
            "path. Nothing was started"
        )
    return [resolve_executable(program), *words[1:]]


def _start(
    argv: Sequence[str],
    *,
    encoding: str | None,
    input: str | bytes | None,
    cwd: str | os.PathLike[str] | None,
    env: Mapping[str, str] | None,
    timeout: float | None,
) -> CompletedProcess[Any]:
    return subprocess.run(
        _command(argv),
        input=input,
        cwd=cwd,
        env=env,
        timeout=timeout,
        capture_output=True,
        encoding=encoding,
        check=False,
    )


def launch(
    argv: Sequence[str],
    *,
    cwd: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    input: str | None = None,
    timeout: float | None = None,
) -> CompletedProcess[str]:
    """Run `argv` and wait; the finished process, its output decoded as UTF-8.

    `cwd` is the directory the child runs in. `env`, where given, is the whole
    environment of the child; without it the child inherits this one. A bare name is
    looked up on this process's `PATH` whatever `env` holds. `input` is the text on the
    child's standard input; without it the child reads this process's. `timeout` is a
    number of seconds, after which the child is ended and `TimeoutExpired` is raised.

    Raises:
        LaunchError: the command was refused (see the module's own text).
        ExecutableNotFoundError: the program is not on `PATH`.
        TimeoutExpired: the child did not finish within `timeout`.
        UnicodeDecodeError: the child printed what is not UTF-8.
    """
    return _start(
        argv, encoding=_TEXT_ENCODING, input=input, cwd=cwd, env=env, timeout=timeout
    )


def launch_bytes(
    argv: Sequence[str],
    *,
    cwd: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    input: bytes | None = None,
    timeout: float | None = None,
) -> CompletedProcess[bytes]:
    """Run `argv` and wait; the finished process, its output as the bytes it wrote.

    `cwd`, `env` and `timeout` are what they are for `launch`. `input` is the bytes on
    the child's standard input; without it the child reads this process's. It raises
    what `launch` raises for a refused command, a program that is not on `PATH` and a
    child that outlives `timeout`, and nothing for output that is not text.
    """
    return _start(argv, encoding=None, input=input, cwd=cwd, env=env, timeout=timeout)


def launch_background(
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    stdin: int | IO[bytes] | None = None,
    stdout: int | IO[bytes] | None = None,
    stderr: int | IO[bytes] | None = None,
    start_new_session: bool = False,
) -> Popen[bytes]:
    """Start `argv` and return the running process, without waiting for it.

    The command is checked and resolved as `launch` does (see the module's own text).
    `env`, where given, is the whole environment of the child; without it the child
    inherits this one, and a bare name is looked up on this process's `PATH` whatever
    `env` holds. `stdin`, `stdout` and `stderr` say where each stream of the child
    goes: `PIPE`, for a pipe the caller reads or writes through the returned process;
    `DEVNULL`, for the null device; an open file, which the child inherits and the
    caller may close once this returns; and, for `stderr`, `STDOUT`, for wherever
    `stdout` goes. A stream left out is this process's own. `start_new_session` puts
    the child in a session of its own, so that a signal sent to this process's group
    does not reach it. The returned process is the caller's to read from, wait for and
    end.

    Raises:
        LaunchError: the command was refused, and nothing was started.
        ExecutableNotFoundError: the program is not on `PATH`.
        FileNotFoundError: an absolute path names a program that is gone.
    """
    return subprocess.Popen(
        _command(argv),
        env=env,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        start_new_session=start_new_session,
    )
