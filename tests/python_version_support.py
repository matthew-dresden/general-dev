"""The interpreter file `.python-version`, and the scan for an interpreter named
anywhere else.

`.python-version` is the one place that names the interpreter the suite runs on, for a
developer and for CI. `python_version_text` reads it, and a missing file fails there,
once, for every test that needs it. A value named anywhere else overrides the file, and
a value equal to the file today is a copy that differs from it after the next edit, so
`interpreter_selections` finds what gives uv an interpreter of its own in a Makefile, a
workflow step or any other script. It returns the lines it found as text, an empty list
when there is none, so a test can hold the real files to it and a test can show that it
fails when it should (`tests/test_python_version_support.py`).
"""

from __future__ import annotations

import re

from gitignore_check import repo_root

PYTHON_VERSION_FILE = ".python-version"

# The line of an interpreter as the Python feature of the image takes it: the major and
# the minor number, in ASCII digits and without a leading zero, as a release tag is
# written (`3.14`, and not `3.014` or `03.14`).
_NUMBER = r"(?:0|[1-9][0-9]*)"
_INTERPRETER_LINE = re.compile(rf"{_NUMBER}\.{_NUMBER}")

# What gives uv an interpreter of its own: UV_PYTHON, or `--python` and `-p` on a uv
# command.
_INTERPRETER_SELECTION = re.compile(
    r"\bUV_PYTHON\b|\buvx?\b[^\n]*(?<![\w-])(?:--python|-p)[ \t=]"
)


def python_version_text() -> str:
    """The text of `.python-version`, which a missing file fails to give."""
    path = repo_root() / PYTHON_VERSION_FILE
    assert path.is_file(), (
        f"{PYTHON_VERSION_FILE} is missing: it is the one place that names the "
        "interpreter the "
        "suite runs on, for a developer and for CI"
    )
    return path.read_text(encoding="utf-8")


def interpreter_line(text: str) -> str:
    """The interpreter line the text of `.python-version` holds, which the Python
    feature of the image installs. It is a major and a minor number: a patch release, a
    free-threaded suffix, an implementation prefix, a range or a word is a value the
    feature would resolve to something else or refuse in a build, so it is refused here,
    naming what the file holds."""
    line = text.strip()
    if _INTERPRETER_LINE.fullmatch(line) is None:
        raise ValueError(
            f"{PYTHON_VERSION_FILE} holds {line!r}, which is not an interpreter line "
            "written as major.minor, such as the one the Python feature of the image "
            "installs"
        )
    return line


def interpreter_selections(script: str) -> list[str]:
    """Each line of `script` that gives uv an interpreter of its own, comments left
    out."""
    logical = script.replace("\\\n", " ")
    return [
        line.strip()
        for line in logical.splitlines()
        if not line.lstrip().startswith("#") and _INTERPRETER_SELECTION.search(line)
    ]
