"""Which slice of a test suite one runner runs."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

INDEX_VARIABLE = "TEST_SHARD_INDEX"
COUNT_VARIABLE = "TEST_SHARD_COUNT"


class ShardError(ValueError):
    """A shard variable that is missing or is not a whole number in range."""


@dataclass(frozen=True)
class Shard:
    """One slice of `count`: `index` runs from 1 to `count`."""

    index: int
    count: int

    def holds(self, node_id: str) -> bool:
        return True


def slice_of(node_id: str, count: int) -> int:
    return 1


def read_count(environ: Mapping[str, str]) -> int:
    return 1


def read_shard(environ: Mapping[str, str]) -> Shard | None:
    return None
