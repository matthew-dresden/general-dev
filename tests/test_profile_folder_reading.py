"""What the `profiles` folder holds, read from a disk that can refuse or that folds
case.

A selection lists the `profiles` folder to say which profiles exist, and a folder that
the disk refuses to list is a named failure with the variable to fix and not a
traceback. A name a person gives resolves only to the folder of exactly that name: a
disk that folds case would answer `PROFILE=mixed` with the folder `Mixed`, a name the
grammar forbids, and the same checkout would refuse it on a disk that does not.

The cases run `profile-resolve` and `profile-list` in a child process, which is the
contract, and `known_profiles` and `resolve` in this process, where the failure a disk
gives is made by a patched `Path`.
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
# Read and write but no search: the folder can be listed, and nothing in it can be
# reached.
_NO_SEARCH = stat.S_IRUSR | stat.S_IWUSR
_UNREADABLE_NEEDLE = "cannot read"
_REMEDY = "Make the folder readable and the folders above it searchable"

_Iterdir = Callable[[Path], Iterator[Path]]
_Stat = Callable[..., os.stat_result]


@contextmanager
def _with_mode(folder: Path, mode: int) -> Iterator[None]:
    """`folder` with the permissions `mode` gives its owner, restored when the block
    ends."""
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
    # What to do about it. A folder that can be listed and not searched needs the
    # folders above it searchable too, and the sentence that says so is the only place a
    # person learns it.
    assert _REMEDY in stderr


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
            ["profile-list", "--local-context", "unused"],
            {PROFILES_VARIABLE: str(root)},
        )

    assert done.returncode == 1
    assert done.stdout == ""
    _names_the_variable_and_the_folder(done.stderr, folder)


def test_a_missing_profile_in_a_folder_that_cannot_be_listed_is_not_a_traceback(
    tmp_path: Path,
) -> None:
    """The failure that says which profiles exist lists the folder, and so fails the
    same way."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    folder = root / _FOLDER

    with _unreadable(folder):
        done = resolve(GD_PROFILES_DIR=str(root), PROFILE="gamma", FORCE="1")

    assert done.returncode == 1
    _names_the_variable_and_the_folder(done.stderr, folder)


def _refusing(real: _Iterdir, refused: Path) -> _Iterdir:
    """A `Path.iterdir` that fails for `refused` as a disk that refuses does, and lists
    the rest."""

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
            profiles_dir=str(root),
            profile="gamma",
            engine=None,
            force=True,
            runner=FakeGit(),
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
    """With no search permission on the root, `<root>/profiles` cannot be looked up,
    which is a permission error of `stat` and not an absent folder."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))

    with _with_mode(root, mode):
        done = run_module(
            ["profile-list", "--local-context", "unused"],
            {PROFILES_VARIABLE: str(root)},
        )

    assert done.returncode == 1
    assert done.stdout == ""
    _names_the_variable_and_the_folder(done.stderr, root / _FOLDER)
    assert "Permission denied" in done.stderr


@pytest.mark.parametrize("mode", _NO_SEARCH_MODES)
def test_profile_resolve_with_no_profile_names_the_folder_when_the_root_is_unsearchable(
    tmp_path: Path, mode: int
) -> None:
    """The failure for a missing `PROFILE` lists the profiles the root holds, and so
    looks."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))

    with _with_mode(root, mode):
        done = resolve(GD_PROFILES_DIR=str(root))

    assert done.returncode == 1
    assert done.stdout == ""
    _names_the_variable_and_the_folder(done.stderr, root / _FOLDER)


