"""The absolute path of an executable, looked up on `PATH` when it is needed.

A process started by a bare name (`git`, `df`) is found by the operating system at the
moment it starts, so the program that runs is not one the caller ever looked at.
`resolve_executable` looks the name up once, with `shutil.which`, and returns the path
it found, which is what the caller then starts. A name that is not on `PATH` is
`ExecutableNotFoundError`, which names the tool, so a caller words the failure for the
command that could not run and no caller sees a bare `FileNotFoundError` from deep
inside a call.

Only the absolute entries of `PATH` are searched. The empty entry, `.` and any other
relative entry mean a directory of the working directory, where a checkout a process
works in could carry a program of its own, so they are skipped, and a tool that only one
of them holds is not found. An unset `PATH` is the platform default, which is where the
operating system looks for a bare name too.

The path is returned as found, never cleaned up as text: a `..` that follows a symlinked
directory in an entry means what the kernel makes of it, which is not what dropping the
directory before it would mean. The look-up reads `PATH` as it is when it is called and
keeps nothing, so a tool installed after the process started and a `PATH` a test changed
are both seen.
"""

from __future__ import annotations

import os
import shutil


class ExecutableNotFoundError(RuntimeError):
    """The tool is not on `PATH`; the message names it."""


def resolve_executable(tool: str) -> str:
    """The path of `tool` on the absolute entries of `PATH`, as it was found.

    Raises:
        ExecutableNotFoundError: no absolute entry of `PATH` holds an executable
            `tool`. Relative entries are not searched.
    """
    absolute_entries = [entry for entry in os.get_exec_path() if os.path.isabs(entry)]
    found = shutil.which(tool, path=os.pathsep.join(absolute_entries))
    if found is None:
        raise ExecutableNotFoundError(f"{tool} was not found on PATH")
    return found
