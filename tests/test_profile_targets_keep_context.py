"""A target that acts on a profile never switches the machine's docker context.

The active docker context is what every other terminal's plain `docker` talks to. A
profile names its engine and every command of a profile target is aimed at it
(`ENGINE`, `DOCKER_CONTEXT`, `--context`), so none of them has a reason to move it, and
one that does sends an unrelated command in another window to the wrong engine. Only the
targets whose purpose is to point the machine at an engine (`make local`, `make
disconnect` and `make remote`, which asks `connect-start` for the switch) call `docker
context use`.

Four cases hold that:

- every acting target that reaches docker runs over the recording stand-in, and the
  stand-in is shown to have heard no `docker context use`. A second case runs `make
  local` over the same stand-in and shows it does hear one, so the silence of the others
  is a finding and not a stand-in that cannot hear it;
- the three acting targets that act on a profile file or a sign-in are read from the
  recipes `make -n` prints, which run nothing;
- no source a profile target can reach issues `docker context use`, whatever the kind of
  engine behind it. The forward a profile target opens runs the transport's `connect` in
  a daemon, which is not a recipe, so the scan reads the Python and the shell, and the
  one place a Makefile recipe does is `disconnect`, behind `make local`, and
  `connect-start`, when `make remote` asks it to.

What the stand-in does not reach: it runs a profile whose engine is the local one, so
the branches of `rdc_up` that open a remote engine's forward are not run here. They
are covered by the scan above and by the pins on `rdc_up` in
`test_engine_container_path.py`, which read its text. The scan reads every spelling of
the command (see `_SWITCH_IN_SHELL` and `_SWITCH_IN_PYTHON`), a shell string that has a
prefix on its line included, but not one built at run time from pieces and not one on a
later line of a multi-line shell script held in a Python string.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest
from acting_targets import ACTING_TARGETS
from build_support import LOCAL_CONTEXT, Build
from devcontainer_config.repo import find_root
from docker_stub import StubKit, run

# The acting targets that act on a profile file or on a sign-in, which a profile names
# and no container.
NO_CONTAINER_TARGETS = ("profile-init", "profile-validate", "ci-git-credentials")

# The acting targets that select a container and reach docker through container.sh.
CONTAINER_TARGETS = tuple(
    target for target in ACTING_TARGETS if target not in NO_CONTAINER_TARGETS
)

# The targets of the Makefile that run `docker context use`.
SWITCHING_RECIPES = {"disconnect", "connect-start"}

# The folders whose Python and shell a profile target runs, from the root.
SOURCE_FOLDERS = (
    ".devcontainer",
    ".claude/plugins/devcontainer/scripts",
    "packages",
)

# The words `context use` in shell, however docker is named before them and however the
# words are quoted: `docker context use`, `docker 'context' use`, `"$BIN" context use`.
_SWITCH_IN_SHELL = re.compile(
    r"""(?<![\w-])["']?context["']?\s+["']?use["']?(?![\w-])"""
)
# In Python, an argv holding the words, or a string that is itself the command, bare or
# after what a shell reads as a command boundary or a command prefix on its line:
# `"cd x && docker context use y"`, `"sudo docker context use y"`. A message that tells
# a person to run it, such as a remedy, is neither.
_COMMAND_BOUNDARY = r"(?:&&|\|\||[;|(`]|\b(?:sudo|exec|env|command|nohup|time)\b)"
_SHELL_PREFIX = rf"""(?:[^"'\n]*{_COMMAND_BOUNDARY}\s*)?"""
_SWITCH_IN_PYTHON = re.compile(
    rf"""["']{_SHELL_PREFIX}docker\s+context\s+use\b"""
    r"""|["']context["']\s*,\s*["']use["']"""
)
_TARGET_LINE = re.compile(r"^([A-Za-z0-9_.-]+):(?!=)")


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _switches(kit: StubKit) -> list[str]:
    return [line for line in kit.docker.lines() if line.startswith("context use")]


def _code(path: Path) -> str:
    """The text of `path` without its comment lines."""
    return "\n".join(
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )


@pytest.mark.parametrize("target", CONTAINER_TARGETS)
def test_an_acting_target_that_reaches_docker_never_switches_the_active_context(
    tmp_path: Path, target: str
) -> None:
    build = Build(tmp_path)

    build.make(target)

    assert _switches(build.kit) == [], f"make {target} ran `docker context use`"


