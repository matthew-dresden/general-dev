"""The one table of origin URLs that the Python rule and the shell rule are both held
to.

A URL of origin is refused when it holds a password, white space or a control character,
or a port that is not a number (`docs/devcontainer.md`, A pinned `tool_ref`). The rule
is written once for each language: `tool_ref.parse_origin`, which the resolver calls,
and `rdc_refuse_origin` of `.devcontainer/remote-docker/container.sh`, which every
command that reads origin calls. A rule that is written twice can drift, so each case
here is the answer of both, and `tests/test_origin_password.py` runs the same table
through each.

The rule: the authority of a URL with a scheme (`scheme://`) is what stands between the
`://` and the first `/`, `?` or `#`. The user-info is what comes before the last `@` of
the authority, and the password is the text after the first `:` of the user-info, so a
password may hold an `@` or a `:`, a percent-encoded `:` separates nothing, an empty
password is none, a user name alone is allowed, and an `@` after the authority is no
user-info. The port is the text after the `:` that follows the host, which is the first
`:` of the host, or the first `:` after the `]` of a bracketed IPv6 host, and it is made
of digits or is empty. An address with no scheme, which is an scp-like address or a
path, has no password and no port. White space and control characters are refused
anywhere in a URL of any kind.

A template holds `{user}` and `{secret}`, each made for the run, so a case can say that
no part of the user-info is in any output without a literal credential written in this
file.
"""

from __future__ import annotations

import enum
import hashlib
import uuid
from typing import NamedTuple
from urllib.parse import quote

# What a refusal says, in both languages: the problem, and the command that fixes it.
FIX = "git remote set-url origin https://<host>/<owner>/<repo>.git"

# What the refusal of a password adds, in both languages: a password can come from a
# rule of a git config file that rewrites a URL, which git applies to origin, so the URL
# that `git remote -v` and `git config remote.origin.url` show can have none. The
# command lists those rules.
INSTEAD_OF = "git config --show-origin --get-regexp '^url\\..*\\.insteadof$'"
INSTEAD_OF_LINE = (
    "A url.<base>.insteadOf rule in a git config file can add a password to a URL that "
    "has none; "
    f"list the rules and the file of each:  {INSTEAD_OF}"
)

# What the refusal of a build that has no credential for origin adds, in shell. A URL of
# origin with a ':' after its user name makes git take the rest for a password that is
# empty, so git asks no credential helper, which is the same refusal as for a host that
# has no credential.
NO_CREDENTIALS_LINE = "If the URL of origin has a ':' after the user name, take it out."


class Refusal(enum.Enum):
    """What a URL of origin is refused for. The value is the problem as both languages
    name it."""

    NONE = ""
    PASSWORD = "holds a password"
    UNUSABLE = "is not usable: it holds white space or a control character"
    PORT = "is not usable: the port of its authority is not a number"


ACCEPTED, PASSWORD, UNUSABLE, PORT = (
    Refusal.NONE,
    Refusal.PASSWORD,
    Refusal.UNUSABLE,
    Refusal.PORT,
)

# The problem of the password refusal, which the paths of a build assert on their own.
PROBLEM = PASSWORD.value

# The whole message of the resolver for each refusal, which is what `tool-resolve`
# prints on standard error.
PASSWORD_REFUSAL = (
    "ERROR: the URL of origin holds a password, so nothing is made\n"
    "Take the password out of the URL and let this machine's credential helper supply "
    f"it:  {FIX}\n"
    f"{INSTEAD_OF_LINE}"
)
UNUSABLE_REFUSAL = (
    "ERROR: the URL of origin is not usable: it holds white space or a control "
    "character\n"
    f"Write it on one line with no white space:  {FIX}"
)
PORT_REFUSAL = (
    "ERROR: the URL of origin is not usable: the port of its authority is not a "
    "number\n"
    "A '/', '?' or '#' in a user name or a password ends the authority early, so what "
    "follows "
    "its ':' reads as the port. Take any password out of the URL, and write those "
    "characters of "
    f"a user name percent-encoded:  {FIX}"
)
MESSAGES: dict[Refusal, str] = {
    PASSWORD: PASSWORD_REFUSAL,
    UNUSABLE: UNUSABLE_REFUSAL,
    PORT: PORT_REFUSAL,
}


class Case(NamedTuple):
    """One URL of origin, as a template, and what the rule refuses it for, if
    anything."""

    name: str
    template: str
    refusal: Refusal

    def url(self, user: str, secret: str) -> str:
        return self.template.format(user=user, secret=secret)


