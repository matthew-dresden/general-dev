"""A Runner of a host that lacks some of the programs it is asked to start.

The production runner of the instance, store and certificate modules raises one of
two errors for a program that is not there, and a caller words it for its own
command: `MISSING_TOOL_ERRORS` in `executable_support` names them. `MissingOn` is
the stand-in: it raises the error `missing` builds for every call that `when`
picks, and answers any other call from the runner it wraps, so a test can say that
one command of a longer sequence cannot start while the rest of the sequence runs.
Without `when` every call is refused. `named` and `containing` build the usual
selectors.

It takes the shape of `instance_ops.Runner`: the argument list, the document for
the child's standard input and an optional environment.

Like `tests/executable_support.py`, this is a sibling module under `tests/` that
pytest's prepend import mode makes importable by name.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Mapping, Sequence

Runner = Callable[..., subprocess.CompletedProcess[str]]


def named(program: str) -> Callable[[Sequence[str]], bool]:
    """A selector for the calls that start `program`."""
    return lambda argv: argv[0] == program


def containing(word: str) -> Callable[[Sequence[str]], bool]:
    """A selector for the calls whose argument list holds `word`."""
    return lambda argv: word in argv


def _every_call(argv: Sequence[str]) -> bool:
    return True


class MissingOn:
    """A Runner that refuses the calls `when` picks, as a host without the program.

    `refused` lists the argument list of each call it refused, so a test can say which
    command could not start.
    """

    def __init__(
        self,
        missing: Callable[[str], Exception],
        *,
        inner: Runner | None = None,
        when: Callable[[Sequence[str]], bool] = _every_call,
    ) -> None:
        self._missing = missing
        self._inner = inner
        self._when = when
        self.refused: list[tuple[str, ...]] = []

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if self._when(argv):
            self.refused.append(tuple(argv))
            raise self._missing(argv[0])
        assert self._inner is not None, (
            f"MissingOn was given no runner to answer {tuple(argv)!r}"
        )
        if env is None:
            return self._inner(argv, stdin)
        return self._inner(argv, stdin, env=env)