def test_the_stand_in_hears_the_switch_make_local_makes(tmp_path: Path) -> None:
    """The recording stand-in sees `docker context use`, so its silence elsewhere
    counts."""
    build = Build(tmp_path)

    done = build.make("local")

    assert done.returncode == 0, done.stderr
    assert _switches(build.kit) == [f"context use {LOCAL_CONTEXT}"]


@pytest.mark.parametrize("target", NO_CONTAINER_TARGETS)
def test_an_acting_target_that_selects_no_container_has_no_switch_in_its_recipe(
    target: str,
) -> None:
    make = shutil.which("make")
    assert make is not None, "make must be installed on the machine running this suite"
    root = _root()

    printed = run(
        [make, "-n", "--no-print-directory", target, "PROFILE=demo"],
        {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "")},
        cwd=root,
    )

    assert printed.returncode == 0, printed.stderr
    assert printed.stdout.strip(), f"make -n {target} printed no recipe"
    assert not _SWITCH_IN_SHELL.search(printed.stdout), printed.stdout


@pytest.mark.parametrize(
    "spelling",
    [
        "docker context use engine",
        "docker  context  use engine",
        "docker 'context' use engine",
        'docker "context" use engine',
        '"$BIN" context use engine',
        "$docker context use engine",
        '${DOCKER} context use "$ctx"',
    ],
)
def test_the_shell_scan_reads_every_spelling_of_the_switch(spelling: str) -> None:
    assert _SWITCH_IN_SHELL.search(spelling), spelling


@pytest.mark.parametrize(
    "spelling",
    [
        'run(["docker", "context", "use", name])',
        "run(['docker', 'context', 'use', name])",
        'run(("docker", "context",\n "use", name))',
        'subprocess.run("docker context use engine", shell=True)',
        'subprocess.run(f"docker context use {name}", shell=True)',
        'subprocess.run("cd x && docker context use y", shell=True)',
        'subprocess.run("sudo docker context use y", shell=True)',
        'subprocess.run(f"cd {path} && docker context use {name}", shell=True)',
        'subprocess.run("true || docker context use y", shell=True)',
    ],
)
def test_the_python_scan_reads_every_spelling_of_the_switch(spelling: str) -> None:
    assert _SWITCH_IN_PYTHON.search(spelling), spelling


_NOT_A_SWITCH = [
    "docker context show",
    "docker context ls --format '{{.Name}}'",
    "docker context inspect engine",
    "the context used by the run",
]


@pytest.mark.parametrize("text", _NOT_A_SWITCH)
def test_the_shell_scan_ignores_what_does_not_switch_the_context(text: str) -> None:
    assert not _SWITCH_IN_SHELL.search(text), text


@pytest.mark.parametrize(
    "text",
    [
        *_NOT_A_SWITCH,
        'remedy="Select a context: docker context use <name>"',
        'hint = "to switch, run docker context use <name>"',
    ],
)
def test_the_python_scan_ignores_what_does_not_switch_the_context(text: str) -> None:
    """A message that tells a person to run the command is not a run of it: only a
    string that is itself the command, or an argv holding its words, counts."""
    assert not _SWITCH_IN_PYTHON.search(text), text


def test_no_source_a_profile_target_reaches_issues_docker_context_use() -> None:
    root = _root()
    sources = sorted(
        path
        for folder in SOURCE_FOLDERS
        for suffix in ("*.sh", "*.py")
        for path in (root / folder).rglob(suffix)
        if "node_modules" not in path.parts and "__pycache__" not in path.parts
    )
    assert sources, "the scan found no source to read; its folders are stale"
    found = [
        str(path.relative_to(root))
        for path in sources
        if (_SWITCH_IN_PYTHON if path.suffix == ".py" else _SWITCH_IN_SHELL).search(
            _code(path)
        )
    ]
    assert found == [], (
        f"these sources run `docker context use`, which moves the machine's engine: "
        f"{found}"
    )


def test_the_only_recipes_that_run_docker_context_use_are_the_switching_ones() -> None:
    target = ""
    found: set[str] = set()
    for line in _code(_root() / "Makefile").splitlines():
        header = _TARGET_LINE.match(line)
        if header:
            target = header.group(1)
        if line.startswith("\t") and _SWITCH_IN_SHELL.search(line):
            found.add(target)
    assert found == SWITCHING_RECIPES
