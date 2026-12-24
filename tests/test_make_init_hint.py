"""`make init` ends by naming the next two commands, and both are commands that work as
printed.

Every acting target needs `PROFILE=<name>`, and a profile has to exist before a build
can use it, so the hint that closes `make init` leads with
`make profile-init PROFILE=<name> FROM=<existing>` and then `make build PROFILE=<name>`.
The recipe is run for real in a directory that holds the two example files, so it
creates or finds the two private files there and never touches the checkout's own. Both
closing lines are covered: the one printed when no placeholder is left, and the one
printed while some remain.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from devcontainer_config import repo
from test_repo_tooling_targets import _make, _root

_PRIVATE_FILES = ("shell.env", "devcontainer-environment-variables.json")
_PROFILE_INIT = "make profile-init PROFILE=<name> FROM=<existing>"
_BUILD = "make build PROFILE=<name>"
_DONE_LINE = "no placeholders left"
_NEXT_LINE = "replace the placeholders above"


def _init_in(directory: Path, *, placeholders_left: bool) -> str:
    """What `make init` prints in `directory`, which holds the two examples and both
    private files.

    The private files already exist, so the recipe leaves them alone and only scans
    them: with a placeholder in one of them it ends with the line that lists what
    remains, without it ends with the line that says nothing does.
    """
    root = _root()
    for name in _PRIVATE_FILES:
        shutil.copyfile(root / f"{name}.example", directory / f"{name}.example")
        body = "KEY=<placeholder>\n" if placeholders_left else "KEY=value\n"
        (directory / name).write_text(body, encoding="utf-8")
    done = _make("-C", str(directory), "-f", str(root / "Makefile"), "init")
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.mark.parametrize(
    ("placeholders_left", "closing_marker"),
    [(False, _DONE_LINE), (True, _NEXT_LINE)],
    ids=["no placeholder left", "placeholders left"],
)
def test_the_closing_hint_leads_with_the_profile_commands(
    tmp_path: Path, placeholders_left: bool, closing_marker: str
) -> None:
    output = _init_in(tmp_path, placeholders_left=placeholders_left)

    closing = [line for line in output.splitlines() if closing_marker in line]
    assert len(closing) == 1, (
        f"expected one closing line holding {closing_marker!r}: {output!r}"
    )
    assert _PROFILE_INIT in closing[0], closing[0]
    assert _BUILD in closing[0], closing[0]
    assert closing[0].index(_PROFILE_INIT) < closing[0].index(_BUILD), closing[0]


@pytest.mark.parametrize("placeholders_left", [False, True], ids=["done", "next"])
def test_the_closing_hint_names_no_command_that_fails_without_a_profile(
    tmp_path: Path, placeholders_left: bool
) -> None:
    output = _init_in(tmp_path, placeholders_left=placeholders_left)

    assert not re.search(r"make build(?! PROFILE=<name>)", output), output


# What a reader types where the examples ask for a value of their own.
_FILLED_VALUE = "filled"
_PLACEHOLDER = re.compile(r"<[^<>]*>")


def _fill_in(path: Path) -> None:
    """Replace every placeholder a reader has to replace: those on a line that is not a
    comment.

    A comment line of an example is prose, and it may name a placeholder of its own (the
    example of a command to run), which a reader is never asked to replace.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    filled = [
        line if line.lstrip().startswith("#") else _PLACEHOLDER.sub(_FILLED_VALUE, line)
        for line in lines
    ]
    path.write_text("\n".join(filled) + "\n", encoding="utf-8")


def _init_example_files(directory: Path) -> str:
    """What `make init` prints in `directory`, which holds the real examples and no
    private file."""
    root = _root()
    for name in _PRIVATE_FILES:
        shutil.copyfile(root / f"{name}.example", directory / f"{name}.example")
    done = _make("-C", str(directory), "-f", str(root / "Makefile"), "init")
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_the_examples_end_with_no_placeholders_left_once_a_reader_has_filled_them(
    tmp_path: Path,
) -> None:
    """The shipped examples are what a reader fills, so the check must be able to reach
    its end."""
    first = _init_example_files(tmp_path)
    assert _NEXT_LINE in first, (
        "the examples ship with values for the reader to replace"
    )
    for name in _PRIVATE_FILES:
        _fill_in(tmp_path / name)

    second = _init_example_files(tmp_path)

    assert _DONE_LINE in second, second
    assert "[TODO]" not in second, second


def test_a_placeholder_in_a_comment_is_not_counted_and_one_in_a_value_is(
    tmp_path: Path,
) -> None:
    root = _root()
    comment = "# run make build PROFILE=<name>\n"
    for name, value in zip(
        _PRIVATE_FILES, ("KEY=<your value>", "KEY=value"), strict=True
    ):
        shutil.copyfile(root / f"{name}.example", tmp_path / f"{name}.example")
        (tmp_path / name).write_text(f"{comment}{value}\n", encoding="utf-8")

    done = _make("-C", str(tmp_path), "-f", str(root / "Makefile"), "init")

    assert done.returncode == 0, done.stderr
    listed = [
        line.strip()
        for line in done.stdout.splitlines()
        if line.startswith(" " * 10 + "<")
    ]
    assert listed == ["<your value>"], done.stdout
    assert "shell.env has 1 placeholder(s)" in done.stdout, done.stdout
    assert "devcontainer-environment-variables.json has" not in done.stdout, done.stdout


def test_bash_env_in_the_example_is_the_workspace_the_container_mounts_it_in() -> None:
    """The container's workspace is pinned, so the example holds the path and asks for
    no name."""
    root = _root()
    text = (root / "shell.env.example").read_text(encoding="utf-8")

    found = re.findall(r"^export BASH_ENV='([^']*)'$", text, flags=re.MULTILINE)

    assert found == [f"{repo.container_workspace(root)}/{repo.SHELL_ENV}"]