CASES: tuple[Case, ...] = (
    Case(
        "a user name and a password",
        "https://{user}:{secret}@github.com/owner/repo.git",
        PASSWORD,
    ),
    Case(
        "a password and no user name",
        "https://:{secret}@github.com/owner/repo.git",
        PASSWORD,
    ),
    Case("a user name alone", "https://{user}@github.com/owner/repo.git", ACCEPTED),
    Case(
        "a user name and an empty password",
        "https://{user}:@github.com/owner/repo.git",
        ACCEPTED,
    ),
    Case(
        "an empty user name and an empty password",
        "https://:@github.com/owner/repo.git",
        ACCEPTED,
    ),
    Case("no user-info", "https://github.com/owner/repo.git", ACCEPTED),
    Case("a port and no user-info", "https://github.com:8443/owner/repo.git", ACCEPTED),
    Case(
        "a password that holds an at sign",
        "https://{user}:pa@{secret}@github.com/owner/repo.git",
        PASSWORD,
    ),
    Case(
        "a password that holds a colon",
        "https://{user}:a:{secret}@github.com/owner/repo.git",
        PASSWORD,
    ),
    Case(
        "a password that ends in a colon",
        "https://{user}:{secret}:@github.com/owner/repo.git",
        PASSWORD,
    ),
    Case(
        "several at signs in the user-info",
        "https://{user}@x:{secret}@github.com/owner/repo.git",
        PASSWORD,
    ),
    Case(
        "a percent-encoded colon in the user name",
        "https://{user}%3A{secret}@github.com/owner/repo.git",
        ACCEPTED,
    ),
    Case(
        "a percent-encoded colon and a password",
        "https://{user}%3Ax:{secret}@github.com/owner/repo.git",
        PASSWORD,
    ),
    Case(
        "a percent-encoded at sign in a user name",
        "https://{user}%40example.com@github.com/owner/repo.git",
        ACCEPTED,
    ),
    Case(
        "an unencoded at sign in a user name",
        "https://{user}@x@github.com/owner/repo.git",
        ACCEPTED,
    ),
    Case("an ipv6 host", "https://[::1]:8443/owner/repo.git", ACCEPTED),
    Case(
        "an ipv6 host and a user name",
        "https://{user}@[::1]:8443/owner/repo.git",
        ACCEPTED,
    ),
    Case(
        "an ipv6 host and a password",
        "https://{user}:{secret}@[::1]:8443/owner/repo.git",
        PASSWORD,
    ),
    Case(
        "an at sign in the path", "https://github.com/owner/repo@{secret}.git", ACCEPTED
    ),
    Case(
        "a colon and an at sign in the path",
        "https://github.com/owner/a:b@{secret}",
        ACCEPTED,
    ),
    Case(
        "a colon and an at sign in the query",
        "https://github.com?t={user}:{secret}@x",
        ACCEPTED,
    ),
    Case(
        "a colon and an at sign in the fragment",
        "https://github.com#{user}:{secret}@x",
        ACCEPTED,
    ),
    Case(
        "an http url", "http://{user}:{secret}@github.com:8080/owner/repo.git", PASSWORD
    ),
    Case(
        "an uppercase scheme",
        "HTTPS://{user}:{secret}@github.com/owner/repo.git",
        PASSWORD,
    ),
    Case(
        "an ssh url with a password",
        "ssh://git:{secret}@github.com/owner/repo.git",
        PASSWORD,
    ),
    Case(
        "an ssh url with a user name", "ssh://git@github.com/owner/repo.git", ACCEPTED
    ),
    Case(
        "a file url with a password",
        "file://{user}:{secret}@localhost/srv/repo.git",
        PASSWORD,
    ),
    Case("a git url", "git://github.com/owner/repo.git", ACCEPTED),
    Case("an scp-like address", "git@github.com:owner/repo.git", ACCEPTED),
    Case(
        "an scp-like address with a colon in the user",
        "{user}:{secret}@github.com:o/r.git",
        ACCEPTED,
    ),
    Case("a local path", "/srv/git/repo.git", ACCEPTED),
    Case(
        "a local path with a colon and an at sign",
        "/srv/{user}:{secret}@host/repo.git",
        ACCEPTED,
    ),
    Case(
        "a path that holds a scheme separator",
        "/srv/a://{user}:{secret}@host/repo.git",
        ACCEPTED,
    ),
    Case(
        "a network-path reference",
        "//{user}:{secret}@github.com/owner/repo.git",
        ACCEPTED,
    ),
    # The authority ends at the first '/', '?' or '#', so a user-info that stands after
    # a '?' or a '#' is part of the query or the fragment and no user-info, and the host
    # is the one before it.
    Case(
        "a second host in the query after an at sign",
        "https://github.com?t={user}:{secret}@evil.example.invalid",
        ACCEPTED,
    ),
    Case(
        "a second host in the fragment after an at sign",
        "https://github.com#{user}:{secret}@evil.example.invalid",
        ACCEPTED,
    ),
    Case(
        "a port and a second host in the query",
        "https://github.com:8443?t={user}:{secret}@evil.example.invalid",
        ACCEPTED,
    ),
    Case(
        "an ipv6 host and a second host in the query",
        "https://[::1]:8443?t={user}:{secret}@evil.example.invalid",
        ACCEPTED,
    ),
    Case(
        "a user name and a second host in the query",
        "https://{user}@github.com?t=a:b@evil.example.invalid",
        ACCEPTED,
    ),
    Case(
        "a user name and a second host in the fragment",
        "https://{user}@github.com#a:b@evil.example.invalid",
        ACCEPTED,
    ),
    Case(
        "a second host in a query after the path",
        "https://github.com/owner/repo.git?t={user}:{secret}@evil.example.invalid",
        ACCEPTED,
    ),
    Case(
        "a second host in a fragment after the path",
        "https://github.com/owner/repo.git#{user}:{secret}@evil.example.invalid",
        ACCEPTED,
    ),
    Case("a password and a query", "https://{user}:{secret}@github.com?t=1", PASSWORD),
    Case(
        "a password and a fragment", "https://{user}:{secret}@github.com#frag", PASSWORD
    ),
    Case(
        "a password and a query that holds an at sign",
        "https://{user}:{secret}@github.com?t=a@evil.example.invalid",
        PASSWORD,
    ),
    Case(
        "a password and a fragment that holds an at sign",
        "https://{user}:{secret}@github.com#a@evil.example.invalid",
        PASSWORD,
    ),
    # White space and control characters are refused anywhere in the URL, before the
    # rest of the rule reads it, so a password behind one is refused for that and shown
    # no part of.
    Case(
        "a leading space before a password",
        " https://{user}:{secret}@github.com/owner/repo.git",
        UNUSABLE,
    ),
    Case("a leading tab", "\thttps://github.com/owner/repo.git", UNUSABLE),
    Case("a trailing space", "https://github.com/owner/repo.git ", UNUSABLE),
    Case("a trailing line feed", "https://github.com/owner/repo.git\n", UNUSABLE),
    Case("a space in the path", "https://github.com/owner/my repo.git", UNUSABLE),
    Case(
        "a space in the user-info",
        "https://{user}:{secret} x@github.com/owner/repo.git",
        UNUSABLE,
    ),
    Case(
        "a line feed that starts a second key",
        "https://github.com/owner/repo.git\nhost=evil.example.invalid",
        UNUSABLE,
    ),
    Case("a carriage return", "https://github.com/owner/repo.git\r", UNUSABLE),
    Case("an escape character", "https://github.com/owner/repo\x1b[31m.git", UNUSABLE),
    Case("a delete character", "https://github.com/owner/repo\x7f.git", UNUSABLE),
    Case(
        "a space in an scp-like address", "git@github.com:owner/my repo.git", UNUSABLE
    ),
    Case("a space in a local path", "/srv/my repo.git", UNUSABLE),
    # An authority whose port is not made of digits. A password that holds an unencoded
    # '/', '?' or '#' ends the authority there, so the text after the ':' of what is
    # left reads as a port.
    Case(
        "a password that holds a slash",
        "https://{user}:{secret}/rest@github.com/owner/repo.git",
        PORT,
    ),
    Case(
        "a password that holds a question mark",
        "https://{user}:{secret}?rest@github.com/owner/repo.git",
        PORT,
    ),
    Case(
        "a password that holds a number sign",
        "https://{user}:{secret}#rest@github.com/owner/repo.git",
        PORT,
    ),
    Case("a port that is not a number", "https://github.com:abc/owner/repo.git", PORT),
    Case(
        "a port with a trailing letter", "https://github.com:80a/owner/repo.git", PORT
    ),
    Case("a port and a second colon", "https://github.com:80:90/owner/repo.git", PORT),
    Case("a port that is not a number and no path", "https://github.com:abc", PORT),
    Case("a port that is not a number and a query", "https://github.com:abc?x=1", PORT),
    Case(
        "an ipv6 host and a port that is not a number",
        "https://[::1]:80x/owner/repo.git",
        PORT,
    ),
    Case(
        "a user name and a port that is not a number",
        "https://{user}@github.com:abc/owner/repo.git",
        PORT,
    ),
    Case(
        "a password and a port that is not a number",
        "https://{user}:{secret}@github.com:abc/owner/repo.git",
        PASSWORD,
    ),
    Case("an empty port", "https://github.com:/owner/repo.git", ACCEPTED),
    Case(
        "a port and a user name",
        "https://{user}@github.com:8443/owner/repo.git",
        ACCEPTED,
    ),
    Case("an ssh url with a port", "ssh://git@github.com:22/owner/repo.git", ACCEPTED),
    Case(
        "a port that is not a number in an scp-like address",
        "git@github.com:abc/o/r.git",
        ACCEPTED,
    ),
)


def made_for_the_run() -> tuple[str, str]:
    """A user name and a password that no output may hold, made for this run."""
    return f"user{uuid.uuid4().hex}", f"s3cr3t{uuid.uuid4().hex}"


def forms_of_the_user_info(user: str, secret: str) -> list[str]:
    """Every shape the user-info could take in an output: its parts, the pair, a
    percent-encoded form, and the digest of each as hexadecimal text."""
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
        assert form not in output, (
            f"the output holds {form[:12]}... of the user-info: {output!r}"
        )
