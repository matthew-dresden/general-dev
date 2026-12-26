"""A held build is let go through a pipe the case made before the build started.

A stand-in that holds `devcontainer up` until the case lets it go used to read a named
pipe, which the case opened for writing, wrote to and closed. A named pipe with no
reader and no writer keeps nothing, so a release written before the stand-in opened the
pipe was lost and the stand-in waited for ever. `tests/held_build_support.py` now gives
the stand-in an anonymous pipe that exists from the start: the case passes the read end
to the build's group, names its descriptor in an environment variable, and lets the
stand-in go by closing the write end, which it can do at any moment, since an end of
file reaches a reader that starts after it. These cases run a stand-in of their own in
a group of processes and show that.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from docker_stub import TIMEOUT_ENV_VAR
from held_build_support import (
    RELEASE_VARIABLE,
    a_release,
    ends_within_the_deadline,
    group_of_its_own,
    read_until_all,
)

WAITING = "waiting-for-the-release"
RELEASED = "released"

# A stand-in that says it waits, reads the descriptor the case named until the end of
# the file, and says it was released.
_WAITS_FOR_THE_RELEASE = f"""
import os

descriptor = int(os.environ[{RELEASE_VARIABLE!r}])
print({WAITING!r}, flush=True)
while os.read(descriptor, 4096):
    pass
print({RELEASED!r}, flush=True)
"""

# A stand-in that says which of the two ends it was given, by the descriptor numbers the
# case passes it, before it opens anything that could take a number the case's ends had.
_SAYS_WHICH_ENDS_IT_HAS = """
import os
import sys

for name, number in zip(("read", "write"), sys.argv[1:], strict=True):
    try:
        os.fstat(int(number))
    except OSError:
        print(name, "closed", flush=True)
    else:
        print(name, "open", flush=True)
"""


def _environment(release_environment: dict[str, str]) -> dict[str, str]:
    return {"PATH": os.environ["PATH"], **release_environment}


def test_a_stand_in_reads_the_release_until_the_case_ends_it(tmp_path: Path) -> None:
    with (
        a_release() as release,
        group_of_its_own(
            [sys.executable, "-c", _WAITS_FOR_THE_RELEASE],
            _environment(release.environment),
            tmp_path,
            pass_fds=release.pass_fds,
        ) as process,
    ):
        release.started()
        seen = read_until_all(process, [WAITING], "the stand-in to wait")
        assert RELEASED not in seen, "the stand-in waits for the case"

        release.release()
        rest = ends_within_the_deadline(process, "the release")

    assert process.returncode == 0
    assert RELEASED in rest.decode()


def test_a_release_made_before_the_stand_in_exists_is_not_lost(tmp_path: Path) -> None:
    """The case that a named pipe loses: the release comes first, and the stand-in
    starts afterwards. The end of file waits in the pipe for it."""
    with a_release() as release:
        release.release()
        with group_of_its_own(
            [sys.executable, "-c", _WAITS_FOR_THE_RELEASE],
            _environment(release.environment),
            tmp_path,
            pass_fds=release.pass_fds,
        ) as process:
            release.started()
            output = ends_within_the_deadline(process, "the release")

    assert process.returncode == 0
    assert RELEASED in output.decode()


def test_the_case_gives_up_its_copy_of_the_read_end_once_the_build_has_started() -> (
    None
):
    with a_release() as release:
        (read_end,) = release.pass_fds
        os.fstat(read_end)

        release.started()

        with pytest.raises(OSError):
            os.fstat(read_end)


def test_the_stand_in_is_given_the_read_end_and_not_the_write_end(
    tmp_path: Path,
) -> None:
    """A stand-in that held the write end would wait for the end of a file that it keeps
    from coming."""
    with a_release() as release:
        ends = [str(release.read_end), str(release.write_end)]
        with group_of_its_own(
            [sys.executable, "-c", _SAYS_WHICH_ENDS_IT_HAS, *ends],
            _environment(release.environment),
            tmp_path,
            pass_fds=release.pass_fds,
        ) as process:
            release.started()
            output = ends_within_the_deadline(process, "its answer")

    assert output.decode().splitlines() == ["read open", "write closed"]


def test_a_case_that_never_ends_the_release_fails_naming_the_deadline_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(TIMEOUT_ENV_VAR, "1")

    with (
        a_release() as release,
        group_of_its_own(
            [sys.executable, "-c", _WAITS_FOR_THE_RELEASE],
            _environment(release.environment),
            tmp_path,
            pass_fds=release.pass_fds,
        ) as process,
    ):
        release.started()
        read_until_all(process, [WAITING], "the stand-in to wait")

        with pytest.raises(pytest.fail.Exception) as failed:
            ends_within_the_deadline(process, "the release, which nothing gave")

    message = str(failed.value)
    assert TIMEOUT_ENV_VAR in message, "the failure names the variable that bounds it"
    assert "within 1 s" in message, "and the seconds it waited"
    assert "the release, which nothing gave" in message, "and what it waited for"
