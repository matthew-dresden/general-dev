"""The one place the kit starts a process.

The functions below hand an argument list to the operating system as it is given.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence
from os import PathLike
from typing import Any

CompletedProcess = subprocess.CompletedProcess
TimeoutExpired = subprocess.TimeoutExpired


class LaunchError(ValueError):
    """The command was refused before anything started."""


def _start(
    argv: Sequence[str],
    *,
    encoding: str | None,
    input: str | bytes | None,
    cwd: str | PathLike[str] | None,
    env: Mapping[str, str] | None,
    timeout: float | None,
) -> CompletedProcess[Any]:
    return subprocess.run(
        list(argv),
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
    cwd: str | PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    input: str | None = None,
    timeout: float | None = None,
) -> CompletedProcess[str]:
    """Run `argv`; its text output."""
    return _start(
        argv, encoding="utf-8", input=input, cwd=cwd, env=env, timeout=timeout
    )


def launch_bytes(
    argv: Sequence[str], *, input: bytes | None = None
) -> CompletedProcess[bytes]:
    """Run `argv`; its raw output."""
    return _start(argv, encoding=None, input=input, cwd=None, env=None, timeout=None)
