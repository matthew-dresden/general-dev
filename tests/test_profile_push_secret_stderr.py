"""A step of the push that carries a secret never has its stderr quoted, whichever
secret it is.

A tool that fails may echo what it was given, and nothing in the push can tell whether
this one did, so a step that carries a value reports its item and its exit status and no
message at all. The push has four sources of a value: a keychain fragment, an exported
AWS session fragment, the git credentials file and the `gh` sign-in. Each is pinned here
the same way: the container fails that step with its own stdin as the message, which is
the worst a tool can do, and the `PushError` must hold none of the values the Mac
answered with and none of the message.

A step that carries no secret keeps quoting the first line of stderr, which is what
makes the message useful. The last case holds that, and shows the double echoes the
stdin as it is meant to.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from profile_push_support import (
    PROJECT,
    FakeContainer,
    a_container,
    a_mac,
    module,
    profile_of,
)
from profile_support import TEMPLATES

FAILED_EXIT = 7
ECHO = "echoed-from-stdin:"

Chosen = Callable[[tuple[str, ...]], bool]


class _EchoingOnFailure:
    """A container whose chosen step fails and says, on stderr, the stdin it was
    given."""

    def __init__(self, inner: FakeContainer, chosen: Chosen) -> None:
        self.inner = inner
        self.chosen = chosen

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        command = tuple(argv)
        if self.chosen(command):
            return subprocess.CompletedProcess(
                list(command), FAILED_EXIT, "", f"{ECHO} {stdin or ''}\n"
            )
        return self.inner(argv, stdin, root=root)


def _write_of(path: str) -> Chosen:
    """The step that writes `path`, which is relative to the home folder or absolute."""
    return lambda argv: argv[3:5] == ("write", path)


def _sign_in(argv: tuple[str, ...]) -> bool:
    return argv[:3] == ("gh", "auth", "login")


# What each source of a value is: the step that carries it, and the item the push names
# it by.
SOURCES = [
    pytest.param(
        _write_of(".hostcreds/EXAMPLE_API_TOKEN.env"),
        "secret EXAMPLE_API_TOKEN",
        id="keychain",
    ),
    pytest.param(
        _write_of(".hostcreds/aws-export-example-dev.env"),
        "aws export example-dev",
        id="aws-session",
    ),
    pytest.param(
        _write_of(".git-credentials"), "git credentials file", id="git-credentials"
    ),
    pytest.param(_sign_in, "gh sign-in", id="gh-sign-in"),
]


def _failed_push(tmp_path: Path, chosen: Chosen) -> tuple[str, dict[str, str]]:
    """The message of a push whose chosen step fails, and every value the Mac answered
    with."""
    push = module("profile_push")
    mac, values = a_mac()
    container = _EchoingOnFailure(a_container(tmp_path, values), chosen)

    with pytest.raises(push.PushError) as raised:
        push.push(
            profile_of(),
            templates_dir=TEMPLATES,
            keychain_project=PROJECT,
            container=container,
            mac=mac,
        )

    return str(raised.value), dict(values)


@pytest.mark.parametrize(("chosen", "item"), SOURCES)
def test_a_failed_step_that_carries_a_value_quotes_nothing(
    tmp_path: Path, chosen: Chosen, item: str
) -> None:
    message, values = _failed_push(tmp_path, chosen)

    assert item in message and f"failed (exit {FAILED_EXIT})" in message
    assert ECHO not in message, (
        "the step carries a value, so its stderr is not quoted at all"
    )
    assert not [name for name, value in values.items() if value in message]


def test_a_failed_step_that_carries_no_value_still_quotes_its_stderr(
    tmp_path: Path,
) -> None:
    message, values = _failed_push(tmp_path, _write_of(".config/git/config"))

    assert "git credential config" in message and ECHO in message
    assert not [name for name, value in values.items() if value in message]
