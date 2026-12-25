"""A stand-in `docker` that runs the `git` lines of a seed with the real git.

`docker_stub` answers a call from rules a case wrote, so a case that uses it never has
git's own text reach `container.sh`: what git prints when a clone fails, and the address
it names in that line, are whatever the case typed. This stand-in goes first on PATH, in
front of the kit's. A call that ends in `sh -s` is a seed, and the `git` lines of the
script it is given on its standard input run with the real git, in a home and a working
folder of their own, with git's output and its exit status as they are. The other lines
of a seed write files of the container (the credential file, the owner of the volume),
which a machine that is not the container does not have, so they are not run. Every
other call goes to the kit's stand-in, which records it.
"""

from __future__ import annotations

import sys
from pathlib import Path

_INTERPRETER_MARKER = "__INTERPRETER__"
_KIT_MARKER = "__KIT_DOCKER__"
_SCRATCH_MARKER = "__SCRATCH_DIRECTORY__"

# The command `docker run ... sh -s` is the seed: its script is on standard input.
_SOURCE = '''#!__INTERPRETER__
"""Stand-in: the git lines of a seed run with the real git, the rest is the kit's."""

import os
import subprocess
import sys

KIT_DOCKER = __KIT_DOCKER__
SCRATCH = __SCRATCH_DIRECTORY__

argv = sys.argv[1:]
if argv[-2:] != ["sh", "-s"]:
    os.execv(KIT_DOCKER, [KIT_DOCKER, *argv])
steps = [
    line for line in sys.stdin.read().splitlines() if line.startswith("git ")
]
if not steps:
    sys.exit("the script of the seed holds no git line to run")
done = subprocess.run(
    ["sh", "-e", "-c", "\\n".join(steps)],
    env={**os.environ, "HOME": SCRATCH, "GIT_TERMINAL_PROMPT": "0"},
    cwd=SCRATCH,
    check=False,
)
sys.exit(done.returncode)
'''


def real_git_clone(directory: Path, kit_docker: Path, scratch: Path) -> Path:
    """Write the stand-in `docker` into the new folder `directory`, and return that
    folder, which a case puts first on PATH.

    `kit_docker` is the kit's stand-in that takes every call that is not a seed, and
    `scratch` is the new folder that is the home and the working folder of the git
    lines.
    """
    directory.mkdir()
    scratch.mkdir()
    executable = directory / "docker"
    executable.write_text(
        _SOURCE.replace(_INTERPRETER_MARKER, sys.executable)
        .replace(_KIT_MARKER, repr(str(kit_docker)))
        .replace(_SCRATCH_MARKER, repr(str(scratch))),
        encoding="utf-8",
    )
    executable.chmod(0o755)
    return directory
