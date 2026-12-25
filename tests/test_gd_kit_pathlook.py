"""`gd_kit.pathlook`: the look-ups of a path that raise a refusal and answer "no" only
for a path with nothing at it, the same on every Python version.

The refusals are the disk's own (a name one byte longer than the folder allows, a folder
with its permissions taken away), so the cases hold on the Python that runs them and the
suite runs on 3.12 and on 3.14, where `Path.is_file` answers a refusal differently.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Callable
from pathlib import Path

import pytest
from gd_kit import pathlook
from refusal_support import (
    NEEDS_A_PERMISSION_REFUSAL,
    NO_SEARCH_MODES,
    name_too_long,
    refused,
    refused_link,
)

_Look = Callable[[Path], bool]

_LOOK_UPS = [
    pytest.param(pathlook.is_file, id="is_file"),
    pytest.param(pathlook.is_dir, id="is_dir"),
    pytest.param(pathlook.exists, id="exists"),
]


def _made(tmp_path: Path) -> dict[str, Path]:
    """One path of each kind a look-up can meet, all under `tmp_path`."""
    file = tmp_path / "file"
    file.write_text("x\n", encoding="utf-8")
    folder = tmp_path / "folder"
    folder.mkdir()
    link_to_nothing = tmp_path / "dangling"
    link_to_nothing.symlink_to(tmp_path / "nowhere")
    link_to_file = tmp_path / "link"
    link_to_file.symlink_to(file)
    return {
        "file": file,
        "folder": folder,
        "absent": tmp_path / "absent",
        "below a file": file / "inside",
        "link to nothing": link_to_nothing,
        "link to a file": link_to_file,
    }


# what each look-up answers, kind by kind: (is_file, is_dir, exists)
_ANSWERS = {
    "file": (True, False, True),
    "folder": (False, True, True),
    "absent": (False, False, False),
    "below a file": (False, False, False),
    "link to nothing": (False, False, False),
    "link to a file": (True, False, True),
}


@pytest.mark.parametrize("kind", list(_ANSWERS))
def test_each_look_up_answers_for_every_kind_of_path_that_can_be_looked_up(
    tmp_path: Path, kind: str
) -> None:
    path = _made(tmp_path)[kind]
    wanted = dict(zip(("is_file", "is_dir", "exists"), _ANSWERS[kind], strict=True))

    found = {
        "is_file": pathlook.is_file(path),
        "is_dir": pathlook.is_dir(path),
        "exists": pathlook.exists(path),
    }

    assert found == wanted


def test_mode_of_gives_the_mode_for_a_path_and_none_for_nothing(
    tmp_path: Path,
) -> None:
    paths = _made(tmp_path)

    assert stat.S_ISREG(pathlook.mode_of(paths["file"]) or 0)
    assert stat.S_ISDIR(pathlook.mode_of(paths["folder"]) or 0)
    assert pathlook.mode_of(paths["link to a file"]) == pathlook.mode_of(paths["file"])
    for nothing in ("absent", "below a file", "link to nothing"):
        assert pathlook.mode_of(paths[nothing]) is None, nothing


@pytest.mark.parametrize("look", _LOOK_UPS)
def test_a_name_that_is_too_long_is_a_refusal_not_an_absent_path(
    tmp_path: Path, look: _Look
) -> None:
    """`ENAMETOOLONG` is raised by `Path.is_file` before Python 3.14 and answered "no"
    from it; the look-up raises it on both."""
    path = tmp_path / name_too_long(tmp_path)

    with pytest.raises(OSError) as raised:
        look(path)

    assert raised.value.errno == errno.ENAMETOOLONG
    assert str(path) in str(raised.value)


def test_mode_of_raises_for_a_name_that_is_too_long(tmp_path: Path) -> None:
    with pytest.raises(OSError) as raised:
        pathlook.mode_of(tmp_path / name_too_long(tmp_path))

    assert raised.value.errno == errno.ENAMETOOLONG


@pytest.mark.parametrize("look", _LOOK_UPS)
def test_a_name_that_is_too_long_below_a_folder_is_refused_for_the_path_below_it(
    tmp_path: Path, look: _Look
) -> None:
    path = tmp_path / name_too_long(tmp_path) / "profile.json"

    with pytest.raises(OSError) as raised:
        look(path)

    assert raised.value.errno == errno.ENAMETOOLONG


@pytest.mark.parametrize("look", _LOOK_UPS)
def test_a_link_into_a_name_that_is_too_long_is_refused_in_a_folder_that_can_be_read(
    tmp_path: Path, look: _Look
) -> None:
    """The folder can be listed and searched, so no read of it reports the refusal: it
    is the link's own, and `Path.is_file` answers "no" for it from Python 3.14."""
    link = refused_link(tmp_path / "link")

    with pytest.raises(OSError) as raised:
        look(link)

    assert raised.value.errno == errno.ENAMETOOLONG
    assert str(link) in str(raised.value)
    assert [entry.name for entry in tmp_path.iterdir()] == ["link"]


