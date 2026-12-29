"""Every place that runs `devcontainer_config` puts the `gd_kit` source tree on
`PYTHONPATH` too.

`devcontainer_config` imports `gd_kit` (the git hooks, the secret detectors, the shared
command runner), and this repository reaches both packages through `PYTHONPATH` alone:
the root is not a package and `make test` installs nothing from this repository. A
caller that names only the scripts directory therefore fails at import time with
`ModuleNotFoundError`, and only when that caller runs, which for a shell helper is the
first time an operator uses it. These cases hold the callers to one definition:

- `.devcontainer/remote-docker/lib.sh` defines `RD_PYTHONPATH` once, with both
  directories, and every other remote-docker script uses it rather than rebuilding the
  path;
- `.devcontainer/.devcontainer.postcreate.sh` names both directories;
- no tracked file outside the test suite tells a reader to set `PYTHONPATH` to the
  scripts directory alone, whether in a command line or in a sentence that names the
  path without the command.

The cases that run shell run the real `lib.sh`, which only defines variables and
functions when sourced.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import _function_body, _postcreate_text
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gd_kit.executables import resolve_executable
from markdown_blocks import blocks

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "PYTHON_PATH_WIRING_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

_REMOTE_DOCKER = Path(".devcontainer") / "remote-docker"
_SCRIPTS_RELATIVE = Path(".claude") / "plugins" / "devcontainer" / "scripts"
_KIT_RELATIVE = Path("packages") / "gd-kit" / "src"
_SHELL_SCRIPTS = ("container.sh", "certs.sh", "push-secrets.sh", "lib.sh")


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _text(relative: Path) -> str:
    return (_root() / relative).read_text(encoding="utf-8")


def _bash() -> str:
    bash = shutil.which("bash")
    assert bash is not None, (
        "bash must be installed on the machine running this test suite"
    )
    return bash


def _sourced_python_path() -> str:
    """`RD_PYTHONPATH` as `lib.sh` leaves it once sourced."""
    lib = _root() / _REMOTE_DOCKER / "lib.sh"
    done = subprocess.run(
        [
            _bash(),
            "-c",
            'source "$1" && printf "%s" "$RD_PYTHONPATH"',
            "bash",
            str(lib),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def _tracked_text_files_outside_tests() -> list[Path]:
    """Every file git tracks or would track, except the tests, that holds readable
    text."""
    done = subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(_root()),
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    files: list[Path] = []
    for name in done.stdout.splitlines():
        path = _root() / name
        if name.startswith("tests/") or not path.is_file() or path.is_symlink():
            continue
        try:
            path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        files.append(Path(name))
    return files


# ---------------------------------------------------------------------------
# the remote-docker shell scripts
# ---------------------------------------------------------------------------


def test_lib_defines_the_python_path_once() -> None:
    assignments = re.findall(
        r"^RD_PYTHONPATH=", _text(_REMOTE_DOCKER / "lib.sh"), re.MULTILINE
    )

    assert len(assignments) == 1


def test_the_defined_path_holds_both_source_trees_and_both_import() -> None:
    path = _sourced_python_path()
    lib_dir = _root() / _REMOTE_DOCKER

    directories = [(lib_dir / part).resolve() for part in path.split(":")]

    assert directories == [
        (_root() / _SCRIPTS_RELATIVE).resolve(),
        (_root() / _KIT_RELATIVE).resolve(),
    ]
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import sys; sys.path[:0] = sys.argv[1:]; "
            "import devcontainer_config.cli, gd_kit.githooks, gd_kit.secrets_scan",
            *map(str, directories),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("name", _SHELL_SCRIPTS)
def test_every_python_path_assignment_in_a_remote_docker_script_uses_the_one_definition(
    name: str,
) -> None:
    text = _text(_REMOTE_DOCKER / name)

    values = re.findall(r'\bPYTHONPATH=("[^"]*"|\S+)', text)

    # lib.sh defines the one path, and push-secrets.sh runs no python3 at
    # all any more: its store publish and the CLI reads it made are gone
    # with the last store kind, so it has no path to set.
    assert values or name in ("lib.sh", "push-secrets.sh"), (
        f"{name} no longer sets PYTHONPATH anywhere"
    )
    assert set(values) <= {'"$RD_PYTHONPATH"'}, (
        f"{name} builds its own path: {sorted(set(values))}"
    )


@pytest.mark.parametrize("name", _SHELL_SCRIPTS)
def test_no_remote_docker_script_keeps_a_private_copy_of_the_scripts_directory(
    name: str,
) -> None:
    text = _text(_REMOTE_DOCKER / name)

    assert not re.search(r"\bscripts_dir\b|\bSCRIPTS_DIR\b", text)
    if name != "lib.sh":
        assert "plugins/devcontainer/scripts" not in text


def test_the_scripts_that_run_python_take_the_definition_from_lib() -> None:
    for name in ("container.sh", "certs.sh", "push-secrets.sh"):
        assert re.search(
            r"^source .*lib\.sh", _text(_REMOTE_DOCKER / name), re.MULTILINE
        ), name


# ---------------------------------------------------------------------------
# postCreate
# ---------------------------------------------------------------------------


def test_postcreate_names_the_kit_source_directory_beside_the_scripts_directory() -> (
    None
):
    text = _postcreate_text()

    assert re.search(
        r'^GD_KIT_SRC_DIR="\$\{WORK_DIR\}/packages/gd-kit/src"$', text, re.MULTILINE
    )
    assert re.search(
        r'^DEVCONTAINER_SCRIPTS_DIR="\$\{WORK_DIR\}/\.claude/plugins/devcontainer/scripts"$',
        text,
        re.MULTILINE,
    )


def test_the_render_helper_and_its_hint_put_both_directories_on_the_path() -> None:
    body = _function_body("render_hostcreds_shell_block")

    paths = re.findall(r"PYTHONPATH=(\S+)", body)

    assert paths, "render_hostcreds_shell_block no longer sets PYTHONPATH"
    for path in paths:
        assert "DEVCONTAINER_SCRIPTS_DIR" in path
        assert "GD_KIT_SRC_DIR" in path


# ---------------------------------------------------------------------------
# examples and every other caller
# ---------------------------------------------------------------------------


def test_nothing_tells_a_reader_to_run_devcontainer_config_without_the_kit() -> None:
    """A copied example that names the scripts directory alone fails with
    ModuleNotFoundError."""
    offenders: list[str] = []
    for relative in _tracked_text_files_outside_tests():
        text = (_root() / relative).read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), start=1):
            for value in re.findall(r"PYTHONPATH=(\S+)", line):
                names_scripts = (
                    "devcontainer/scripts" in value or "SCRIPTS_DIR" in value
                )
                names_kit = "gd-kit/src" in value or "GD_KIT_SRC_DIR" in value
                if names_scripts and not names_kit:
                    offenders.append(f"{relative}:{number}: PYTHONPATH={value}")

    assert not offenders, "\n".join(offenders)


# What a sentence says when it names the scripts directory, or the package in it, as the
# thing `PYTHONPATH` must hold. Any of these on a line that also says `PYTHONPATH` is a
# statement about the path, and it must name the kit tree beside it.
_NAMES_THE_SCRIPTS = re.compile(
    r"scripts directory|devcontainer/scripts|devcontainer_config|SCRIPTS_DIR"
)
_NAMES_THE_KIT = re.compile(r"gd-kit|gd_kit|GD_KIT|PYTHON_SRC_PATH|RD_PYTHONPATH")


def _sentences(text: str, *, wrapped: bool) -> list[str]:
    """Every sentence of `text`; for wrapped prose, the lines of a sentence joined.

    A Markdown document wraps at 80 columns, so a sentence that names the path variable
    on one line and the kit tree on the next is still one sentence, and is read whole. A
    sentence ends at a full stop, a question mark or an exclamation mark followed by a
    space and the start of the next one. Any other file (a script, a workflow) is read
    line by line, as it never wraps prose.
    """
    if not wrapped:
        return text.splitlines()
    return [
        sentence
        for block in blocks(text)
        for sentence in re.split(r"(?<=[.!?]) (?=[A-Z`(])", block)
    ]


def _prose_offenders(text: str, *, wrapped: bool = True) -> list[str]:
    """Sentences that put `PYTHONPATH` and the scripts directory together without the
    kit."""
    return [
        sentence
        for sentence in _sentences(text, wrapped=wrapped)
        if re.search(r"\bPYTHONPATH\b", sentence)
        and _NAMES_THE_SCRIPTS.search(sentence)
        and not _NAMES_THE_KIT.search(sentence)
    ]


@pytest.mark.parametrize(
    "sentence",
    [
        pytest.param(
            "(`python3 -m devcontainer_config.cli`, PYTHONPATH set to the plugin "
            "scripts directory)",
            id="skill-table-cell",
        ),
        pytest.param(
            "| a block | `python3` + `devcontainer_config` on `PYTHONPATH`, required |",
            id="doc-table-cell",
        ),
        pytest.param(
            "Set PYTHONPATH to the scripts directory first.", id="instruction"
        ),
    ],
)
def test_the_prose_check_catches_a_sentence_that_leaves_the_kit_out(
    sentence: str,
) -> None:
    assert _prose_offenders(sentence) != []


@pytest.mark.parametrize(
    "sentence",
    [
        "(`python3 -m devcontainer_config.cli`, PYTHONPATH set to the plugin scripts "
        "directory and `packages/gd-kit/src`)",
        "| a block | `python3` with `PYTHONPATH` holding the scripts directory and "
        "gd-kit/src |",
        "PYTHONPATH=$(PYTHON_SRC_PATH) python3 -m devcontainer_config.cli",
        "a sentence about the scripts directory that never says the path variable",
    ],
)
def test_the_prose_check_accepts_a_sentence_that_names_both_trees(
    sentence: str,
) -> None:
    assert _prose_offenders(sentence) == []


def test_no_prose_names_the_python_path_and_the_scripts_directory_without_the_kit() -> (
    None
):
    """A reader who follows the sentence gets `ModuleNotFoundError: gd_kit` as well."""
    offenders = [
        f"{relative}: {sentence[:120]}"
        for relative in _tracked_text_files_outside_tests()
        for sentence in _prose_offenders(
            (_root() / relative).read_text(encoding="utf-8"),
            wrapped=relative.suffix == ".md",
        )
    ]

    assert not offenders, "\n".join(offenders)
