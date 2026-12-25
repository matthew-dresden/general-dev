"""What a statement about the size of an instance may not say.

A sentence that sizes an instance here states what was measured: a type, its vCPU and
memory, a build that completed on it. A price and a ranking of one type over another
are not measured in this repository, and a price goes stale, so the words they are
written in cannot be in a sizing text, however the sentence around them is phrased.
`prices_in` and `rankings_in` return those words, in the order they stand in the text,
and the tests that read a sizing text assert that both come back empty.
"""

from __future__ import annotations

import re

_A_PRICE = re.compile(r"\$\s?\d")
_A_RANKING = re.compile(r"\bcheap\w*", re.IGNORECASE)


def prices_in(text: str) -> list[str]:
    """The words of `text` that state or point at a price."""
    return [found.group(0) for found in _A_PRICE.finditer(text)]


def rankings_in(text: str) -> list[str]:
    """The words of `text` that rank one instance type over another."""
    return [found.group(0) for found in _A_RANKING.finditer(text)]
