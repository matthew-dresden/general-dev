"""The helper of `tests/executable_support.py` that ends a child a test started.

Every start test of the launcher and of the modules that start a process through it
holds its child in `ended_at_exit`, so that a case that fails on an assertion or a
timeout leaves nothing running and nothing open. These cases are what keep the helper
doing that, since a child that ends by itself in milliseconds never shows that it
would have been killed.
"""

from __future__ import annotations

import signal
import uuid
from pathlib import Path

import pytest
from command_wait_support import stand_in_lifetime_seconds
from executable_support import ended_at_exit, never_answering_tool, only_on_path
from gd_kit.launch import PIPE, Popen, launch_background


def _running_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Popen[bytes]:
    """A child with both of its outputs piped that goes on running for the stand-in
    lifetime unless something ends it."""
    name = f"never-answers-{uuid.uuid4().hex}"
    only_on_path(
        monkeypatch, never_answering_tool(tmp_path, name, stand_in_lifetime_seconds())
    )
    return launch_background([name], stdout=PIPE, stderr=PIPE)


def test_a_child_still_running_when_the_block_fails_is_killed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = _running_child(tmp_path, monkeypatch)

    with pytest.raises(AssertionError, match="the case failed"), ended_at_exit(process):
        assert process.poll() is None, "the child is running when the block starts"
        raise AssertionError("the case failed")

    assert process.returncode == -signal.SIGKILL


def test_the_pipes_the_case_did_not_read_are_closed_when_the_block_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = _running_child(tmp_path, monkeypatch)

    with ended_at_exit(process):
        pass

    assert process.stdout is not None and process.stdout.closed
    assert process.stderr is not None and process.stderr.closed
