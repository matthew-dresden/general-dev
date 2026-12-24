"""A command a script or a target prints for the reader to run is a command that works
as printed.

A container belongs to a profile, so a command that acts on one carries
`PROFILE=<name>`: without it the target refuses, and a hint that sends a reader to a
refusal is worse than no hint. A test that only looks for a removed token cannot see a
command that is missing a variable, so these cases read the printed text itself and ask
the two questions a reader's next step depends on:

- the commands `make instance-deploy` prints once an instance has converged are each
  accepted by `make -n` as printed, and each acting one names the profile it acts for
  (and not an instance, because a profile's engine names the instance);
- no printed text of the Makefile, of the scripts under `.devcontainer`, of the examples
  a reader copies or of a workflow tells the reader to run an acting target without
  saying which container.

Where a command is printed a placeholder stands for a value the reader supplies, so the
cases put a name in its place before they ask `make` about it.
"""

from __future__ import annotations

import os
import re
import shlex
from functools import cache
from pathlib import Path

import pytest
from acting_targets import commands, unselected
from conftest import _makefile_text
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from docker_stub import run
from gitfixtures import tracked_files
from test_makefile_contract import _target_recipe_body

_TIMEOUT_ENV_VAR = "PRINTED_COMMANDS_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

# The one name every placeholder of a printed command is replaced with, and the name
# given to the instance a deploy converged.
_PROFILE = "demo"
_INSTANCE = "demo-instance"
_PLACEHOLDER = re.compile(r"<(?:name|existing)>")

# What a printf format holds that is not text for the reader: colour codes and line
# ends.
_COLOUR = re.compile(r"\\033\[[0-9;]*m")

# The line a deploy prints before the chain, and the first quoted word of each line of
# it.
_CONVERGED = "converged. Next, in order:"
_FORMAT = re.compile(r"printf '([^']*)'")

# Where the text a reader copies from lives: the scripts and examples of the dev
# container, the two examples at the root, and the workflows. Markdown belongs to the
# documentation tests.
_PRINTING_PATHSPEC = (
    ".devcontainer",
    ".github/workflows",
    "shell.env.example",
    "devcontainer-environment-variables.json.example",
)
_EXAMPLE_SUFFIX = ".example"


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _timeout() -> float:
    return read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)


def _printed_chain() -> list[str]:
    """Each line `make instance-deploy` prints after an instance converged, as a reader
    sees it."""
    recipe = _target_recipe_body(_makefile_text(), "instance-deploy")
    assert _CONVERGED in recipe, (
        "instance-deploy no longer prints the chain this case reads"
    )
    tail = recipe.split(_CONVERGED, 1)[1]
    lines: list[str] = []
    for printed in _FORMAT.findall(tail):
        text = _COLOUR.sub("", printed).replace("\\n", "").replace("%s", _INSTANCE)
        lines.append(_PLACEHOLDER.sub(_PROFILE, text))
    return lines


def _make_words(line: str) -> list[str]:
    """The words of the `make` command a printed line holds, without the comment that
    follows."""
    command = line[line.index("make ") :].split(" #", 1)[0]
    return shlex.split(command)[1:]


def test_the_chain_instance_deploy_prints_leads_to_a_running_container_by_profile() -> (
    None
):
    text = "\n".join(line for line in _printed_chain() if "make " in line)

    found = commands(text)

    assert [command.target for command in found] == ["profile-init", "up"], (
        "a converged instance leads to a profile for it, then `make up` for that "
        "profile: " + text
    )
    assert "FROM" in dict(found[0].assignments), (
        f"{found[0].text} copies no existing profile"
    )
    assert "engine.instance" in text and _INSTANCE in text, (
        "the reader is told the profile's engine.instance must name this instance: "
        + text
    )


def test_every_instance_deploy_acting_command_names_a_profile_and_no_instance() -> None:
    text = "\n".join(line for line in _printed_chain() if "make " in line)

    found = commands(text)

    assert found, text
    for command in found:
        assert command.selects_a_container, f"{command.text} names no profile: {text}"
        assert "INSTANCE" not in dict(command.assignments), (
            f"{command.text} names an instance, which the profile's engine already does"
        )


def test_make_accepts_every_command_instance_deploy_prints_as_printed(
    tmp_path: Path,
) -> None:
    printed = [line for line in _printed_chain() if "make " in line]
    assert printed, "instance-deploy prints no make command after a converge"
    environment = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}

    for line in printed:
        words = _make_words(line)
        done = run(
            ["make", "-n", "--no-print-directory", *words], environment, cwd=_root()
        )
        assert done.returncode == 0, (
            f"`make {' '.join(words)}` was printed and is refused: {done}"
        )


def _printed_lines_of_the_makefile() -> str:
    """Every `printf` line of the Makefile but those of `make help`, whose rows are
    descriptions."""
    text = _makefile_text()
    help_recipe = _target_recipe_body(text, "help")
    outside_help = text.replace(help_recipe, "")
    return "\n".join(line for line in outside_help.splitlines() if "printf" in line)


def test_no_printed_line_of_the_makefile_runs_an_acting_target_without_a_profile() -> (
    None
):
    found = unselected(_printed_lines_of_the_makefile())

    assert [command.text for command in found] == []


def _readable_text(name: str) -> str | None:
    """The text a reader of `name` is shown: every line of an example, the code lines of
    a script.

    A comment in a script is a note to its maintainer; a comment in an example is what a
    reader is told to do, so an example is read whole. A file that is not text has
    nothing to read.
    """
    path = _root() / name
    if path.is_symlink() or not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None
    if name.endswith(_EXAMPLE_SUFFIX):
        return text
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


@cache
def _printing_files() -> tuple[str, ...]:
    """The tracked files that hold text a reader copies from, which are all but the
    Markdown."""
    names = tracked_files(_root(), *_PRINTING_PATHSPEC, timeout=_timeout())
    return tuple(
        name
        for name in names
        if not name.endswith(".md") and _readable_text(name) is not None
    )


def test_the_scan_of_printed_files_reads_the_files_it_is_about() -> None:
    names = _printing_files()

    assert ".devcontainer/devcontainer-functions.sh" in names
    assert ".devcontainer/project-setup.local.sh.example" in names
    assert ".devcontainer/remote-docker/container.sh" in names
    assert any(name.startswith(".github/workflows/") for name in names)


@pytest.mark.parametrize("name", _printing_files())
def test_no_script_or_example_tells_the_reader_to_run_an_acting_target_with_no_profile(
    name: str,
) -> None:
    text = _readable_text(name)

    assert text is not None
    assert [command.text for command in unselected(text)] == []
