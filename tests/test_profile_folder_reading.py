"""What the `profiles` folder holds, read from a disk that can refuse or that folds case.

A selection lists the `profiles` folder to say which profiles exist, and a folder that the disk
refuses to list is a named failure with the variable to fix and not a traceback. A name a person
gives resolves only to the folder of exactly that name: a disk that folds case would answer
`PROFILE=mixed` with the folder `Mixed`, a name the grammar forbids, and the same checkout would
refuse it on a disk that does not.

The cases run `profile-resolve` and `profile-list` in a child process, which is the contract, and
`known_profiles` and `resolve` in this process, where the failure a disk gives is made by a
patched `Path`.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import pytest
from profile_select_support import (
    PROFILE,
    PROFILES_VARIABLE,
    FakeGit,
    profiles_repo,
    pushed,
    resolve,
    run_module,
    select_module,
    valid_documents,
)

_FOLDER = "profiles"
_NO_ACCESS = 0
# Read and write but no search: the folder can be listed, and nothing in it can be reached.
_NO_SEARCH = stat.S_IRUSR | stat.S_IWUSR
_UNREADABLE_NEEDLE = "cannot read"

_Iterdir = Callable[[Path], Iterator[Path]]
_Stat = Callable[..., os.stat_result]


@contextmanager
def _with_mode(folder: Path, mode: int) -> Iterator[None]:
    """`folder` with the permissions `mode` gives its owner, restored when the block ends."""
    if os.geteuid() == 0:
        pytest.skip("root reads every folder, so no folder is unreadable to it")
    original = stat.S_IMODE(folder.stat().st_mode)
    folder.chmod(mode)
    try:
        yield
    finally:
        folder.chmod(original)


def _unreadable(folder: Path) -> AbstractContextManager[None]:
    """`folder` with no permission for anyone, restored when the block ends."""
    return _with_mode(folder, _NO_ACCESS)


def _names_the_variable_and_the_folder(stderr: str, folder: Path) -> None:
    assert "Traceback" not in stderr, stderr
    assert PROFILES_VARIABLE in stderr
    assert str(folder) in stderr
    assert _UNREADABLE_NEEDLE in stderr


# ---------------------------------------------------------------------------
# a folder the disk refuses to list
# ---------------------------------------------------------------------------


def test_profile_resolve_names_the_variable_when_the_profiles_folder_cannot_be_listed(
    tmp_path: Path,
) -> None:
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    folder = root / _FOLDER

    with _unreadable(folder):
        done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert done.returncode == 1
    assert done.stdout == ""
    _names_the_variable_and_the_folder(done.stderr, folder)


def test_profile_list_names_the_variable_when_the_profiles_folder_cannot_be_listed(
    tmp_path: Path,
) -> None:
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    folder = root / _FOLDER

    with _unreadable(folder):
        done = run_module(
            ["profile-list", "--local-context", "unused"], {PROFILES_VARIABLE: str(root)}
        )

    assert done.returncode == 1
    assert done.stdout == ""
    _names_the_variable_and_the_folder(done.stderr, folder)


def test_a_missing_profile_in_a_folder_that_cannot_be_listed_is_not_a_traceback(
    tmp_path: Path,
) -> None:
    """The failure that says which profiles exist lists the folder, and so fails the same way."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    folder = root / _FOLDER

    with _unreadable(folder):
        done = resolve(GD_PROFILES_DIR=str(root), PROFILE="gamma", FORCE="1")

    assert done.returncode == 1
    _names_the_variable_and_the_folder(done.stderr, folder)


def _refusing(real: _Iterdir, refused: Path) -> _Iterdir:
    """A `Path.iterdir` that fails for `refused` as a disk that refuses does, and lists the rest."""

    def iterdir(self: Path) -> Iterator[Path]:
        if self == refused:
            raise PermissionError(13, "Permission denied", str(refused))
        return real(self)

    return iterdir


def test_known_profiles_names_the_variable_and_the_folder_when_the_disk_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    folder = root / _FOLDER
    monkeypatch.setattr(Path, "iterdir", _refusing(Path.iterdir, folder))

    try:
        select_module().known_profiles(str(root))
    except PermissionError as error:
        pytest.fail(f"the disk's refusal escaped as {error!r}")
    except select_module().ProfileSelectError as error:
        message = str(error)
    else:
        pytest.fail("a folder the disk refuses to list was listed")

    assert PROFILES_VARIABLE in message
    assert str(folder) in message
    assert "Permission denied" in message


def test_resolve_names_the_variable_and_the_folder_when_the_disk_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    folder = root / _FOLDER
    monkeypatch.setattr(Path, "iterdir", _refusing(Path.iterdir, folder))

    try:
        select_module().resolve(
            profiles_dir=str(root), profile="gamma", engine=None, force=True, runner=FakeGit()
        )
    except PermissionError as error:
        pytest.fail(f"the disk's refusal escaped as {error!r}")
    except select_module().ProfileSelectError as error:
        message = str(error)
    else:
        pytest.fail("a profile that is not there was resolved")

    assert PROFILES_VARIABLE in message
    assert str(folder) in message


