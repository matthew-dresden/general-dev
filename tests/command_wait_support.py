"""The bounds a case puts on a command it asks of a stand-in.

`hostcreds.subprocess_runner` gives every command a deadline, read from
`HOSTCREDS_COMMAND_TIMEOUT_SECONDS`. Three bounds, each read through
`hostprobe.read_positive_seconds` as every suite reads its own, keep a regression from
hanging the suite:

- the short deadline a case about a command that never answers gives the runner, since
  the case expects the runner to end the command;
- the deadline a case that expects an answer gives the runner, which is long, so a
  machine under load cannot make the stand-in miss it;
- the lifetime of a stand-in that never answers, which is longer than the short
  deadline, so a runner that has no deadline gets an answer when the stand-in ends
  itself, and the case fails on its assertion in place of never ending.
"""

from __future__ import annotations

from devcontainer_config.hostprobe import read_positive_seconds

# The variable the runner reads its deadline from, as `docs/profiles.md` names it.
COMMAND_TIMEOUT_VARIABLE = "HOSTCREDS_COMMAND_TIMEOUT_SECONDS"

_DEADLINE_ENV_VAR = "COMMAND_WAIT_TEST_DEADLINE_SECONDS"
_DEADLINE_DEFAULT_SECONDS = 2.0
# The variable a case that expects an answer reads its deadline from, which a failure
# message of such a case names.
ANSWER_DEADLINE_VARIABLE = "COMMAND_WAIT_TEST_ANSWER_DEADLINE_SECONDS"
# Long next to the short deadline above, and the same default the other bounds on a
# child a test starts use (`DOCKER_STUB_TEST_TIMEOUT_SECONDS` and
# `EXECUTABLES_TEST_TIMEOUT_SECONDS` in `tests/docker_stub.py` and
# `tests/executable_support.py`), so a stand-in that must start and answer still makes
# it on a loaded machine, while an answer case broken for good does not hold the suite.
_ANSWER_DEADLINE_DEFAULT_SECONDS = 60.0
_LIFETIME_ENV_VAR = "COMMAND_WAIT_TEST_STAND_IN_LIFETIME_SECONDS"
_LIFETIME_DEFAULT_SECONDS = 10.0


def deadline_seconds() -> float:
    """The short deadline a case about a command that never answers gives the runner,
    which a stand-in that never answers exceeds."""
    return read_positive_seconds(_DEADLINE_ENV_VAR, _DEADLINE_DEFAULT_SECONDS)


def answer_deadline_seconds() -> float:
    """The deadline a case that expects an answer gives the runner, which no load
    makes a stand-in miss."""
    return read_positive_seconds(
        ANSWER_DEADLINE_VARIABLE, _ANSWER_DEADLINE_DEFAULT_SECONDS
    )


def assert_not_ended_by_the_deadline(text: str, seconds: float) -> None:
    """Fail an answer case naming its variable when the deadline, and not the answer,
    wrote the failure `text` holds.

    A case that expects an answer asserts on what the answer says, so a failure that
    names the seconds the runner was given is the deadline ending the command instead,
    which is the load this bound exists for. The message names the variable that
    raises it, so a failure on a loaded machine says what to change.
    """
    assert f"within {seconds:g} seconds" not in text, (
        "the command gave no answer within the deadline, so this failure is the "
        "deadline and not the answer the case is about; raise "
        f"{ANSWER_DEADLINE_VARIABLE} to give a loaded machine longer"
    )


def stand_in_lifetime_seconds() -> float:
    """How long a stand-in that never answers waits before it ends itself.

    Longer than the short deadline, since a case that set both the other way round
    would never see the deadline.
    """
    lifetime = read_positive_seconds(_LIFETIME_ENV_VAR, _LIFETIME_DEFAULT_SECONDS)
    deadline = deadline_seconds()
    assert lifetime > deadline, (
        f"{_LIFETIME_ENV_VAR} ({lifetime:g}) must exceed {_DEADLINE_ENV_VAR} "
        f"({deadline:g}), or no case would see the deadline"
    )
    return lifetime
