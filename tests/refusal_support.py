"""Paths the disk really refuses, for the tests of the code that has to report them.

`Path.is_file`, `Path.is_dir` and `Path.exists` raise the `OSError` of a refused path
before Python 3.14 and answer "no" for it from 3.14 (see `gd_kit.pathlook`), so a test
of a site that reports a refusal needs a refusal the disk gives on every version.

Three kinds are made here, all by the operating system and with nothing replaced:

- a name one byte longer than the folder's `NAME_MAX`, which `stat` refuses with
  `ENAMETOOLONG` for every user including root, so a test that uses it needs no skip;
- a symbolic link to such a name, which the folder holding it can still be read to
  find, so a refusal is the link's own and no read of the folder reports it first;
  it needs no skip either;
- a folder whose mode takes away the permission to list or search it, which a process
  that can read every folder (root) is never refused, so a test that uses it carries
  `NEEDS_A_PERMISSION_REFUSAL`, the one skip these tests use, and only where the test
  is about the permission itself.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar

import pytest

_Error = TypeVar("_Error", bound=Exception)

NEEDS_A_PERMISSION_REFUSAL = pytest.mark.skipif(
    os.geteuid() == 0,
    reason="root reads every folder, so no mode makes a path unreadable to it",
)

# No permission at all, and read and write without search: the folder can be listed and
# nothing in it can be looked up. Search without read is the other way round: what is in
# the folder can be looked up by name and the folder cannot be listed.
NO_ACCESS = 0
NO_SEARCH = stat.S_IRUSR | stat.S_IWUSR
NO_LIST = stat.S_IXUSR

# The two modes that keep a path below a folder out of reach, one case for each.
NO_SEARCH_MODES = [
    pytest.param(NO_ACCESS, id="mode-000"),
    pytest.param(NO_SEARCH, id="mode-600"),
]


def name_too_long(folder: Path) -> str:
    """A file name one byte longer than the file system of `folder` allows."""
    return "a" * (os.pathconf(folder, "PC_NAME_MAX") + 1)


def refused_link(link: Path) -> Path:
    """Make `link` a symbolic link the disk refuses to follow, and return it.

    The target is a name one byte over `NAME_MAX`, so a look-up of `link` itself is
    refused with `ENAMETOOLONG` while the folder it is in stays readable: the shape
    of a refusal that no read of the folder reports first. Like `name_too_long` it
    needs no skip, since root is refused too.
    """
    link.symlink_to(name_too_long(link.parent))
    return link


def raised_error(call: Callable[[], object], expected: type[_Error]) -> _Error:
    """The `expected` error that `call` raises.

    A call that returns, or that raises another error, fails the test on an assertion
    that says which, so a site that still reads a refusal as an absent path fails by
    what it did and not by an exception the test did not expect.
    """
    try:
        call()
    except Exception as error:
        assert isinstance(error, expected), (
            f"expected {expected.__name__}, got {type(error).__name__}: {error}"
        )
        return error
    raise AssertionError(f"expected {expected.__name__}, but nothing was raised")


@contextmanager
def refused(folder: Path, mode: int = NO_ACCESS) -> Iterator[None]:
    """`folder` with the permissions `mode` gives its owner, restored when the block
    ends so the temporary folder can be removed."""
    original = stat.S_IMODE(folder.stat().st_mode)
    folder.chmod(mode)
    try:
        yield
    finally:
        folder.chmod(original)
