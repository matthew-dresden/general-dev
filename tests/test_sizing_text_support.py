"""The words a sizing text may not use are found whatever sentence they are in.

`sizing_text_support` is what keeps a price and a ranking out of the text that sizes an
EC2 engine. A guard that finds only the wording that was once there lets the same claim
come back in other words, so these cases give it a sentence that carries the claim in
words nobody wrote before, one case for each word it has to find, and the sentences of
the real text that it has to leave alone.
"""

from __future__ import annotations

import pytest
from sizing_text_support import prices_in, rankings_in

# A claim that has no `$` and no `cheap`: a price in a currency code and a rate, a
# ranking by `least` and `expensive`, and a statement of memory that no run measured.
_A_PARAPHRASED_CLAIM = (
    "runs out of memory and is the least expensive choice, at 0.0168 USD per hour, "
    "on Graviton2"
)


def test_a_claim_in_other_words_is_found_as_a_price_and_as_a_ranking() -> None:
    assert prices_in(_A_PARAPHRASED_CLAIM) == ["USD", "per hour"]
    assert rankings_in(_A_PARAPHRASED_CLAIM) == ["least", "expensive"]


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("about $0.12", "$0"),
        ("costs 0.12 USD", "USD"),
        ("costs 0.11 EUR", "EUR"),
        ("costs 0.10 GBP", "GBP"),
        ("costs 12$", "2$"),
        ("costs 12 $", "2 $"),
        ("billed per hour", "per hour"),
        ("billed by an hour", "an hour"),
        ("0.12/hr", "/hr"),
    ],
)
def test_each_word_that_states_a_price_is_found(text: str, found: str) -> None:
    assert prices_in(text) == [found]


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("the cheapest type", "cheapest"),
        ("a cheaper type", "cheaper"),
        ("an inexpensive type", "inexpensive"),
        ("an expensive type", "expensive"),
        ("an economical type", "economical"),
        ("a proven size", "proven"),
        ("the best type", "best"),
        ("at least 4 GiB", "least"),
    ],
)
def test_each_word_that_ranks_a_type_is_found(text: str, found: str) -> None:
    assert rankings_in(text) == [found]


@pytest.mark.parametrize(
    "text",
    [
        "A build of a profile with the `aws` and `node` bundles completed on a "
        "`t4g.medium` engine (2 vCPU, 4 GiB) with no out-of-memory kill.",
        "4 vCPU and 8 GiB on Graviton4.",
        "A type with less memory, such as `t4g.small` (2 GiB), is not covered by "
        "that build.",
        "Prices are AWS's to state, and a price written here goes stale.",
    ],
)
def test_the_measured_sentences_are_left_alone(text: str) -> None:
    assert prices_in(text) == []
    assert rankings_in(text) == []


@pytest.mark.parametrize("text", ["a bestowed name", "a leastwise reading"])
def test_a_word_that_only_starts_like_a_ranking_word_is_left_alone(text: str) -> None:
    assert rankings_in(text) == []