@pytest.mark.parametrize("mode", _NO_SEARCH_MODES)
def test_profile_resolve_with_a_profile_names_the_folder_when_the_root_is_unsearchable(
    tmp_path: Path, mode: int
) -> None:
    """The profile is looked for after git is asked whether the root is a repository,
    and git cannot work in a folder the disk will not search. Blaming git for that sends
    a person to point the variable at a clone that is the clone they have, so the
    refusal of the disk is named."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))

    with _with_mode(root, mode):
        done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert done.returncode == 1
    assert done.stdout == ""
    _names_the_variable_and_the_folder(done.stderr, root / _FOLDER)
    assert "Permission denied" in done.stderr
    assert "not inside a git repository" not in done.stderr


def test_a_directory_that_is_not_a_clone_is_still_refused_as_not_a_repository(
    tmp_path: Path,
) -> None:
    """A root the disk lets be searched that is not a repository is git's to refuse, as
    before."""
    root = tmp_path / "plain"
    (root / _FOLDER / PROFILE).mkdir(parents=True)

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert done.returncode == 1
    assert "is not inside a git repository" in done.stderr


def test_profile_list_names_the_root_when_a_folder_above_it_cannot_be_searched(
    tmp_path: Path,
) -> None:
    outer = tmp_path / "outer"
    outer.mkdir()
    root = pushed(profiles_repo(outer, valid_documents(PROFILE)))

    with _unreadable(outer):
        done = run_module(
            ["profile-list", "--local-context", "unused"],
            {PROFILES_VARIABLE: str(root)},
        )

    assert done.returncode == 1
    assert done.stdout == ""
    _names_the_variable_and_the_folder(done.stderr, root)


# ---------------------------------------------------------------------------
# a profile folder that the disk lets be listed but not looked into
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", _NO_SEARCH_MODES)
def test_profile_resolve_names_the_profile_folder_when_it_cannot_be_looked_into(
    tmp_path: Path, mode: int
) -> None:
    """Whether `profiles/demo/profile.json` is there cannot be told when `profiles/demo`
    cannot be searched. That is the disk's refusal and not "no such profile", which is
    what Python 3.14 and later said when `Path.is_file` read the refusal as "not a
    file"."""
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE, "gamma")))
    entry = root / _FOLDER / PROFILE

    with _with_mode(entry, mode):
        done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE)

    assert done.returncode == 1
    assert done.stdout == ""
    _names_the_variable_and_the_folder(done.stderr, entry)
    assert "Permission denied" in done.stderr
    assert "no profile named" not in done.stderr


@pytest.mark.parametrize("mode", _NO_SEARCH_MODES)
def test_profile_list_names_the_profile_folder_when_it_cannot_be_looked_into(
    tmp_path: Path, mode: int
) -> None:
    root = pushed(profiles_repo(tmp_path, valid_documents(PROFILE, "gamma")))
    entry = root / _FOLDER / "gamma"

    with _with_mode(entry, mode):
        done = run_module(
            ["profile-list", "--local-context", "unused"],
            {PROFILES_VARIABLE: str(root)},
        )

    assert done.returncode == 1
    assert done.stdout == ""
    _names_the_variable_and_the_folder(done.stderr, entry)
    assert "Permission denied" in done.stderr


# ---------------------------------------------------------------------------
# the one look-up of a file: absent is "no", a refusal is an error, on every
# Python version
# ---------------------------------------------------------------------------


def test_is_file_answers_yes_for_a_regular_file_and_no_for_a_folder(
    tmp_path: Path,
) -> None:
    file = tmp_path / "profile.json"
    file.write_text("{}\n", encoding="utf-8")

    assert select_module().is_file(file) is True
    assert select_module().is_file(tmp_path) is False


def test_is_file_answers_no_for_a_path_that_is_not_there(tmp_path: Path) -> None:
    assert select_module().is_file(tmp_path / "absent" / "profile.json") is False
    assert select_module().is_file(tmp_path / "profile.json") is False


def test_is_file_answers_no_below_a_file_and_for_a_link_to_nothing(
    tmp_path: Path,
) -> None:
    """`NotADirectoryError` (a file where a folder should be) and a link whose target is
    gone are both nothing there; neither is a refusal."""
    file = tmp_path / "plain"
    file.write_text("x\n", encoding="utf-8")
    link = tmp_path / "dangling"
    link.symlink_to(tmp_path / "nowhere")

    assert select_module().is_file(file / "profile.json") is False
    assert select_module().is_file(link) is False


