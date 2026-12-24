"""The two bounds a case puts on a command that never answers.

`hostcreds.subprocess_runner` gives every command a deadline, read from
`HOSTCREDS_COMMAND_TIMEOUT_SECONDS`, and a case about it runs a stand-in that never
answers: a keychain whose access prompt nobody answers. Two bounds, each read through
`hostprobe.read_positive_seconds` as every suite reads its own, keep a regression from
hanging the suite:

- the deadline a case gives the runner, which is short, since the case expects it to
  pass;
- the lifetime of the stand-in, which is longer, so a runner that has no deadline gets
  an answer when the stand-in ends itself, and the case fails on its assertion in
  place of never ending.
"""

from __future__ import annotations

from devcontainer_config.hostprobe import read_positive_seconds

# The variable the runner reads its deadline from, as `docs/profiles.md` names it.
COMMAND_TIMEOUT_VARIABLE = "HOSTCREDS_COMMAND_TIMEOUT_SECONDS"

_DEADLINE_ENV_VAR = "COMMAND_WAIT_TEST_DEADLINE_SECONDS"
_DEADLINE_DEFAULT_SECONDS = 2.0
_LIFETIME_ENV_VAR = "COMMAND_WAIT_TEST_STAND_IN_LIFETIME_SECONDS"
_LIFETIME_DEFAULT_SECONDS = 10.0


def deadline_seconds() -> float:
    """The deadline a case gives the runner, which a stand-in that never answers
    exceeds."""
    return read_positive_seconds(_DEADLINE_ENV_VAR, _DEADLINE_DEFAULT_SECONDS)


def stand_in_lifetime_seconds() -> float:
    """How long a stand-in that never answers waits before it ends itself.

    Longer than the deadline, since a case that set both the other way round would
    never see the deadline.
    """
    lifetime = read_positive_seconds(_LIFETIME_ENV_VAR, _LIFETIME_DEFAULT_SECONDS)
    deadline = deadline_seconds()
    assert lifetime > deadline, (
        f"{_LIFETIME_ENV_VAR} ({lifetime:g}) must exceed {_DEADLINE_ENV_VAR} "
        f"({deadline:g}), or no case would see the deadline"
    )
    return lifetime
