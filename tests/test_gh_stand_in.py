"""The `gh` stand-in answers the reads it was given and refuses everything else.

`tests/gh_stand_in.py` stands in for `gh` in the cases that run `make github-apply` for
real. A stand-in that answered every call would let such a case pass while a write was
sent, so these cases hold it to what it says: a listed read is answered with its text, a
read it has no answer for and any write are refused with a status and a message, and
every call, answered or not, is recorded in order.
"""

from __future__ import annotations

import subprocess
import uuid
from pathlib import Path

from gh_stand_in import StandInGh, call_timeout_seconds
from gitfixtures import generated_root


def _run(stand_in: StandInGh, *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(stand_in.directory / "gh"), *argv],
        capture_output=True,
        text=True,
        check=False,
        timeout=call_timeout_seconds(),
    )


def test_a_read_in_the_table_is_answered_with_its_text(tmp_path: Path) -> None:
    text = f'{{"answer": "{uuid.uuid4().hex}"}}'
    stand_in = StandInGh(generated_root(tmp_path), {"repos/a/b": text})

    done = _run(stand_in, "api", "repos/a/b")

    assert done.returncode == 0, done.stderr
    assert done.stdout == text


def test_a_read_that_is_not_in_the_table_is_refused_and_named(tmp_path: Path) -> None:
    stand_in = StandInGh(generated_root(tmp_path), {"repos/a/b": "{}"})

    done = _run(stand_in, "api", "repos/other")

    assert done.returncode != 0
    assert done.stdout == ""
    assert "nothing answers api repos/other" in done.stderr


def test_a_write_is_refused_even_when_its_path_is_in_the_table(tmp_path: Path) -> None:
    stand_in = StandInGh(generated_root(tmp_path), {"repos/a/b": "{}"})

    done = _run(stand_in, "api", "--method", "PATCH", "repos/a/b", "--input", "-")

    assert done.returncode != 0
    assert done.stdout == ""
    assert "nothing answers" in done.stderr


def test_every_call_is_recorded_in_order_answered_or_not(tmp_path: Path) -> None:
    stand_in = StandInGh(generated_root(tmp_path), {"repos/a/b": "{}"})
    assert stand_in.calls() == []

    _run(stand_in, "api", "repos/a/b")
    _run(stand_in, "api", "--method", "PUT", "repos/a/b", "--input", "-")
    _run(stand_in, "api", "repos/other")

    assert stand_in.calls() == [
        ["api", "repos/a/b"],
        ["api", "--method", "PUT", "repos/a/b", "--input", "-"],
        ["api", "repos/other"],
    ]
