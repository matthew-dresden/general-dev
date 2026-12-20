"""`make init` ends by naming the next two commands, and both are commands that work as printed.

Every acting target needs `PROFILE=<name>`, and a profile has to exist before a build can use it,
so the hint that closes `make init` leads with `make profile-init PROFILE=<name> FROM=<existing>`
and then `make build PROFILE=<name>`. The recipe is run for real in a directory that holds the two
example files, so it creates or finds the two private files there and never touches the checkout's
own. Both closing lines are covered: the one printed when no placeholder is left, and the one
printed while some remain.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from test_repo_tooling_targets import _make, _root

_PRIVATE_FILES = ("shell.env", "devcontainer-environment-variables.json")
_PROFILE_INIT = "make profile-init PROFILE=<name> FROM=<existing>"
_BUILD = "make build PROFILE=<name>"
_DONE_LINE = "no placeholders left"
_NEXT_LINE = "replace the placeholders above"


def _init_in(directory: Path, *, placeholders_left: bool) -> str:
    """What `make init` prints in `directory`, which holds the two examples and both private files.

    The private files already exist, so the recipe leaves them alone and only scans them: with a
    placeholder in one of them it ends with the line that lists what remains, without it ends with
    the line that says nothing does.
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
    assert len(closing) == 1, f"expected one closing line holding {closing_marker!r}: {output!r}"
    assert _PROFILE_INIT in closing[0], closing[0]
    assert _BUILD in closing[0], closing[0]
    assert closing[0].index(_PROFILE_INIT) < closing[0].index(_BUILD), closing[0]


@pytest.mark.parametrize("placeholders_left", [False, True], ids=["done", "next"])
def test_the_closing_hint_names_no_command_that_fails_without_a_profile(
    tmp_path: Path, placeholders_left: bool
) -> None:
    output = _init_in(tmp_path, placeholders_left=placeholders_left)

    assert not re.search(r"make build(?! PROFILE=<name>)", output), output
