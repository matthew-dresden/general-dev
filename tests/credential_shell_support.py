"""`rdc_git_credentials` of `container.sh` run alone, with a stand-in `git`.

`rdc_git_credentials` asks this machine's git for the credential of a URL, under a
bound in time, and the cases that read how it answers each status of that call run it
by itself over a stand-in `git` that exits with the status the case gives. The
functions it uses are defined from the text of `container.sh` beside it, and so is the
list of variables it tells git (`RDC_NO_PROMPT_ENV`), so what runs is what the build
runs. The call is made twice, as a plain command and inside the command substitution
`container.sh` reads it through, since a failing step ends the script in the first and
only the subshell in the second.

The stand-in `git` records what it was given, one file each in `record`: its arguments,
the two variables that keep it from prompting, and what it read on its standard input.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from conftest import _function_body
from docker_stub import command_timeout
from origin_shell_support import CONTAINER_SH, LIB_SH

# The function under test, and every function of `container.sh` it uses.
FUNCTIONS = (
    "rdc_git_credentials",
    "rdc_timeout_command",
    "rdc_require_whole_seconds",
    "rdc_remote_host",
    "rdc_url_authority",
    "rdc_url_scheme",
    "rdc_make",
)

# The line of `container.sh` that lists what git is told so that it never prompts, the
# lines that name the statuses the call is read by, and the line that names the call.
NO_PROMPT_LINE = re.compile(r"^RDC_NO_PROMPT_ENV=\(.*\)$", re.MULTILINE)
STATUS_LINES = re.compile(r"^RDC_STATUS_[A-Z_]+=[0-9]+$", re.MULTILINE)
CREDENTIAL_CALL_LINE = re.compile(r'^RDC_CREDENTIAL_CALL=".*"$', re.MULTILINE)

# The origin a case asks about. Its path is not the host, so a message that names the
# path names the URL and not the host.
URL = "https://git.example.invalid:8443/team/the-repository.git"
HOST = "git.example.invalid:8443"
PATH_OF_URL = "team/the-repository"

CREDENTIAL = ("builder", "secret")

_STAND_IN = """#!/bin/sh
printf '%s\\n' "$*" > "$STAND_IN_RECORD/argv"
env | grep -E '^(GIT_TERMINAL_PROMPT|GCM_INTERACTIVE)=' | sort > "$STAND_IN_RECORD/env"
cat > "$STAND_IN_RECORD/stdin"
if [ "$STAND_IN_STATUS" -ne 0 ]; then
  echo 'fatal: no credential' >&2
  exit "$STAND_IN_STATUS"
fi
printf 'username=%s\\npassword=%s\\n' "$STAND_IN_USER" "$STAND_IN_SECRET"
"""


@dataclass(frozen=True)
class Asked:
    """What one run of the function did, and what the stand-in `git` saw."""

    done: subprocess.CompletedProcess[str]
    argv: str
    environment: list[str]
    stdin: str


def variables() -> str:
    """The lines of `container.sh` that set what the credential call uses: the list of
    variables git is told, the statuses the call is read by, and what a refusal calls
    the call."""
    text = CONTAINER_SH.read_text(encoding="utf-8")
    found = NO_PROMPT_LINE.findall(text)
    assert len(found) == 1, f"container.sh lists the no-prompt variables {len(found)}x"
    statuses = STATUS_LINES.findall(text)
    assert len(statuses) == 2, f"container.sh names {len(statuses)} statuses, not 2"
    named = CREDENTIAL_CALL_LINE.findall(text)
    assert len(named) == 1, f"container.sh names the credential call {len(named)}x"
    return "\n".join([found[0], *statuses, named[0], ""])


def definitions() -> str:
    """The text that defines `FUNCTIONS` and the variables they use, as `container.sh`
    writes them."""
    text = CONTAINER_SH.read_text(encoding="utf-8")
    functions = "".join(
        f"{name}() {{\n{_function_body(name, text)}\n}}\n" for name in FUNCTIONS
    )
    return variables() + functions


def ask(
    tmp_path: Path,
    status: int,
    *,
    seconds: str | None,
    login_shell: str,
    path: str | None = None,
    stand_in: bool = True,
) -> Asked:
    """`rdc_git_credentials` over `URL`, with `CREDENTIAL_HELPER_TIMEOUT` set to
    `seconds` (unset when None), under `login_shell`.

    A stand-in `git` first on PATH exits with `status`, and answers with `CREDENTIAL`
    when that is 0. `path` is the whole PATH when a case names one, and `stand_in` false
    leaves the stand-in out of it.
    """
    record = tmp_path / "record"
    record.mkdir(exist_ok=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    git = bin_dir / "git"
    git.write_text(_STAND_IN, encoding="utf-8")
    git.chmod(0o755)
    script = tmp_path / "ask.sh"
    script.write_text(
        "set -euo pipefail\n"
        f'source "{LIB_SH}"\n'
        "RDC_COMMAND=build\n"
        "PROFILE=demo\n"
        f"{definitions()}"
        f"rdc_git_credentials '{URL}' > /dev/null\n"
        'echo "direct call returned"\n'
        f"echo \"substitution: [$(rdc_git_credentials '{URL}')]\"\n",
        encoding="utf-8",
    )
    folders = [str(bin_dir)] if stand_in else []
    environment = {
        "PATH": path
        if path is not None
        else os.pathsep.join([*folders, os.environ["PATH"]]),
        "HOME": str(tmp_path),
        "STAND_IN_RECORD": str(record),
        "STAND_IN_STATUS": str(status),
        "STAND_IN_USER": CREDENTIAL[0],
        "STAND_IN_SECRET": CREDENTIAL[1],
    }
    if seconds is not None:
        environment["CREDENTIAL_HELPER_TIMEOUT"] = seconds
    done = subprocess.run(
        [login_shell, str(script)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=environment,
        check=False,
        timeout=command_timeout(),
    )

    def recorded(name: str) -> str:
        found = record / name
        return found.read_text(encoding="utf-8") if found.exists() else ""

    return Asked(
        done,
        recorded("argv").strip(),
        recorded("env").splitlines(),
        recorded("stdin"),
    )