# ---------------------------------------------------------------------------
# a root that the disk lets be listed but not searched
# ---------------------------------------------------------------------------

_NO_SEARCH_MODES = [
    pytest.param(_NO_ACCESS, id="mode-000"),
    pytest.param(_NO_SEARCH, id="mode-600"),
]


@pytest.mark.parametrize("mode", _NO_SEARCH_MODES)
def test_profile_list_names_the_folder_when_the_root_cannot_be_searched(
    tmp_path: Path, mode: int
) -> None:
    """With no search permission on the root, `<root>/profiles` cannot be looked up, which is a
    permission error of `stat` and not an absent folder."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))

    with _with_mode(root, mode):
        done = run_module(
            ["profile-list", "--local-context", "unused"], {PROFILES_VARIABLE: str(root)}
        )

    assert done.returncode == 1
    assert done.stdout == ""
    _names_the_variable_and_the_folder(done.stderr, root / _FOLDER)
    assert "Permission denied" in done.stderr


@pytest.mark.parametrize("mode", _NO_SEARCH_MODES)
def test_profile_resolve_without_a_profile_names_the_folder_when_the_root_cannot_be_searched(
    tmp_path: Path, mode: int
) -> None:
    """The failure for a missing `PROFILE` lists the profiles the root holds, and so looks."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))

    with _with_mode(root, mode):
        done = resolve(GD_PROFILES_DIR=str(root))

    assert done.returncode == 1
    assert done.stdout == ""
    _names_the_variable_and_the_folder(done.stderr, root / _FOLDER)


def test_profile_list_names_the_root_when_a_folder_above_it_cannot_be_searched(
    tmp_path: Path,
) -> None:
    outer = tmp_path / "outer"
    outer.mkdir()
    root = pushed(profiles_repo(outer, valid_documents(PROFILE)))

    with _unreadable(outer):
        done = run_module(
            ["profile-list", "--local-context", "unused"], {PROFILES_VARIABLE: str(root)}
        )

    assert done.returncode == 1
    assert done.stdout == ""
    _names_the_variable_and_the_folder(done.stderr, root)


def _refusing_stat(real: _Stat, refused: Path) -> _Stat:
    """A `Path.stat` that fails for `refused` as a disk that refuses to look it up does."""

    def stat_of(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if self == refused:
            raise PermissionError(13, "Permission denied", str(refused))
        return real(self, follow_symlinks=follow_symlinks)

    return stat_of


def test_resolve_names_the_variable_and_the_folder_when_the_disk_refuses_to_look_it_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    folder = root / _FOLDER
    monkeypatch.setattr(Path, "stat", _refusing_stat(Path.stat, folder))

    try:
        select_module().resolve(
            profiles_dir=str(root), profile=PROFILE, engine=None, force=True, runner=FakeGit()
        )
    except PermissionError as error:
        pytest.fail(f"the disk's refusal escaped as {error!r}")
    except select_module().ProfileSelectError as error:
        message = str(error)
    else:
        pytest.fail("a profile in a folder the disk refuses to look up was resolved")

    assert PROFILES_VARIABLE in message
    assert str(folder) in message
    assert _UNREADABLE_NEEDLE in message
    assert "Permission denied" in message


# ---------------------------------------------------------------------------
# a folder whose name differs from the profile's only by case
# ---------------------------------------------------------------------------


def test_a_folder_named_with_a_capital_does_not_answer_to_the_lower_case_name(
    tmp_path: Path,
) -> None:
    """On a disk that folds case, `profiles/mixed/profile.json` is found in `profiles/Mixed`, a
    folder the name grammar forbids and `profile-list` never lists. On a disk that keeps case the
    folder is not found, so this case passes with or without the fix there, and fails without it
    on a disk that folds case, the default of macOS and Windows."""
    root = profiles_repo(tmp_path, valid_documents("Mixed"))

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE="mixed", FORCE="1")

    assert done.returncode == 1, f"PROFILE=mixed resolved: {done.stdout}"
    assert done.stdout == ""
    assert "no profile named 'mixed'" in done.stderr


def test_profile_init_does_not_copy_from_a_folder_whose_name_differs_by_case(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents("Mixed"))

    done = run_module(
        ["profile-init"], {PROFILES_VARIABLE: str(root), "PROFILE": "copy", "FROM": "mixed"}
    )

    assert done.returncode == 1, done.stdout
    assert done.stdout == ""
    assert "no profile named 'mixed'" in done.stderr
    assert not (root / _FOLDER / "copy").exists()
