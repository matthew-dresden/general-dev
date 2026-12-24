"""`WRITE_SCRIPT`: how the push puts one file in a container, run for real through `sh`.

The push writes every file with one script, which takes the path, the mode of the file,
the mode of its directory and an umask, and the text on stdin. What it promises is what
keeps a credential private, so each promise is pinned by running the script in a
temporary home:

- the file and its directory get the modes the push asks for, whatever umask the caller
  left behind (the zero umask of an `exec` is the case that widens a file), and a folder
  made for the file that no mode names is made under the umask of the push itself;
- a directory that was already there, and loose, is tightened on every write and not
  only when it is made;
- the temporary file the text goes to is given its mode too, so a loose one left by an
  interrupted write is not moved into place as it is;
- the text goes to a temporary file that is renamed into place, so a write that stops
  half way leaves the file that was there, whole, with its mode, and no partial one or
  temporary one.

The step is made by `WriteFile.prepare`, so its argv is the one the push runs.
"""

from __future__ import annotations

import stat
import subprocess
from pathlib import Path

import pytest
from devcontainer_config.profile_checks import (
    PRIVATE_DIRECTORY,
    PRIVATE_FILE,
    SHARED_DIRECTORY,
    SHARED_FILE,
    FileSpec,
)
from devcontainer_config.profile_push import Context, Literal, Step, WriteFile
from docker_stub import run
from profile_push_support import sentinel
from workflow_steps import write_stub

ITEM = "an item"
SYSTEM_PATH = "/usr/bin:/bin"
LOOSE_FILE = 0o666
LOOSE_DIRECTORY = 0o777
CALLER_UMASK = "0"
# How many bytes of the text a failing `cat` writes before it stops.
PARTIAL = 4


def _nobody(*arguments: object, **options: object) -> subprocess.CompletedProcess[str]:
    raise AssertionError("a write of text the plan holds asks neither machine anything")


def _step(spec: FileSpec, text: str) -> Step:
    return WriteFile(spec, Literal(text)).prepare(
        Context(mac=_nobody, container=_nobody)
    )


def _write(
    home: Path, step: Step, *, stubs: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """`step` run in `home` by a caller whose umask is zero, with `stubs` ahead of the
    tools."""
    path = SYSTEM_PATH if stubs is None else f"{stubs}:{SYSTEM_PATH}"
    return run(
        ["sh", "-c", f'umask {CALLER_UMASK}; exec "$0" "$@"', *step.argv],
        {"HOME": str(home), "PATH": path},
        cwd=home,
        stdin=step.stdin,
    )


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def test_a_private_file_and_its_directory_get_their_modes_whatever_the_umask(
    tmp_path: Path,
) -> None:
    home = _home(tmp_path)
    text = sentinel("private")
    spec = FileSpec(ITEM, ".hostcreds/EXAMPLE.env", PRIVATE_FILE, PRIVATE_DIRECTORY)

    done = _write(home, _step(spec, text))

    assert done.returncode == 0, done.stderr
    target = home / spec.path
    assert target.read_text(encoding="utf-8") == text
    assert (_mode(target), _mode(target.parent)) == (PRIVATE_FILE, PRIVATE_DIRECTORY)
    assert not (target.parent / "EXAMPLE.env.tmp").exists()


def test_a_shared_file_and_its_directory_get_the_shared_modes(tmp_path: Path) -> None:
    root = tmp_path / "etc"
    path = root / "claude-code" / "managed-settings.json"
    spec = FileSpec(ITEM, str(path), SHARED_FILE, SHARED_DIRECTORY)
    text = sentinel("shared")

    done = _write(_home(tmp_path), _step(spec, text))

    assert done.returncode == 0, done.stderr
    assert path.read_text(encoding="utf-8") == text
    assert (_mode(path), _mode(path.parent)) == (SHARED_FILE, SHARED_DIRECTORY)


def test_the_folders_made_for_a_private_file_are_private_whatever_the_callers_umask(
    tmp_path: Path,
) -> None:
    """The script sets the push's own umask, so a folder that no mode names is made
    under that."""
    home = _home(tmp_path)
    spec = FileSpec(ITEM, ".config/outer/inner/EXAMPLE.env", PRIVATE_FILE)

    done = _write(home, _step(spec, sentinel("nested")))

    assert done.returncode == 0, done.stderr
    folders = [home / ".config", home / ".config/outer", home / ".config/outer/inner"]
    assert [_mode(folder) for folder in folders] == [PRIVATE_DIRECTORY] * len(folders)


def test_a_directory_that_was_already_there_and_loose_is_tightened(
    tmp_path: Path,
) -> None:
    home = _home(tmp_path)
    folder = home / ".hostcreds"
    folder.mkdir()
    folder.chmod(LOOSE_DIRECTORY)
    spec = FileSpec(ITEM, ".hostcreds/EXAMPLE.env", PRIVATE_FILE, PRIVATE_DIRECTORY)

    done = _write(home, _step(spec, sentinel("tightened")))

    assert done.returncode == 0, done.stderr
    assert _mode(folder) == PRIVATE_DIRECTORY


def test_a_loose_temporary_file_left_behind_is_not_moved_into_place_as_it_is(
    tmp_path: Path,
) -> None:
    home = _home(tmp_path)
    folder = home / ".hostcreds"
    folder.mkdir(mode=PRIVATE_DIRECTORY)
    leftover = folder / "EXAMPLE.env.tmp"
    leftover.write_text("left by an interrupted write\n", encoding="utf-8")
    leftover.chmod(LOOSE_FILE)
    spec = FileSpec(ITEM, ".hostcreds/EXAMPLE.env", PRIVATE_FILE, PRIVATE_DIRECTORY)
    text = sentinel("replacement")

    done = _write(home, _step(spec, text))

    assert done.returncode == 0, done.stderr
    target = folder / "EXAMPLE.env"
    assert target.read_text(encoding="utf-8") == text
    assert _mode(target) == PRIVATE_FILE
    assert not leftover.exists()


def test_a_write_that_stops_half_way_leaves_the_file_that_was_there_and_no_other(
    tmp_path: Path,
) -> None:
    home = _home(tmp_path)
    folder = home / ".hostcreds"
    folder.mkdir(mode=PRIVATE_DIRECTORY)
    target = folder / "EXAMPLE.env"
    target.write_text("what was there\n", encoding="utf-8")
    target.chmod(SHARED_FILE)
    stubs = tmp_path / "stubs"
    write_stub(stubs, "cat", f"head -c {PARTIAL}\nexit 1")
    spec = FileSpec(ITEM, ".hostcreds/EXAMPLE.env", PRIVATE_FILE, PRIVATE_DIRECTORY)

    done = _write(home, _step(spec, sentinel("never-complete")), stubs=stubs)

    assert done.returncode != 0
    assert target.read_text(encoding="utf-8") == "what was there\n"
    assert _mode(target) == SHARED_FILE
    assert sorted(path.name for path in folder.iterdir()) == ["EXAMPLE.env"]


@pytest.mark.parametrize("mode", [PRIVATE_FILE, SHARED_FILE])
def test_the_step_hands_the_script_the_mode_in_octal_and_the_umask_that_keeps_it(
    mode: int,
) -> None:
    step = _step(FileSpec(ITEM, "a/b", mode, None), "text")

    assert step.argv[5:] == (f"{mode:o}", "-", "077" if mode == PRIVATE_FILE else "022")
