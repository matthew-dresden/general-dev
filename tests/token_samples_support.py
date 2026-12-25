"""Tokens of the shape GitHub issues, generated for a run.

A token-shaped literal in a test would be a finding of this repository's own secrets
scan, so every case that needs one builds it here from a prefix and generated
characters. The module imports nothing from a package under test, so a suite of the
scanner and a suite of the devcontainer plugin can both use it.
"""

from __future__ import annotations

import uuid


def a_token(prefix: str, length: int) -> str:
    """`prefix` and `length` more characters, generated for this run: the shape of a
    token, which no source file holds and the repository's own scan never meets."""
    body = ""
    while len(body) < length:
        body += uuid.uuid4().hex
    return prefix + body[:length]


def a_github_token(prefix: str) -> str:
    """A token of the kind `prefix` names, in the length GitHub gives that kind: 22
    characters, an underscore and 59 for a fine-grained one, and 36 for every other."""
    if prefix == "github_pat_":
        return a_token(prefix, 22) + "_" + a_token("", 59)
    return a_token(prefix, 36)
