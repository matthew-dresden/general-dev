"""The checkout steps of a seed, as `container.sh` prints them, run here with real git.

A build seeds the workspace volume with a container that clones origin, and the lines it
runs for that are printed by `rdc_origin_checkout_steps` in
`.devcontainer/remote-docker/container.sh`. A case that is about what those lines do to
a clone, and not about the build around them, takes the lines from the function itself
and runs them, so no case re-types a git command the seed runs.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

from conftest import _function_body
from docker_stub import command_timeout
from gd_kit.executables import resolve_executable

_CONTAINER_SH = (
    Path(__file__).resolve().parents[1]
    / ".devcontainer"
    / "remote-docker"
    / "container.sh"
)


def origin_checkout_steps(
    ref: str, url: str, workspace: str, kind: str, commit: str
) -> list[str]:
    """The lines `rdc_origin_checkout_steps` prints for the arguments, one list item for
    each.

    The arguments are what the seed gives it after escaping them for a single-quoted
    string, so a case gives plain values. `commit` is empty for a clone of a branch that
    is not pinned.
    """
    body = _function_body(
        "rdc_origin_checkout_steps", _CONTAINER_SH.read_text(encoding="utf-8")
    )
    script = (
        f'rdc_origin_checkout_steps() {{\n{body}\n}}\nrdc_origin_checkout_steps "$@"\n'
    )
    done = subprocess.run(
        [
            resolve_executable("bash"),
            "-c",
            script,
            "bash",
            ref,
            url,
            workspace,
            kind,
            commit,
        ],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": os.environ["PATH"]},
        timeout=command_timeout(),
    )
    return done.stdout.splitlines()


def run_steps(steps: Sequence[str], home: Path) -> subprocess.CompletedProcess[str]:
    """`steps` run by `sh` the way the seed runs them, which is with `set -e`, in
    `home`.

    Git is the real one, told nothing of this machine's configuration and not to prompt,
    so what the steps do is what they do on a machine that has nothing but git.
    """
    return subprocess.run(
        [resolve_executable("sh"), "-c", "set -e\n" + "\n".join(steps)],
        cwd=home,
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
        },
        timeout=command_timeout(),
    )