@pytest.mark.parametrize("look", _LOOK_UPS)
def test_a_loop_of_links_is_a_refusal_not_an_absent_path(
    tmp_path: Path, look: _Look
) -> None:
    loop = tmp_path / "loop"
    loop.symlink_to(loop)

    with pytest.raises(OSError) as raised:
        look(loop)

    assert raised.value.errno == errno.ELOOP


@NEEDS_A_PERMISSION_REFUSAL
@pytest.mark.parametrize("look", _LOOK_UPS)
@pytest.mark.parametrize("mode", NO_SEARCH_MODES)
def test_a_path_below_a_folder_that_cannot_be_searched_is_a_refusal(
    tmp_path: Path, look: _Look, mode: int
) -> None:
    """A file in a folder with no search permission cannot be looked up, which is not
    a file that is not there."""
    folder = tmp_path / "locked"
    folder.mkdir()
    (folder / "profile.json").write_text("{}\n", encoding="utf-8")

    with refused(folder, mode), pytest.raises(PermissionError) as raised:
        look(folder / "profile.json")

    assert raised.value.errno == errno.EACCES
    assert str(folder / "profile.json") in str(raised.value)


@NEEDS_A_PERMISSION_REFUSAL
def test_a_path_that_is_not_there_below_a_folder_that_cannot_be_searched_is_refused(
    tmp_path: Path,
) -> None:
    """The refusal comes before the answer, so a name that is not in the folder is
    refused the same way as one that is: the disk was not allowed to look."""
    folder = tmp_path / "locked"
    folder.mkdir()

    with refused(folder), pytest.raises(PermissionError):
        pathlook.exists(folder / "never-made")


def _refusal(code: int, folder: Path) -> OSError:
    return OSError(code, os.strerror(code), str(folder / "profile.json"))


@pytest.mark.parametrize("code", [errno.EACCES, errno.EPERM])
def test_a_permission_refusal_is_mended_by_making_the_folder_searchable(
    tmp_path: Path, code: int
) -> None:
    remedy = pathlook.remedy_for(_refusal(code, tmp_path), tmp_path)

    assert remedy == f"Make {tmp_path} searchable by this user"


@pytest.mark.parametrize(
    ("code", "step"),
    [
        (errno.ENAMETOOLONG, "Shorten the names in the path"),
        (errno.ELOOP, "Break the loop of links in the path"),
        (errno.EIO, "Fix what the OS reported"),
    ],
    ids=["name-too-long", "loop-of-links", "any-other"],
)
def test_no_other_refusal_is_mended_by_a_mode(
    tmp_path: Path, code: int, step: str
) -> None:
    """Asking for a search permission when the name is too long sends a person to change
    what is not wrong."""
    remedy = pathlook.remedy_for(_refusal(code, tmp_path), tmp_path)

    assert remedy == step
    assert "searchable" not in remedy
    assert str(tmp_path) not in remedy


def test_the_remedy_a_real_refusal_gets_is_the_one_for_its_reason(
    tmp_path: Path,
) -> None:
    link = refused_link(tmp_path / "link")

    with pytest.raises(OSError) as raised:
        pathlook.exists(link)

    assert (
        pathlook.remedy_for(raised.value, tmp_path) == "Shorten the names in the path"
    )
