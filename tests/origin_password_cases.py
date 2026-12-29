"""The one table of origin URLs that the Python rule and the shell rule are both held
to.

A URL of origin is refused when it starts with `-`, which git would read as an option,
holds a character that is not printable ASCII, holds a password, has a port that is not
a number, has no scheme and a `:` before its `@`, or has no scheme and an `@` between
a `[` and the next `]` (`docs/devcontainer.md`, A pinned `tool_ref`), checked in that
order, so a URL that is refused for two reasons is told the first. The rule is
written once for each language: `tool_ref.parse_origin`, which the resolver calls, and
`rdc_refuse_origin` of `.devcontainer/remote-docker/container.sh`, which every command
that reads origin calls. A rule that is written twice can drift, so each case here is
the answer of both, and `tests/test_origin_password.py` runs the same table through
each.

The rule: the authority of a URL with a scheme (`scheme://`) is what stands between the
`://` and the first `/`, `?` or `#`. The user-info is what comes before the last `@` of
the authority, and the password is the text after the first `:` of the user-info, so a
password may hold an `@` or a `:`, a percent-encoded `:` separates nothing, an empty
password is none, a user name alone is allowed, and an `@` after the authority is no
user-info. The port is the text after the `:` that follows the host, which is the first
`:` of the host, or the first `:` after the `]` of a bracketed IPv6 host, and it is made
of digits or is empty. An address with no scheme, which is an scp-like address or a
path, has no password and no port.

Characters: every byte of a URL of any kind is a printable ASCII character, 0x21 to
0x7E. White space, a control character and every character outside ASCII are refused,
whatever the locale says about them. The shell cannot decide what Unicode calls white
space or non-printable in a way that does not depend on the locale, and a rule that
differs by locale is the defect, so both copies refuse the same set, a printable letter
with an accent included.

A login before the host of an address with no scheme: git reads an address with no
scheme as scp-like when a `:` comes before any `/` of it, as a host and the path of a
repository on that host. The host ends at the first `:` that follows the `]` of the
first `@[` when the address has one, and at its first `:` otherwise. So
`<user>:<secret>@<host>:<path>` makes git start ssh for a host named `<user>`, with
`<secret>@<host>:<path>` as the path of the repository, and the secret goes to a host
that was never meant to have it, and `x@<user>:<secret>@[::1]:<path>` makes git start
ssh for the host `::1` with the login `x@<user>:<secret>`. Probed with git 2.50.1 and a
stand-in ssh, which `tests/test_origin_scp_like_git.py` keeps:
`<user>:<secret>@example.invalid:team/repo.git` reached ssh as host `<user>`, with the
remote command `git-upload-pack '<secret>@example.invalid:team/repo.git'`, while
`git@example.invalid:team/repo.git` reached host `git@example.invalid`, and an address
with a `/` before its first `:` (`/srv/<user>:<secret>@host/repo.git`) is a path on this
machine and started no ssh at all. So an address with no scheme is refused when a `:`
comes before its first `@[`, or before its first `@` when it has no `@[`, and before any
`/`, and its message says to write the URL with a scheme and no password.
`git@<host>:<path>`, `git@[::1]:<path>` and an address with no `@` are not refused. Two
addresses have that shape, a `:` before an `@`, and both are refused:
`<host>:<dir>/a@b`, a path on a host that holds an `@`, is the false positive of this
rule, and `<user>@<host>:<dir>/a@[b]:c` is a real login, since git gives ssh the host
argument `<user>@<host>:<dir>/a@b`, which ssh reads as the login `<user>@<host>:<dir>/a`
on the host `b`. Writing the first with a scheme (`ssh://<host>/<dir>/a@b`) avoids the
refusal.

An `@` between brackets: git ends a host that starts with `[`, at the start of the
address or after the first `@` that has a `[` right behind it, after its `]`, and hands
what stood between the brackets to ssh as the host argument, with the brackets off and
whatever they held, and with whatever stood before that `@` in front of it. Probed the
same way, `x@[<user>:<secret>@h]:<path>` and `[x@<user>:<secret>@h]:<path>` gave ssh
the host argument `x@<user>:<secret>@h`, `[x@<user>:<secret>@::1]:<path>` gave
`x@<user>:<secret>@::1`, and `x[]@[<user>:<secret>@h]:<path>` gave
`x[]@<user>:<secret>@h`, a login that carries the secret. So an address with no scheme
is refused when a `:` comes before any `/` of it and an `@` stands between a `[` and
the next `]`, wherever that `[` stands, under its own heading, since `[x@y]:<path>`
holds no secret and the login heading would be false of it. The message says to write
the URL with a scheme and no password. A host in brackets is an IPv6 literal, which
holds no `@`, so what stays accepted is `git@[::1]:<path>`, `user@[fe80::1]:<path>`,
`[::1]:<path>`, an `@` after the brackets (`a@[b]:c@d`), a `[` that no `]` follows
(`<host>:<dir>/re[po`), and a path of this machine, which reaches no host: an address
with a `/` before its first `:` or with no `:` at all (`/srv/[a@b]/repo.git`). The
false positive of this rule is `<host>:<dir>/[a@b]`, a path on a host that holds an `@`
between brackets.

What a message shows: a token can be written in the user-info, the query string or the
fragment of a URL, so a message that names origin shows its scheme, its host and port,
and its path, and nothing else (`Remote.display` and `rdc_url_shown`). What git is given
keeps the query string and the fragment, and loses the user-info of an http or https
URL (`Remote.url` and `rdc_url_without_userinfo`). An address with no scheme is a path
or an scp-like `<user>@<host>:<path>`, which have no query string and no fragment, and
it is shown as it was written, whatever it holds: a user name before its `@`, and a
`?` or a `#` in its path. The rules above leave it no password.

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

# What the refusal of a character that is not printable ASCII tells, which the resolver
# also says of a standard input that is not UTF-8 text.
ASCII_ADVICE = "Write it as ASCII, with percent-encoding for any other byte"

# What the refusal of a password adds, in both languages: a password can come from a
# rule of a git config file that rewrites a URL, which git applies to origin, so the URL
# that `git remote -v` and `git config remote.origin.url` show can have none. The
# command lists those rules.
INSTEAD_OF = "git config --show-origin --get-regexp '^url\\..*\\.insteadof$'"
INSTEAD_OF_LINE = (
    "A url.<base>.insteadOf rule in a git config file can add a password to a URL that "
    f"has none; list the rules and the file of each:  {INSTEAD_OF}"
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
    CREDENTIAL = "holds a password"
    UNUSABLE = (
        "is not usable: it holds white space, a control character or a character that "
        "is not printable ASCII"
    )
    PORT = "is not usable: the port of its authority is not a number"
    OPTION = "is not usable: it starts with '-', which git would read as an option"
    LOGIN = "is not usable: it has no scheme and a ':' before its '@'"
    BRACKETS = "is not usable: it has no scheme and an '@' between '[' and ']'"


ACCEPTED, CREDENTIAL, UNUSABLE, PORT, OPTION, LOGIN, BRACKETS = (
    Refusal.NONE,
    Refusal.CREDENTIAL,
    Refusal.UNUSABLE,
    Refusal.PORT,
    Refusal.OPTION,
    Refusal.LOGIN,
    Refusal.BRACKETS,
)

# The problem of the password refusal, which the paths of a build assert on their own.
PROBLEM = CREDENTIAL.value

# The whole message of the resolver for each refusal, which is what `tool-resolve`
# prints on standard error.
PASSWORD_REFUSAL = (
    "ERROR: the URL of origin holds a password, so nothing is made\n"
    "Take the password out of the URL and let this machine's credential helper supply "
    f"it:  {FIX}\n"
    f"{INSTEAD_OF_LINE}"
)
UNUSABLE_REFUSAL = (
    f"ERROR: the URL of origin {Refusal.UNUSABLE.value}\n"
    f"{ASCII_ADVICE}, on one line with no white space:  {FIX}"
)
PORT_REFUSAL = (
    "ERROR: the URL of origin is not usable: the port of its authority is not a "
    "number\n"
    "A '/', '?' or '#' in a user name or a password ends the authority early, so what "
    "follows its ':' reads as the port. Take any password out of the URL, and write "
    f"those characters of a user name percent-encoded:  {FIX}"
)
OPTION_REFUSAL = (
    f"ERROR: the URL of origin {Refusal.OPTION.value}\n"
    f"Write it as a URL or a path that does not start with '-':  {FIX}"
)
LOGIN_REFUSAL = (
    f"ERROR: the URL of origin {Refusal.LOGIN.value}\n"
    "git reads an address with no scheme as a host and a path, so a password written "
    "before its '@' is taken for a path on the host that the user name names, or for "
    "part of the login when an '@[' follows. Write it with a scheme and no password:  "
    f"{FIX}"
)
BRACKETS_REFUSAL = (
    f"ERROR: the URL of origin {Refusal.BRACKETS.value}\n"
    "git hands what stands between '[' and ']' of an address with no scheme to ssh as "
    "the host, as it is, so a user name or a password written there is sent as the "
    "login. A host in brackets is an IPv6 literal, which holds no '@'. Write it with a "
    f"scheme and no password:  {FIX}"
)
MESSAGES: dict[Refusal, str] = {
    CREDENTIAL: PASSWORD_REFUSAL,
    UNUSABLE: UNUSABLE_REFUSAL,
    PORT: PORT_REFUSAL,
    OPTION: OPTION_REFUSAL,
    LOGIN: LOGIN_REFUSAL,
    BRACKETS: BRACKETS_REFUSAL,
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
        CREDENTIAL,
    ),
    Case(
        "a password and no user name",
        "https://:{secret}@github.com/owner/repo.git",
        CREDENTIAL,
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
        CREDENTIAL,
    ),
    Case(
        "a password that holds a colon",
        "https://{user}:a:{secret}@github.com/owner/repo.git",
        CREDENTIAL,
    ),
    Case(
        "a password that ends in a colon",
        "https://{user}:{secret}:@github.com/owner/repo.git",
        CREDENTIAL,
    ),
    Case(
        "several at signs in the user-info",
        "https://{user}@x:{secret}@github.com/owner/repo.git",
        CREDENTIAL,
    ),
    Case(
        "a percent-encoded colon in the user name",
        "https://{user}%3A{secret}@github.com/owner/repo.git",
        ACCEPTED,
    ),
    Case(
        "a percent-encoded colon and a password",
        "https://{user}%3Ax:{secret}@github.com/owner/repo.git",
        CREDENTIAL,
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
        CREDENTIAL,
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
        "an http url",
        "http://{user}:{secret}@github.com:8080/owner/repo.git",
        CREDENTIAL,
    ),
    Case(
        "an uppercase scheme",
        "HTTPS://{user}:{secret}@github.com/owner/repo.git",
        CREDENTIAL,
    ),
    Case(
        "an ssh url with a password",
        "ssh://git:{secret}@github.com/owner/repo.git",
        CREDENTIAL,
    ),
    Case(
        "an ssh url with a user name", "ssh://git@github.com/owner/repo.git", ACCEPTED
    ),
    Case(
        "a file url with a password",
        "file://{user}:{secret}@localhost/srv/repo.git",
        CREDENTIAL,
    ),
    Case("a git url", "git://github.com/owner/repo.git", ACCEPTED),
    Case("an scp-like address", "git@github.com:owner/repo.git", ACCEPTED),
    # A `:` before the first `@` of an address with no scheme, and before any `/`, is
    # read by git as the end of a host, so what stands before it is a host and what
    # follows is a path, secret included.
    Case(
        "an scp-like address with a colon in the user",
        "{user}:{secret}@github.com:o/r.git",
        LOGIN,
    ),
    Case(
        "an scp-like address with a password and no user name",
        ":{secret}@github.com:o/r.git",
        LOGIN,
    ),
    Case(
        "an scp-like address with a user name and an empty password",
        "{user}:@github.com:o/r.git",
        LOGIN,
    ),
    Case(
        "an scp-like address with a colon in the user and an ipv6 host",
        "{user}:{secret}@[::1]:o/r.git",
        LOGIN,
    ),
    # git ends the host after the `]` of the first `@[`, so a `:` before that `@[`
    # stays in the login that ssh is given, secret included.
    Case(
        "a colon in a login that comes before an ipv6 host",
        "x@{user}:{secret}@[::1]:o/r.git",
        LOGIN,
    ),
    Case(
        "a colon in the second part of a login before an ipv6 host",
        "x@y:{user}:{secret}@[::1]:o/r.git",
        LOGIN,
    ),
    Case(
        "a colon in the path before an ipv6 host that follows an at sign",
        "git@github.com:owner/a@[b]:c",
        LOGIN,
    ),
    Case(
        "an at sign and a bracket in the path after an ipv6 host",
        "git@[::1]:owner/a@[b]",
        ACCEPTED,
    ),
    Case(
        "a path with a colon before an at sign and a bracket",
        "/srv/{user}:{secret}@[::1]/repo.git",
        ACCEPTED,
    ),
    # git takes what stands between the `[` and the `]` of a host in brackets, as it is,
    # for the host that ssh is started for. The host in brackets is the one that starts
    # the address, or the one after the first `@` that has a `[` right behind it, and
    # whatever stands before that `@`, brackets of its own included, is part of the host
    # that ssh is given. An IPv6 literal holds no `@`, so an `@` between a `[` and the
    # next `]`, wherever the `[` stands, is a login, and ssh takes what stands before
    # the last `@` of it for the user name, secret included.
    Case(
        "a login with a colon inside a host in brackets that follows a user name",
        "x@[{user}:{secret}@h]:o/r.git",
        BRACKETS,
    ),
    Case(
        "a login with a colon inside a host in brackets",
        "[x@{user}:{secret}@h]:o/r.git",
        BRACKETS,
    ),
    Case(
        "a login with a colon inside an ipv6 host in brackets",
        "[x@{user}:{secret}@::1]:o/r.git",
        BRACKETS,
    ),
    Case("a user name and a host in brackets", "[x@y]:o/r.git", BRACKETS),
    Case(
        "a login with a colon inside brackets that follow empty brackets",
        "x[]@[{user}:{secret}@h]:o/r.git",
        BRACKETS,
    ),
    Case(
        "a login with a colon inside brackets that follow a host in brackets",
        "[a]@[{user}:{secret}@h]:o/r.git",
        BRACKETS,
    ),
    # The false positive of the rule: a path on a host that holds an `@` between
    # brackets, which git does not read as a host in brackets.
    Case(
        "a path on a host that holds an at sign between brackets",
        "git@github.com:owner/[a@b]",
        BRACKETS,
    ),
    # What stays accepted: an IPv6 host with or without a user name (`git@[::1]:repo`
    # above and the rows below), an `@` after the brackets, a bracket that is not
    # closed, and a path of this machine, which no host reads.
    Case("an ipv6 host after a user name", "user@[fe80::1]:repo", ACCEPTED),
    Case("an at sign in the path after an ipv6 host", "a@[b]:c@d", ACCEPTED),
    Case("an ipv6 host and no user name", "[::1]:o/r.git", ACCEPTED),
    Case("a path with a bracket that is not closed", "/srv/git/re[po.git", ACCEPTED),
    Case(
        "a path on a host with a bracket that is not closed",
        "git@github.com:dir/re[po.git",
        ACCEPTED,
    ),
    Case(
        "a local path with an at sign between brackets",
        "/srv/[a@b]/repo.git",
        ACCEPTED,
    ),
    Case(
        "a local path with an at sign between brackets and a colon after a slash",
        "/srv/[a@b]:o/r.git",
        ACCEPTED,
    ),
    Case(
        "a local path with an at sign between brackets and no colon",
        "[x@y]",
        ACCEPTED,
    ),
    Case(
        "a path on a host with an at sign after a bracket that is not closed",
        "git@github.com:dir/re[p@o",
        ACCEPTED,
    ),
    Case(
        "an scp-like address with an at sign in its path and no user name",
        "github.com:owner/a@b",
        LOGIN,
    ),
    Case(
        "an scp-like address with an at sign in its path",
        "git@github.com:owner/a@b",
        ACCEPTED,
    ),
    Case("an scp-like address with no at sign", "github.com:owner/repo.git", ACCEPTED),
    Case("an scp-like address with an ipv6 host", "git@[::1]:owner/repo.git", ACCEPTED),
    Case(
        "a relative path with a colon and an at sign after a slash",
        "dir/{user}:{secret}@host:o/r.git",
        ACCEPTED,
    ),
    Case(
        "a dot path with a colon and an at sign",
        "./{user}:{secret}@host/repo",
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
    Case(
        "a password and a query", "https://{user}:{secret}@github.com?t=1", CREDENTIAL
    ),
    Case(
        "a password and a fragment",
        "https://{user}:{secret}@github.com#frag",
        CREDENTIAL,
    ),
    Case(
        "a password and a query that holds an at sign",
        "https://{user}:{secret}@github.com?t=a@evil.example.invalid",
        CREDENTIAL,
    ),
    Case(
        "a password and a fragment that holds an at sign",
        "https://{user}:{secret}@github.com#a@evil.example.invalid",
        CREDENTIAL,
    ),
    # A token can be written in the query string or the fragment of a URL as well as in
    # its user-info, so a message shows an address as its scheme, its host and port, and
    # its path, and nothing after them. What git is given keeps the query string and the
    # fragment (`tests/test_origin_password_shown.py`).
    Case(
        "a token in the query",
        "https://github.com/owner/repo.git?token={secret}",
        ACCEPTED,
    ),
    Case(
        "a token in the fragment",
        "https://github.com/owner/repo.git#{secret}",
        ACCEPTED,
    ),
    Case(
        "a token in the query and in the fragment",
        "ssh://git@github.com/owner/repo.git?t={secret}#{user}",
        ACCEPTED,
    ),
    Case(
        "a user name and a token in the query",
        "https://{user}@github.com:8443/owner/repo.git?token={secret}",
        ACCEPTED,
    ),
    Case(
        "a token in the query of a file url",
        "file:///srv/git/repo.git?token={secret}",
        ACCEPTED,
    ),
    Case(
        "a password and a token in the query",
        "https://{user}:{secret}@github.com/owner/repo.git?token={secret}",
        CREDENTIAL,
    ),
    Case(
        "a port that is not a number and a token in the query",
        "https://github.com:abc/owner/repo.git?token={secret}",
        PORT,
    ),
    # A value that starts with '-' is read by git as an option and not as an address, so
    # it is refused before anything else of it is read, whatever else it holds.
    Case("a leading dash", "-owner/repo.git", OPTION),
    Case("a leading dash in a url", "-https://github.com/owner/repo.git", OPTION),
    Case(
        "an option that runs a command",
        "--upload-pack=touch /srv/{user}",
        OPTION,
    ),
    Case(
        "a leading dash before a password",
        "-https://{user}:{secret}@github.com/owner/repo.git",
        OPTION,
    ),
    Case(
        "a leading dash before an unusable character",
        "-https://github.com/owner/my repo.git",
        OPTION,
    ),
    Case("a dash after the first character", "owner-repo/x.git", ACCEPTED),
    Case("a relative path with a dash", "../my-repo", ACCEPTED),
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
    # Every character outside printable ASCII is refused, whatever a locale or a
    # dictionary of Unicode says of it: the space that no locale of the shell reads as
    # white space, the one that Python reads as white space, a character that prints and
    # is not ASCII, and one that is neither a space nor printable.
    Case(
        "a no-break space in the path",
        "https://github.com/owner/my\u00a0repo.git",
        UNUSABLE,
    ),
    Case(
        "an ideographic space in the path",
        "https://github.com/owner/my\u3000repo.git",
        UNUSABLE,
    ),
    Case(
        "a next line character in the path",
        "https://github.com/owner/my\u0085repo.git",
        UNUSABLE,
    ),
    Case(
        "a zero-width space in the path",
        "https://github.com/owner/my\u200brepo.git",
        UNUSABLE,
    ),
    Case(
        "a letter with an accent in the path",
        "https://github.com/owner/r\u00e9po.git",
        UNUSABLE,
    ),
    Case(
        "a letter with an accent in the host",
        "https://gith\u00fcb.com/owner/repo.git",
        UNUSABLE,
    ),
    Case(
        "a letter with an accent in the user name",
        "https://{user}\u00e9@github.com/owner/repo.git",
        UNUSABLE,
    ),
    Case(
        "a letter with an accent in the query",
        "https://github.com/owner/repo.git?q=\u00e9",
        UNUSABLE,
    ),
    Case(
        "a letter with an accent in the fragment",
        "https://github.com/owner/repo.git#\u00e9",
        UNUSABLE,
    ),
    Case(
        "a letter outside the latin alphabet in the path",
        "https://github.com/owner/\u0440\u0435\u043f\u043e.git",
        UNUSABLE,
    ),
    Case(
        "a character outside the basic plane in the path",
        "https://github.com/owner/repo\U0001f600.git",
        UNUSABLE,
    ),
    Case(
        "a letter with an accent in an scp-like address",
        "git@github.com:owner/r\u00e9po.git",
        UNUSABLE,
    ),
    Case("a letter with an accent in a local path", "/srv/git/r\u00e9po.git", UNUSABLE),
    Case(
        "a letter with an accent before a password",
        "https://{user}:{secret}@github.com/owner/r\u00e9po.git",
        UNUSABLE,
    ),
    Case(
        "a no-break space in the user-info of a password",
        "https://{user}:{secret}\u00a0x@github.com/owner/repo.git",
        UNUSABLE,
    ),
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
        CREDENTIAL,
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
