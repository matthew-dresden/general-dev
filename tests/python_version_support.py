"""The interpreter file `.python-version`, the line the image installs, and the scan for
an interpreter named anywhere else.

`.python-version` is the one place that names the interpreter the suite runs on, for a
developer and for CI. `python_version_text` reads it, and a missing file fails there,
once, for every test that needs it. A value named anywhere else overrides the file, and
a value equal to the file today is a copy that differs from it after the next edit, so
`interpreter_selections` finds what gives uv an interpreter of its own in a Makefile, a
workflow step or any other script. It returns the lines it found as text, an empty list
when there is none, so a test can hold the real files to it and a test can show that it
fails when it should (`tests/test_python_version_support.py`).

The interpreter of the image is another line, which the file does not name: the
`version` of the Python feature in `.devcontainer/devcontainer.json`.
`interpreter_line` reads it as the numbers it is made of, `requires_python_floor` and
`FIRST_LINE_THE_FEATURE_CANNOT_VERIFY` bound it from below and from above, and a test
holds it between them (`tests/test_latest_versions.py`).
"""

from __future__ import annotations

import re
import tomllib

from gitignore_check import repo_root

PYTHON_VERSION_FILE = ".python-version"

FIRST_LINE_THE_FEATURE_CANNOT_VERIFY = (3, 14)
"""The first interpreter line the Python feature of the image cannot verify, as its
major and its minor number, and the one place a test names it.

For Python 3.14 and later the feature verifies a download only with cosign, and asks
python.org for `Python-<release>.tgz.sig` and `Python-<release>.tgz.pem`. python.org
publishes the `.sig`, a `.crt` and a `.sigstore`, and no `.pem`, for every release that
was measured: 3.13.0, 3.13.9, 3.14.0, 3.14.4 and 3.14.11. So the feature installs
3.14 and later without verifying them and prints a warning line, whatever the patch
release is, and a real build of 3.14.11 was refused for that reason
(`tests/data/python-feature-unverified-install-3.14.11.txt`). A line below this one is
verified with GPG, which ends the build when it fails. The image stays on a line below
this one until the feature, or another way to install the interpreter, verifies this
line.
"""

# The line of an interpreter as the Python feature of the image takes it: the major and
# the minor number, in ASCII digits and without a leading zero, as a release tag is
# written (`3.14`, and not `3.014` or `03.14`).
_NUMBER = r"(?:0|[1-9][0-9]*)"
_INTERPRETER_LINE = re.compile(rf"({_NUMBER})\.({_NUMBER})")

# A floor of `requires-python`, as the project writes it: `>=3.11`.
_FLOOR = re.compile(rf">=\s*({_NUMBER})\.({_NUMBER})")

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


def interpreter_line(text: str, source: str) -> tuple[int, int]:
    """The major and the minor number of the interpreter line `text` holds, as the
    Python feature of the image takes it. `source` says where the text was read, so that
    the refusal names it. The text is taken as it is, with no blank around it: a patch
    release, a free-threaded suffix, an implementation prefix, a range, a word or a
    newline is a value the feature would resolve to something else or refuse in a
    build, so it is refused here, naming what the text holds."""
    match = _INTERPRETER_LINE.fullmatch(text)
    if match is None:
        raise ValueError(
            f"{source} holds {text!r}, which is not an interpreter line written as "
            "major.minor, such as the one the Python feature of the image installs"
        )
    return int(match.group(1)), int(match.group(2))


def floor_of(requires_python: str) -> tuple[int, int]:
    """The major and the minor number of the floor a `requires-python` gives, which is
    the one form the project writes (`>=3.11`). Another form fails, naming it."""
    match = _FLOOR.fullmatch(requires_python)
    assert match is not None, (
        f"requires-python {requires_python!r} is not a floor this test reads"
    )
    return int(match.group(1)), int(match.group(2))


def requires_python_floor() -> tuple[int, int]:
    """The oldest interpreter line `requires-python` in `pyproject.toml` allows."""
    project = tomllib.loads((repo_root() / "pyproject.toml").read_text("utf-8"))
    return floor_of(project["project"]["requires-python"])


def interpreter_selections(script: str) -> list[str]:
    """Each line of `script` that gives uv an interpreter of its own, comments left
    out."""
    logical = script.replace("\\\n", " ")
    return [
        line.strip()
        for line in logical.splitlines()
        if not line.lstrip().startswith("#") and _INTERPRETER_SELECTION.search(line)
    ]
