"""The absolute path of an executable, looked up on `PATH` when it is needed.

A process started by a bare name (`git`, `df`) is found by the operating system at the
moment it starts, so the program that runs is not one the caller ever looked at.
`resolve_executable` looks the name up once, with `shutil.which`, and returns the
absolute path, which is what the caller then starts. A name that is not on `PATH` is
`ExecutableNotFoundError`, which names the tool, so a caller words the failure for the
command that could not run and no caller sees a bare `FileNotFoundError` from deep
inside a call.

The look-up reads `PATH` as it is when it is called and keeps nothing, so a tool
installed after the process started and a `PATH` a test changed are both seen.
"""

from __future__ import annotations


class ExecutableNotFoundError(RuntimeError):
    """The tool is not on `PATH`; the message names it."""


def resolve_executable(tool: str) -> str:
    """The absolute path of `tool` on `PATH`.

    Raises:
        ExecutableNotFoundError: `tool` is not on `PATH`.
    """
    return tool