@pytest.mark.parametrize("mode", _NO_SEARCH_MODES)
def test_is_file_raises_for_a_path_below_a_folder_that_cannot_be_searched(
    tmp_path: Path, mode: int
) -> None:
    """The same answer on every Python version: `Path.is_file` raises the permission
    error before 3.14 and answers no from 3.14, and the callers that report a refusal
    need it raised."""
    folder = tmp_path / "locked"
    folder.mkdir()
    (folder / "profile.json").write_text("{}\n", encoding="utf-8")

    with _with_mode(folder, mode), pytest.raises(PermissionError):
        select_module().is_file(folder / "profile.json")


def _refusing_stat(real: _Stat, refused: Path) -> _Stat:
    """A `Path.stat` that fails for `refused` as a disk that refuses to look it up
    does."""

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
            profiles_dir=str(root),
            profile=PROFILE,
            engine=None,
            force=True,
            runner=FakeGit(),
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


def _folded(base: Path, path: Path) -> Path:
    """`path` as a disk that folds case reaches it: each name below `base` is matched
    against what its folder holds, ignoring case, and an exact match wins."""
    try:
        relative = path.relative_to(base)
    except ValueError:
        return path
    found = base
    for part in relative.parts:
        try:
            names = os.listdir(found)
        except OSError:
            return path
        matches = [name for name in names if name == part] or [
            name for name in names if name.casefold() == part.casefold()
        ]
        if not matches:
            return path
        found = found / matches[0]
    return found


def _folding(real: Callable[..., object], base: Path) -> Callable[..., object]:
    def looked_up(self: Path, *args: object, **options: object) -> object:
        return real(_folded(base, self), *args, **options)

    return looked_up


def _fold_case_below(monkeypatch: pytest.MonkeyPatch, base: Path) -> None:
    """Make every look-up of a path below `base` answer as a disk that folds case does.

    macOS and Windows fold case by default and Linux does not, so a case that depends on
    the disk says something different on each. Here the names are matched against what
    the folder holds, so the case behaves the same on every disk: `profiles/mixed` is
    the folder `profiles/Mixed`.
    """
    monkeypatch.setattr(Path, "is_file", _folding(Path.is_file, base))
    monkeypatch.setattr(Path, "is_dir", _folding(Path.is_dir, base))
    monkeypatch.setattr(Path, "exists", _folding(Path.exists, base))
    monkeypatch.setattr(Path, "stat", _folding(Path.stat, base))


def test_a_folder_named_with_a_capital_does_not_answer_to_the_lower_case_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a disk that folds case, `profiles/mixed/profile.json` is found in
    `profiles/Mixed`, a folder the name grammar forbids and `profile-list` never lists.
    The disk is made to fold case here, so the case fails on every platform when the
    profile is looked up by path and not by the names the `profiles` folder holds."""
    root = profiles_repo(tmp_path, valid_documents("Mixed"))
    _fold_case_below(monkeypatch, root)
    assert (root / _FOLDER / "mixed" / "profile.json").is_file(), (
        "the disk does not fold case"
    )

    with pytest.raises(select_module().ProfileSelectError) as raised:
        select_module().locate(
            profiles_dir=str(root), profile="mixed", runner=FakeGit()
        )

    assert "no profile named 'mixed'" in str(raised.value)


def test_a_capitalized_folder_does_not_answer_to_the_lower_case_name_on_this_disk(
    tmp_path: Path,
) -> None:
    """The same case through the command, on the disk the suite runs on. A disk that
    keeps case passes it with or without the exact-name rule, so the case above is the
    one that holds there; this one shows the contract on a disk that folds it, the
    default of macOS and Windows."""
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
        ["profile-init"],
        {PROFILES_VARIABLE: str(root), "PROFILE": "copy", "FROM": "mixed"},
    )

    assert done.returncode == 1, done.stdout
    assert done.stdout == ""
    assert "no profile named 'mixed'" in done.stderr
    assert not (root / _FOLDER / "copy").exists()
