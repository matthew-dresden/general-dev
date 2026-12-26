"""Which slice of a test suite one runner runs.

A suite that is too long for one runner is cut into `count` slices that run side by
side, each on a runner of its own. One run holds one slice when two variables are set:
`TEST_SHARD_COUNT`, how many slices there are, and `TEST_SHARD_INDEX`, which one this
run holds, from 1 to the count. A run with neither variable holds every test, and a run
with only one of them, or with a value that is not a whole number in range, is refused
with a message that names the variable.

A test belongs to the slice its node id (`tests/test_x.py::test_y[case]`) hashes to, so:

- the same id is in the same slice on every machine, in every process and on every
  run: the slice comes from SHA-256 of the id, never from `hash()`, which Python salts
  for each process, and never from the position of the test in the collection;
- the slices are disjoint and together hold every test, because an id has one digest and
  so one slice;
- a test that is added or removed moves no other test, so the slice of a test that did
  not change is the same before and after the edit.

`tests/conftest.py` reads the two variables for the session and keeps the tests of one
slice. Each pytest-xdist worker does the same on its own, and they agree on what was
collected because the answer depends on the id alone.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass

INDEX_VARIABLE = "TEST_SHARD_INDEX"
COUNT_VARIABLE = "TEST_SHARD_COUNT"

# A whole number of 1 or more, in the digits 0 to 9 only: no sign, no leading zero, no
# separator and no white space, so a value reads the same to every consumer of it.
_POSITIVE_WHOLE_NUMBER = re.compile(r"[1-9][0-9]*")

# How many bytes of the digest pick the slice. Eight bytes are 64 bits, far more than
# any count of slices, so the remainders after the division by the count are even.
_DIGEST_BYTES = 8


class ShardError(ValueError):
    """A shard variable that is missing or is not a whole number in range; the message
    names the variable."""


@dataclass(frozen=True)
class Shard:
    """One slice of `count`: `index` runs from 1 to `count`."""

    index: int
    count: int

    def __post_init__(self) -> None:
        _require_count(self.count)
        if not 1 <= self.index <= self.count:
            raise ShardError(
                f"{INDEX_VARIABLE} must be a whole number from 1 to {COUNT_VARIABLE} "
                f"({self.count}), got {self.index}"
            )

    def holds(self, node_id: str) -> bool:
        """Whether the test with this node id is in this slice."""
        return slice_of(node_id, self.count) == self.index


def _require_count(count: int) -> None:
    if count < 1:
        raise ShardError(
            f"{COUNT_VARIABLE} must be a whole number of 1 or more, got {count}"
        )


def slice_of(node_id: str, count: int) -> int:
    """The slice, from 1 to `count`, that the test with this node id belongs to."""
    _require_count(count)
    digest = hashlib.sha256(node_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:_DIGEST_BYTES], "big") % count + 1


def _whole_number(environ: Mapping[str, str], variable: str) -> int | None:
    """The value of `variable` as a whole number of 1 or more, or None when it is unset
    or empty: make hands an empty value to a variable nobody set."""
    text = environ.get(variable, "")
    if text == "":
        return None
    if _POSITIVE_WHOLE_NUMBER.fullmatch(text) is None:
        raise ShardError(
            f"{variable} must be a whole number of 1 or more, got {text!r}"
        )
    return int(text)


def read_count(environ: Mapping[str, str]) -> int:
    """The number of slices, for a caller that has no use for an index of its own."""
    count = _whole_number(environ, COUNT_VARIABLE)
    if count is None:
        raise ShardError(f"{COUNT_VARIABLE} is not set; give the number of slices")
    return count


def read_shard(environ: Mapping[str, str]) -> Shard | None:
    """The slice the two variables name, or None when neither is set.

    Setting one without the other is refused, so a runner that lost one of them does not
    quietly run every test.
    """
    index = _whole_number(environ, INDEX_VARIABLE)
    count = _whole_number(environ, COUNT_VARIABLE)
    if index is None and count is None:
        return None
    if count is None:
        raise ShardError(
            f"{COUNT_VARIABLE} is not set while {INDEX_VARIABLE}={index}; "
            "set both or neither"
        )
    if index is None:
        raise ShardError(
            f"{INDEX_VARIABLE} is not set while {COUNT_VARIABLE}={count}; "
            "set both or neither"
        )
    return Shard(index, count)
