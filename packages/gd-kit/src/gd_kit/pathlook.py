"""Look a path up with `stat`, so the only quiet answer is "nothing is there".

`Path.is_file`, `Path.is_dir` and `Path.exists` do not answer a refusal the same way on
every Python. Before 3.14 they raise the `OSError` of a path the disk refuses to look up
(a permission error, a name that is too long) and answer "no" only for a few errors that
mean nothing is there; from 3.14 they answer "no" for any `OSError`. Code that wraps one
of them in `except OSError` to report a refusal reaches the handler on one version and
reads the refusal as an absent path on the other, so the same input gives a named error
on one and a silent wrong answer on the other. A folder with no search permission holds
a file that cannot be looked up, which is not the same as a file that is not there.

The look-ups here call `Path.stat` and so behave alike on every version. Nothing is
there when the name is not (`FileNotFoundError`) or a part of the path that should be a
folder is not one (`NotADirectoryError`). Every other `OSError` is raised as it is,
since it says nothing of whether the path exists: a permission error, a name that is too
long, a loop of links. A caller that reports a refusal uses these, and it words the
refusal itself, with the path and the reason (`OSError.strerror`) in the words of its
own error type. What mends the refusal depends on the reason, so `remedy_for` gives the
first step for it.

A caller that treats "cannot tell" as "not there" by design, a probe for an optional
file, keeps `Path.is_file` and says so where it calls it. `os.path.isfile`,
`os.path.isdir` and `os.path.exists` answer "no" for any `OSError` on every version, so
they are not what this module replaces.
"""

from __future__ import annotations

import errno
import stat
from pathlib import Path


def mode_of(path: Path) -> int | None:
    """The mode the disk reports for `path`, or None when nothing is there.

    A link is followed, so a link to nothing is nothing.

    Raises:
        OSError: the disk refuses to look `path` up (a permission error, a loop of
            links, a name that is too long), so whether anything is there is not
            known.
    """
    try:
        return path.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None


def is_file(path: Path) -> bool:
    """Whether `path` is a regular file: no when nothing is there.

    Raises:
        OSError: the disk refuses to look `path` up, so whether it is a file is not
            known (see the module docstring).
    """
    mode = mode_of(path)
    return mode is not None and stat.S_ISREG(mode)


def is_dir(path: Path) -> bool:
    """Whether `path` is a directory: no when nothing is there.

    Raises:
        OSError: the disk refuses to look `path` up, so whether it is a directory is not
            known (see the module docstring).
    """
    mode = mode_of(path)
    return mode is not None and stat.S_ISDIR(mode)


def exists(path: Path) -> bool:
    """Whether anything is at `path`, of any kind: no when nothing is there.

    Raises:
        OSError: the disk refuses to look `path` up, so whether anything is there is not
            known (see the module docstring).
    """
    return mode_of(path) is not None


def remedy_for(error: OSError, folder: Path) -> str:
    """The first step that mends the refusal `error`, a clause with no full stop for a
    caller to follow with its own ", then retry".

    A folder that cannot be searched is mended by its mode, and a name that is too long
    or a loop of links is not, so a person is not asked to change a mode for those.
    `folder` is the folder the refused path is in, which a permission refusal names.
    """
    if error.errno in (errno.EACCES, errno.EPERM):
        return f"Make {folder} searchable by this user"
    if error.errno == errno.ENAMETOOLONG:
        return "Shorten the names in the path"
    if error.errno == errno.ELOOP:
        return "Break the loop of links in the path"
    return "Fix what the OS reported"
