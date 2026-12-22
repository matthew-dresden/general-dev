"""The one table of origin URLs that the Python rule and the shell rule are both held to.

A URL of origin that holds a password is refused (`docs/devcontainer.md`, A pinned `tool_ref`). The
rule is written once for each language: `tool_ref.parse_origin`, which the resolver calls, and
`rdc_refuse_password_in_origin` of `.devcontainer/remote-docker/container.sh`, which every
command that reads origin calls. A rule that is written twice can drift, so each case here is the
answer of both, and `tests/test_origin_password.py` runs the same table through each.

The rule: a URL with a scheme (`scheme://`) whose user-info holds a password is refused. The
authority ends at the first `/`, `?` or `#`, the user-info is what comes before its last `@`, and
the password is the text after the first `:` of the user-info, so a password may hold an `@` or a
`:`, a percent-encoded `:` separates nothing, an empty password is none, a user name alone is
allowed, and an `@` after the authority is no user-info. An address with no scheme, which is an
scp-like address or a path, has no password syntax.

A template holds `{user}` and `{secret}`, each made for the run, so a case can say that no part of
the user-info is in any output without a literal credential written in this file.
"""

from __future__ import annotations

import hashlib
import uuid
from typing import NamedTuple
from urllib.parse import quote

# What a refusal says, in both languages: the problem, and the command that fixes it.
PROBLEM = "holds a password"
FIX = "git remote set-url origin https://<host>/<owner>/<repo>.git"

# The whole message of the resolver, which is what `tool-resolve` prints on standard error.
PASSWORD_REFUSAL = (
    "ERROR: the URL of origin holds a password, so nothing is made\n"
    f"Take the password out of the URL and let this machine's credential helper supply it:  {FIX}"
)


class Case(NamedTuple):
    """One URL of origin, as a template, and whether the rule refuses it."""

    name: str
    template: str
    refused: bool

    def url(self, user: str, secret: str) -> str:
        return self.template.format(user=user, secret=secret)


CASES: tuple[Case, ...] = (
    Case("a user name and a password", "https://{user}:{secret}@github.com/owner/repo.git", True),
    Case("a password and no user name", "https://:{secret}@github.com/owner/repo.git", True),
    Case("a user name alone", "https://{user}@github.com/owner/repo.git", False),
    Case("a user name and an empty password", "https://{user}:@github.com/owner/repo.git", False),
    Case("an empty user name and an empty password", "https://:@github.com/owner/repo.git", False),
    Case("no user-info", "https://github.com/owner/repo.git", False),
    Case("a port and no user-info", "https://github.com:8443/owner/repo.git", False),
    Case(
        "a password that holds an at sign",
        "https://{user}:pa@{secret}@github.com/owner/repo.git",
        True,
    ),
    Case(
        "a password that holds a colon",
        "https://{user}:a:{secret}@github.com/owner/repo.git",
        True,
    ),
    Case(
        "several at signs in the user-info",
        "https://{user}@x:{secret}@github.com/owner/repo.git",
        True,
    ),
    Case(
        "a percent-encoded colon in the user name",
        "https://{user}%3A{secret}@github.com/owner/repo.git",
        False,
    ),
    Case(
        "a percent-encoded colon and a password",
        "https://{user}%3Ax:{secret}@github.com/owner/repo.git",
        True,
    ),
    Case(
        "a percent-encoded at sign in a user name",
        "https://{user}%40example.com@github.com/owner/repo.git",
        False,
    ),
    Case("an ipv6 host", "https://[::1]:8443/owner/repo.git", False),
    Case("an ipv6 host and a user name", "https://{user}@[::1]:8443/owner/repo.git", False),
    Case(
        "an ipv6 host and a password",
        "https://{user}:{secret}@[::1]:8443/owner/repo.git",
        True,
    ),
    Case("an at sign in the path", "https://github.com/owner/repo@{secret}.git", False),
    Case("a colon and an at sign in the path", "https://github.com/owner/a:b@{secret}", False),
    Case("a colon and an at sign in the query", "https://github.com?t={user}:{secret}@x", False),
    Case("a colon and an at sign in the fragment", "https://github.com#{user}:{secret}@x", False),
    Case("an http url", "http://{user}:{secret}@github.com:8080/owner/repo.git", True),
    Case("an uppercase scheme", "HTTPS://{user}:{secret}@github.com/owner/repo.git", True),
    Case("an ssh url with a password", "ssh://git:{secret}@github.com/owner/repo.git", True),
    Case("an ssh url with a user name", "ssh://git@github.com/owner/repo.git", False),
    Case("a file url with a password", "file://{user}:{secret}@localhost/srv/repo.git", True),
    Case("a git url", "git://github.com/owner/repo.git", False),
    Case("an scp-like address", "git@github.com:owner/repo.git", False),
    Case(
        "an scp-like address with a colon in the user", "{user}:{secret}@github.com:o/r.git", False
    ),
    Case("a local path", "/srv/git/repo.git", False),
    Case("a local path with a colon and an at sign", "/srv/{user}:{secret}@host/repo.git", False),
    Case("a network-path reference", "//{user}:{secret}@github.com/owner/repo.git", False),
)


def made_for_the_run() -> tuple[str, str]:
    """A user name and a password that no output may hold, made for this run."""
    return f"user{uuid.uuid4().hex}", f"s3cr3t{uuid.uuid4().hex}"


def forms_of_the_user_info(user: str, secret: str) -> list[str]:
    """Every shape the user-info could take in an output: its parts, the pair, a percent-encoded
    form, and the digest of each as hexadecimal text."""
    plain = [user, secret, f"{user}:{secret}"]
    digests = [
        hashlib.new(algorithm, text.encode("utf-8")).hexdigest()
        for algorithm in ("md5", "sha1", "sha256")
        for text in plain
    ]
    return [*plain, quote(user, safe=""), quote(secret, safe=""), *digests]


def holds_no_part_of_the_user_info(output: str, user: str, secret: str) -> None:
    """The case fails when `output` holds any form of the user-info."""
    for form in forms_of_the_user_info(user, secret):
        assert form not in output, f"the output holds {form[:12]}... of the user-info: {output!r}"
