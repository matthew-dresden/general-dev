"""Run one function of `container.sh` alone, under a chosen bash and a chosen locale.

The rule for the URL of origin is written once in shell and once in Python
(`tests/origin_password_cases.py` holds both to one table). A function of the shell copy
is run by itself: its text is read out of `container.sh` and defined in a script, with
the library `container.sh` sources, so a helper that the rule gains is in the run
without a test naming it. The script is a file, so nothing a case writes can stall on a
pipe.

Two bash binaries matter, and a case names which it ran under:

- `/bin/bash`, which is 3.2 on macOS, the bash a developer's machine runs this script
  with;
- the first `bash` on PATH, which is whatever the machine installs after it.

They are one binary on a machine that has only one, so each distinct binary is listed
once. The locale is part of the case too: a rule that reads white space or a printable
character through the locale answers differently from one machine to the next, so the
cases that are about characters run under the C locale, under a UTF-8 locale, and under
no locale setting at all.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from conftest import _function_body
from docker_stub import command_timeout
from gd_kit.executables import resolve_executable

_ROOT = Path(__file__).resolve().parents[1]
CONTAINER_SH = _ROOT / ".devcontainer" / "remote-docker" / "container.sh"
LIB_SH = _ROOT / ".devcontainer" / "remote-docker" / "lib.sh"

# The functions of `container.sh` that take an address apart or refuse one: every
# `rdc_url_*`, every `rdc_refuse_*`, and the one that names the host of an address. The
# two that say what git printed with the address taken out of it are here too, since
# they read nothing but the text they are given.
RULE_FUNCTIONS = re.compile(
    r"^(rdc_(?:url|refuse)_\w+|rdc_remote_host|rdc_replace_all|"
    r"rdc_say_without_address)\(\)\s*\{",
    re.MULTILINE,
)

# The one entry of the rule: it applies every check in order.
RULE = "rdc_refuse_origin"


def _distinct_bashes() -> dict[str, str]:
    """The bash binaries this machine has, named for what they are, each once."""
    found: dict[str, str] = {}
    seen: set[str] = set()
    on_path = shutil.which("bash")
    for name, path in (("bin-bash", "/bin/bash"), ("path-bash", on_path)):
        if path is None or not os.access(path, os.X_OK):
            continue
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.add(real)
        found[name] = path
    return found


# Every distinct bash, by the name a test id carries.
SHELLS: dict[str, str] = _distinct_bashes()

# The locales the cases about characters run under: the C locale, a UTF-8 locale, and no
# setting at all, which is a process that inherits nothing.
LOCALES: dict[str, str | None] = {
    "c-locale": "C",
    "utf8-locale": "en_US.UTF-8",
    "no-locale": None,
}


def installed_locales() -> set[str]:
    """The names `locale -a` lists, as this machine spells them."""
    done = subprocess.run(
        [resolve_executable("locale"), "-a"],
        capture_output=True,
        text=True,
        check=False,
        timeout=command_timeout(),
    )
    assert done.returncode == 0, f"locale -a failed: {done.stderr}"
    return set(done.stdout.split())


def require_locale(name: str | None) -> None:
    """The case fails, naming the locale, when this machine does not have it.

    A bash that is told a locale it does not have prints a warning and falls back to the
    C locale, which would make a case about a UTF-8 locale pass for the wrong reason.
    """
    if name is None:
        return
    spellings = {name, name.replace("UTF-8", "utf8"), name.replace("UTF-8", "utf-8")}
    assert spellings & installed_locales(), (
        f"the locale {name} is not installed, so a case about it would run under the "
        "C locale and prove nothing"
    )


def function_script(tmp_path: Path, call: str) -> Path:
    """A script that defines the functions of the rule, taken from `container.sh`, and
    then runs `call`."""
    text = CONTAINER_SH.read_text(encoding="utf-8")
    definitions = "".join(
        f"{name}() {{\n{_function_body(name, text)}\n}}\n"
        for name in dict.fromkeys(RULE_FUNCTIONS.findall(text))
    )
    script = tmp_path / "function.sh"
    script.write_text(
        f'set -euo pipefail\nsource "{LIB_SH}"\n{definitions}{call}\n',
        encoding="utf-8",
    )
    return script


def run_call(
    tmp_path: Path,
    call: str,
    *arguments: str,
    login_shell: str | None = None,
    locale: str | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """`call`, which is shell text that reads `$1` and the arguments after it, run with
    the functions of the rule defined, under `login_shell` (the first bash on PATH when
    none is named) and `locale` (no locale setting when none is named).

    The child's standard input is none, and its environment holds PATH, HOME and the
    locale and nothing else. The output is bytes, so a character that no locale decodes
    is not lost.
    """
    require_locale(locale)
    environment = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    if locale is not None:
        environment["LC_ALL"] = locale
    return subprocess.run(
        [
            login_shell or resolve_executable("bash"),
            str(function_script(tmp_path, call)),
            *arguments,
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env=environment,
        check=False,
        timeout=command_timeout(),
    )


def run_function(
    tmp_path: Path,
    name: str,
    argument: str,
    *,
    login_shell: str | None = None,
    locale: str | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """`name` of `container.sh` run alone over `argument`."""
    return run_call(
        tmp_path, f'{name} "$1"', argument, login_shell=login_shell, locale=locale
    )


def text(done: subprocess.CompletedProcess[bytes]) -> tuple[str, str]:
    """The standard output and the standard error of `done`, as text, with any byte that
    is not UTF-8 shown and not dropped."""
    return (
        done.stdout.decode("utf-8", errors="backslashreplace"),
        done.stderr.decode("utf-8", errors="backslashreplace"),
    )
