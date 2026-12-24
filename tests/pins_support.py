"""The rule that says the container takes every tool at its latest release, as a check.

The container is built from the latest Ubuntu LTS with every feature at its `latest` tag
and every option that picks a release set to `latest`, to `lts` for Node, or to `none`
where the option means "what the base or the runtime ships" (`docs/devcontainer.md`,
"Versions"). Nothing is pinned, so a number in a feature id or in an option is drift.
`pin_problems` finds it and returns what it found as lines of text, an empty list when
there is none, so a test can hold the real files to it and a test can show that it fails
when it should.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

LATEST = "latest"

# An option value that names a release: a number, or text that begins with a digit, a
# `v` and a digit, or a range operator and a digit (`3.14`, `10.17.0`, `v1.2.3`,
# `^11.0.0`, `>=5`).
_NAMES_A_RELEASE = re.compile(r"[\^~<>=v]*\d")


def tag_of(feature_id: str) -> str | None:
    """The tag of a feature id, which follows the `:` after the last `/` (a registry can
    have a port, and the part before the last `/` is not a tag). A digest, which follows
    an `@`, is returned whole, and None says the id names no tag."""
    last = feature_id.rpartition("/")[2]
    if "@" in last:
        return last.partition("@")[2]
    _, colon, tag = last.partition(":")
    return tag if colon else None


def names_a_release(value: object) -> bool:
    """Whether an option value picks a release: any number, and any text that starts
    like one. A boolean is a switch and not a number, though Python counts it as one."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    return isinstance(value, str) and _NAMES_A_RELEASE.match(value) is not None


def pin_problems(features: Mapping[str, object]) -> list[str]:
    """What is not at `latest` in a `features` block: each id whose tag is not `latest`,
    and each option that names a release."""
    problems: list[str] = []
    for feature_id, options in features.items():
        tag = tag_of(feature_id)
        if tag != LATEST:
            problems.append(f"{feature_id}: the tag is {tag!r}, not {LATEST!r}")
        if not isinstance(options, dict):
            continue
        for name, value in options.items():
            if names_a_release(value):
                problems.append(
                    f"{feature_id}: the option {name} is {value!r}, a release"
                )
    return problems
