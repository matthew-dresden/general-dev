"""Resolve the `tool_ref` of a profile against origin and export the image configuration
there.

A profile may pin the tooling its container is built from to a git ref
(`docs/profiles.md`). The orchestrator, the Makefile and this package stay the checkout
that is run, and the ref decides one thing: which `.devcontainer/` folder the container
is built from. `resolve` turns the ref into a commit on origin and hands back the folder
that holds that commit's `.devcontainer/`, so a build reads its configuration there and
not from the checkout.

The rules, each of which fails with a message that says what to do, and none of which
falls back to another ref or guesses:

- A release tag is accepted: a tag named `<prefix><major>.<minor>.<patch>`, where the
  prefix is the one of `FLOOR` and the numbers follow the strict form of
  `gd_kit.semver`. A branch moves, a commit is not a release and any other tag is not
  one either, so each is accepted only when `dev` is set, which is `DEV=1` of a make
  target. A ref of 40 or 64 lower-case hexadecimal digits is a commit; any other ref is
  a name that origin must hold as a tag or as a branch, and a name that is both is
  refused as ambiguous. A hexadecimal name that origin does not hold is refused with the
  form a commit is given in, since a short or upper-case id is a typing mistake and not
  a missing tag. A commit must be reached by a branch or a tag of origin.
- The ref must contain the oldest release this tool builds from (`FLOOR`, from the table
  gd-kit keeps for each schema version), and origin must hold that release as a tag,
  since nothing can be judged without it. A release before it has no `bundles` folder,
  which every build reads.
- The export holds the regular files of `.devcontainer/` and nothing else. A symlink, a
  submodule and a path that is not inside that folder are refused.

The cache is the folder `TOOL_CACHE_DIR` names (`docs/environment-files.md`):

- `origin.git` is a bare repository that the commits are fetched into, never this
  checkout;
- `export/<commit>/.devcontainer/` is one complete export of one commit. The commit is
  the key, so a tag that moves resolves to a new commit and a new folder, the old one
  stays, and a name never serves content that is not the commit it names;
- `export/.partial-<commit>/` is an export being written. It is renamed to
  `export/<commit>/` when it is whole, so an entry is complete or absent. A partial
  folder that a crash left is never used: the next export of that commit deletes it and
  starts again.

A build runs what the cache holds as root, so the cache is private to the user who runs
it. A folder this resolve makes is mode 0700 whatever the umask is. The cache folder,
`export/` and `origin.git` are each refused when another user owns them or when their
group or others may write them, and the check is made before anything is fetched into
the cache. One resolve at a time uses a cache: it holds an exclusive lock on `.lock` in
the cache folder from the first write to the last, so two builds that start together
cannot write one partial folder, and the second finds the entry the first made and
verifies it.

An existing entry is verified on every use against the tree of its commit, file by file
(the id of the bytes, the permission bits, no file added and none missing, no link). It
is built as root, so it is checked and not trusted: a difference is an error that names
the file and the folder to delete. An intact entry is not written again, and a tag or a
branch fetches only what the cache lacks, while a commit fetches every branch and tag on
every resolve. Origin is asked on every resolve, which is one `git ls-remote` for a tag
or a branch, so a name is never served from a remembered answer.

The URL of origin may carry a user name and may not carry a password. A URL with a
scheme whose user-info holds a password is refused before anything is made, and the
message names the fix and none of the URL. So is a URL that starts with `-`, which git
would read as an option, a URL that holds a character that is not printable ASCII
(white space and a control character among them), one whose port is not a number, which
is what a password that holds an unencoded `/`, `?` or `#` leaves, an address with
no scheme and a `:` before its first `@` or its first `@[`, which git reads as a host
and a path on it with the password in the path or in the login, and an address with no
scheme that holds an `@` between a `[` and the next `]`, which git hands to ssh
as a host argument with a login in it. The user name is the one part of the user-info
that is left, and it is put in no argument of any process and in no message: git is
given the URL with no user-info, and for an http or https URL the user name is written
to a git config file that names it for that host. The file is one that only this user
can read, in a temporary folder that is removed when the call ends, and git is told the
path of that file. Git asks the credential helpers of the machine for the password of a
user it is told, and without the name no helper is asked. Git sends no login before it
has a password for a user named that way, so a token as the user name fails at
authentication, and a token never belongs in the URL. The user name of any other scheme
is a login the transport needs, so it stays in the URL. A token can also be written in
the query string or the fragment of a URL, so every message shows a URL as its scheme,
its host and port, and its path, and nothing else, while git is given the query string
and the fragment as they were written. The line that git prints when it cannot reach a
host names the URL it was given, so the user name, the query string and the fragment
are taken out of it. Every git call goes through an injected `Runner`, so a case drives
the real git against a bare repository or stands in for one command.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO
from urllib.parse import quote, unquote, urlsplit

from gd_kit import pathlook
from gd_kit.profile.model import SCHEMA_VERSION, TOOL_REF_FLOOR
from gd_kit.runner import CommandError, Runner, run, subprocess_runner
from gd_kit.semver import series_prefix, version_of

KIND_TAG = "tag"
KIND_BRANCH = "branch"
KIND_COMMIT = "commit"

# The oldest release this tool builds from, which no ref may be older than, and the
# prefix of the tags of its series: a tag a profile may pin without DEV=1 is that prefix
# and a strict version.
FLOOR = TOOL_REF_FLOOR[SCHEMA_VERSION]
RELEASE_PREFIX = series_prefix(FLOOR)

# What an export holds, and where the cache keeps what it makes.
CONFIG_FOLDER = ".devcontainer"
REPOSITORY_FOLDER = "origin.git"
EXPORT_FOLDER = "export"
PARTIAL_PREFIX = ".partial-"
LOCK_FILE = ".lock"

# A commit is named by all of its digits; a shorter hexadecimal string is a name like
# any other.
_COMMIT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# A name made of hexadecimal digits only is one a person may have meant as a commit.
_HEXADECIMAL = re.compile(r"[0-9a-fA-F]+")
# A port is digits, or nothing: `host:` names none.
_DIGITS = re.compile(r"[0-9]*")
# How an address with a scheme starts: the scheme as it was written, and the `://` that
# follows it. `rdc_url_scheme` of `container.sh` reads the same text.
_SCHEME_AND_SLASHES = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
_OBJECT_FORMATS = {40: "sha1", 64: "sha256"}
_SHOWN_DIGITS = 12

# git's modes for the entries of a tree that an export refuses, and for the one it makes
# executable. `git ls-tree` reads every other regular file as the plain mode, whatever
# bits the tree holds, so the two permission sets below are every file an export can
# hold.
_SYMLINK_MODE = "120000"
_SUBMODULE_MODE = "160000"
_EXECUTABLE_MODE = "100755"
_EXECUTABLE_PERMISSION = 0o755
_PLAIN_PERMISSION = 0o644

# The schemes whose user name git asks the credential helpers of the machine about. For
# any other the user name is a login that the transport needs, and it stays in the URL.
_CREDENTIAL_SCHEMES = ("http", "https")
_STORE_FILE_MODE = 0o600

# A folder the cache makes is for this user alone; one that its group or others may
# write is not used, because what the cache holds is built as root.
_PRIVATE_FOLDER_MODE = 0o700
_LOCK_FILE_MODE = 0o600
_WRITABLE_BY_OTHERS = stat.S_IWGRP | stat.S_IWOTH

_EXPORT_RULE = (
    "An export holds regular files under .devcontainer/ only, so that no path leads "
    "out of the "
    "folder that is built."
)

# What a message tells a person to run to use a ref that is not a release tag. The
# resolver does not know which command asked it (a build, a rebuild, an up or a reopen),
# so it names the flag.
_DEV_FLAG = "DEV=1"
_DEV_COMMAND = f"the same command with {_DEV_FLAG}"


class ToolRefError(RuntimeError):
    """The ref cannot be resolved or exported. The message says what is wrong and how to
    fix it."""


def _message(first: str, *more: str) -> str:
    return "\n".join((f"ERROR: {first}", *more))


def _shown(ref: str) -> str:
    """`ref` as a message names it: a commit by its first digits, any other ref
    whole."""
    return ref[:_SHOWN_DIGITS] if _COMMIT_ID.fullmatch(ref) else ref


def _first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[0] if lines else "git gave no message"


# ---------------------------------------------------------------------------
# the URL of origin
# ---------------------------------------------------------------------------


# The command that fixes a URL of origin that is refused, which each refusal ends with.
_SET_ORIGIN = "git remote set-url origin https://<host>/<owner>/<repo>.git"

# The command that lists the rules of the git config files that rewrite a URL, and the
# file of each. git applies them to origin, so a password can be in the URL that git
# gives for origin when the URL that is kept for it holds none.
_LIST_REWRITES = r"git config --show-origin --get-regexp '^url\..*\.insteadof$'"

# What a URL of origin that holds a password is told: the problem, the command that
# fixes it, and where a password that the URL kept for origin does not hold can come
# from.
_PASSWORD_REFUSAL = _message(
    "the URL of origin holds a password, so nothing is made",
    "Take the password out of the URL and let this machine's credential helper supply "
    "it:  "
    f"{_SET_ORIGIN}",
    "A url.<base>.insteadOf rule in a git config file can add a password to a URL that "
    f"has none; list the rules and the file of each:  {_LIST_REWRITES}",
)

# What a URL of origin that is not written as ASCII is told, which is also what a
# standard input that is not UTF-8 text is told.
_ASCII_ADVICE = "Write it as ASCII, with percent-encoding for any other byte"

# Every byte of a URL of origin is a printable ASCII character, 0x21 to 0x7E. White
# space, a control character and every character outside ASCII are refused whatever the
# locale says of them, since the shell copy of this rule (`rdc_refuse_origin`) cannot
# tell what Unicode calls white space or non-printable the same way in every locale.
_NOT_PRINTABLE_ASCII = re.compile(r"[^\x21-\x7e]")

# What a URL of origin with a character that is not printable ASCII in it is told.
# Nothing of the URL is shown, since its user name can be a token.
_UNUSABLE_REFUSAL = _message(
    "the URL of origin is not usable: it holds white space, a control character or a "
    "character that is not printable ASCII",
    f"{_ASCII_ADVICE}, on one line with no white space:  {_SET_ORIGIN}",
)

# What a URL of origin that starts with `-` is told: git reads it as an option and not
# as an address, and `--upload-pack=<command>` is an option that runs a command. Nothing
# of the URL is shown, since its user name can be a token.
_OPTION_REFUSAL = _message(
    "the URL of origin is not usable: it starts with '-', which git would read as an "
    "option",
    f"Write it as a URL or a path that does not start with '-':  {_SET_ORIGIN}",
)

# What a URL of origin whose port is not a number is told. A password that holds an
# unencoded '/', '?' or '#' ends the authority there, and what follows the ':' of what
# is left reads as the port.
_PORT_REFUSAL = _message(
    "the URL of origin is not usable: the port of its authority is not a number",
    "A '/', '?' or '#' in a user name or a password ends the authority early, so what "
    "follows its ':' reads as the port. Take any password out of the URL, and write "
    f"those characters of a user name percent-encoded:  {_SET_ORIGIN}",
)

# What an address with no scheme and a ':' before its first '@' or its first '@[' is
# told. git reads such an address as a host and a path on it, and the host ends at the
# first ':' after the ']' of the first '@[', or at the first ':' when there is none, so
# a password that is written before the '@' is read as part of a path on the host that
# the user name names, or as part of the login when an '@[' follows. Nothing of the
# address is shown, since what stands before the '@' can be a token.
_LOGIN_REFUSAL = _message(
    "the URL of origin is not usable: it has no scheme and a ':' before its '@'",
    "git reads an address with no scheme as a host and a path, so a password written "
    "before its '@' is taken for a path on the host that the user name names, or for "
    "part of the login when an '@[' follows. Write it with a scheme and no password:  "
    f"{_SET_ORIGIN}",
)

# What an address with no scheme and an '@' between a '[' and the ']' after it
# is told. git ends a host that starts with '[' after its ']' and hands what stood
# between the brackets to ssh as the host argument, whatever it holds, so a user name or
# a password written there is sent as the login, and a host in brackets is an IPv6
# literal, which holds no '@'. Nothing of the address is shown, since what stands
# between the brackets can be a token.
_BRACKETS_REFUSAL = _message(
    "the URL of origin is not usable: it has no scheme and an '@' between '[' and ']'",
    "git hands what stands between '[' and ']' of an address with no scheme to ssh as "
    "the host, as it is, so a user name or a password written there is sent as the "
    "login. A host in brackets is an IPv6 literal, which holds no '@'. Write it with a "
    f"scheme and no password:  {_SET_ORIGIN}",
)

# What a standard input that is not UTF-8 text is told.
_NOT_UTF8_REFUSAL = _message(
    "the URL of origin is not usable: it is not UTF-8 text",
    f"{_ASCII_ADVICE}:  {_SET_ORIGIN}",
)


@dataclass(frozen=True)
class Remote:
    """Origin's URL split by what may be done with each part of it.

    `url` is what git is given: the address as it was written, with no password, since
    a URL that has one is refused, and with no user name for an http or https URL.
    `display` is what a message says: the scheme, the host and port, and the path of an
    address with a scheme, and an address with no scheme as it is, so it holds no
    user-info, no query string and no fragment, and any of the three can be a token.
    `username_config` is the text of a git config file that names the user of an http or
    https URL that has a user name, or None. `login` is the user name as the URL spelled
    it, or empty: it stays in `url` only for a scheme other than http and https.
    `query` and `fragment` are the text of those two parts of the URL, which git prints
    in its own messages. The four are kept out of the repr so no log shows them.
    """

    url: str
    display: str
    username_config: str | None = field(default=None, repr=False)
    login: str = field(default="", repr=False)
    query: str = field(default="", repr=False)
    fragment: str = field(default="", repr=False)

    def without_login(self, text: str) -> str:
        """`text`, which git printed, with the user name of origin taken out of any URL
        in it.

        git names a user in an address as the URL spelled it, or percent-encoded when it
        asks for the password of a user it was told, so both spellings are taken out.
        """
        for name in dict.fromkeys((self.login, quote(unquote(self.login), safe=""))):
            if name:
                text = text.replace(f"//{name}@", "//")
        return text

    def without_query_and_fragment(self, text: str) -> str:
        """`text`, which git printed, with the query string and the fragment of origin
        taken out of any URL in it.

        git names the URL it was given, query string and fragment included, in the line
        it prints when it cannot reach a host.
        """
        for marker, part in (("?", self.query), ("#", self.fragment)):
            if part:
                text = text.replace(f"{marker}{part}", "")
        return text


def read_origin(stream: TextIO) -> str:
    """The URL of origin that `stream` holds, as one line without the line end that ends
    it.

    A caller writes the URL and one line end, so that is the only text taken off: any
    other white space is part of the URL, and `parse_origin` refuses it.

    Raises:
        ToolRefError: the bytes of the stream are not UTF-8 text. The message holds none
            of them.
    """
    try:
        text = stream.read()
    except UnicodeDecodeError as error:
        raise ToolRefError(_NOT_UTF8_REFUSAL) from error
    return text.removesuffix("\n")


def _port_of(hostport: str) -> str:
    """The port that the host and port of an authority name, which is empty when there
    is none.

    The port is the text after the first `:` of the host, or after the first `:` that
    follows the `]` of a bracketed IPv6 host. `rdc_refuse_port_in_origin` of
    `container.sh` reads it the same way.
    """
    if hostport.startswith("["):
        after = hostport.partition("]")[2]
        return after.removeprefix(":") if after.startswith(":") else ""
    return hostport.partition(":")[2]


def _login_before_the_host(url: str) -> bool:
    """Whether `url` is an address with no scheme whose text before its first `@[`, or
    before its first `@` when it has no `@[`, up to the first `/` of it, holds a `:`.

    git reads an address with no scheme as a host and a path on it, unless a `/` comes
    before its first `:`, which makes it a path of this machine. The host ends at the
    first `:` after the `]` of the first `@[` when the address has one, and at its first
    `:` otherwise. So a `:` before the first `@` ends the host there, and a password
    written as `user:password@` is read as the host `user` and a path that holds the
    password, and a `:` before an `@[` stays in the login that ssh is given.
    `rdc_refuse_login_without_scheme` of `container.sh` reads it the same way.
    """
    if _SCHEME_AND_SLASHES.match(url):
        return False
    anchor = "@[" if "@[" in url else "@"
    if anchor not in url:
        return False
    return ":" in url.partition(anchor)[0].partition("/")[0]


def _login_in_brackets(url: str) -> bool:
    """Whether `url` is an address with no scheme that git reads as a host and a path on
    it, and that holds an `@` between a `[` and the next `]`.

    git reads an address with no scheme as a host and a path unless a `/` comes before
    its first `:`, which makes it a path of this machine, and an address with no `:` is
    one too. A host that starts with `[`, at the start of the address or after the first
    `@` that has a `[` right behind it, ends after its `]`, and what stood between the
    brackets goes to ssh as the host argument, with the brackets off and with whatever
    stood before that `@` in front of it. So `x@[user:password@host]:path` and
    `[x@user:password@host]:path` give ssh the host argument `x@user:password@host`, a
    login that carries the password. A host in brackets is an IPv6 literal, which holds
    no `@`. Every `[` is read, up to the next `]`, wherever it stands, since another
    pair of brackets before the host in brackets, as in `x[]@[user:password@host]:path`,
    changes nothing of what git hands to ssh. A `[` that no `]` follows is a bracket of
    a path. `rdc_refuse_login_in_brackets` of `container.sh` reads it the same way.
    """
    if _SCHEME_AND_SLASHES.match(url):
        return False
    before, colon, _ = url.partition(":")
    if not colon or "/" in before:
        return False
    rest = url
    while "[" in rest:
        inside, closed, rest = rest.partition("[")[2].partition("]")
        if not closed:
            return False
        if "@" in inside:
            return True
    return False


def parse_origin(text: str) -> Remote:
    """The `Remote` that the URL of origin in `text` is.

    `text` is the URL as one line: the line end that the caller read it with is not part
    of it (`read_origin`). A path, an scp-like address and a URL with no user-info are
    used as they are. A user name with no password, or with an empty one, is the login
    of the URL for a scheme other than http and https and stays in it. For http and
    https it is taken out of the URL and given to git in a config file
    (`username_config`), decoded as git decodes it, so that git asks the credential
    helpers of the machine for the password of that user and the name is in no argument.
    What a message says of the URL (`display`) is its scheme, its host and port, and its
    path, so the query string and the fragment are left out of it as the user-info is,
    and an address with no scheme is said as it is, since it has neither.

    The rule that refuses a URL is this function's, and the only one in Python. A
    character that is not printable ASCII (0x21 to 0x7E) is refused anywhere in it,
    before the rest is read, so white space, a control character and a letter with an
    accent are all refused. A URL with a scheme (`scheme://`) is then refused when the
    user-info of its authority holds a password, and when the port of its authority is
    not made of digits. The authority ends at the first `/`, `?` or `#`, the user-info
    is what comes before its last `@`, and the password is the text after the first `:`
    of the user-info, so `user:@host` has none and a percent-encoded `:` separates
    nothing. A password that holds an unencoded `/`, `?` or `#` ends the authority
    there, and what follows the `:` of what is left reads as a port that is not a
    number. An address with no scheme has no password syntax and no port, and is
    refused when a `:` stands before its first `@[`, or before its first `@` when it has
    no `@[` (`_login_before_the_host`), since git reads what stands before that `:` as
    the host and the rest as a path on it, or as part of the login before an `@[`. It is
    refused too when it holds an `@` between a `[` and the next `]`
    (`_login_in_brackets`), since git hands what stands between the brackets to ssh as
    the host, so a user name or a password written there is the login.
    `rdc_refuse_origin` of `container.sh` is the same rule for the shell, and
    `tests/test_origin_password.py` holds both to one table of cases.

    Raises:
        ToolRefError: the text is empty, starts with `-` (which git would read as an
            option), holds a character that is not printable ASCII, is not a URL that
            can be read, holds a password, has a port that is not a number, has no
            scheme and a `:` before its first `@` or `@[`, has no scheme and an `@`
            a `[` and the next `]`, or names an http or https user whose
            name decodes to a control character or to text that is not UTF-8.
    """
    url = text
    if not url:
        raise ToolRefError(
            _message(
                "the URL of origin is empty",
                "This checkout needs an origin remote:  git remote add origin <url>",
            )
        )
    if url.startswith("-"):
        raise ToolRefError(_OPTION_REFUSAL)
    if _NOT_PRINTABLE_ASCII.search(url):
        raise ToolRefError(_UNUSABLE_REFUSAL)
    try:
        parts = urlsplit(url)
    except ValueError as error:
        # The text of urllib's error can quote the address, user-info included, so it is
        # not used.
        raise ToolRefError(
            _message(
                "the URL of origin is not usable: it is not a URL that can be read"
            )
        ) from error
    userinfo, at, host = parts.netloc.rpartition("@")
    user, _, password = userinfo.partition(":")
    if parts.scheme and at and password:
        raise ToolRefError(_PASSWORD_REFUSAL)
    if parts.scheme and not _DIGITS.fullmatch(_port_of(host)):
        raise ToolRefError(_PORT_REFUSAL)
    if _login_before_the_host(url):
        raise ToolRefError(_LOGIN_REFUSAL)
    if _login_in_brackets(url):
        raise ToolRefError(_BRACKETS_REFUSAL)
    opening = _SCHEME_AND_SLASHES.match(url)
    if opening is None:
        return Remote(url, url)
    # The address is cut where its authority ends and put together again from the text
    # of it, so every part that git is given, the query string and the fragment
    # included, is exactly as it was written. Only the user-info is taken out, and the
    # scheme is the lower-case one that git names a helper by.
    after_authority = url[len(opening.group()) + len(parts.netloc) :]
    display = f"{opening.group()}{host}{parts.path}"
    if not at:
        return Remote(url, display, query=parts.query, fragment=parts.fragment)
    if parts.scheme not in _CREDENTIAL_SCHEMES:
        login = f"{user}@{host}" if user else host
        return Remote(
            f"{parts.scheme}://{login}{after_authority}",
            display,
            login=user,
            query=parts.query,
            fragment=parts.fragment,
        )
    return Remote(
        f"{parts.scheme}://{host}{after_authority}",
        display,
        username_config=_username_config(parts.scheme, host, _decoded(user))
        if user
        else None,
        login=user,
        query=parts.query,
        fragment=parts.fragment,
    )


def _decoded(user: str) -> str:
    """The user name of a URL as git reads it: percent-decoded, and fit to be written to
    a file.

    Raises:
        ToolRefError: the name is not UTF-8 text once decoded, or holds a control
            character.
    """
    try:
        name = unquote(user, errors="strict")
    except UnicodeDecodeError as error:
        raise ToolRefError(
            _message(
                "the URL of origin is not usable: its user name is not valid UTF-8"
            )
        ) from error
    if not name.isprintable():
        raise ToolRefError(
            _message(
                "the URL of origin is not usable: its user name holds a control "
                "character"
            )
        )
    return name


# A git config file reads these two characters of a quoted name as the start of an
# escape.
_CONFIG_ESCAPES = str.maketrans({"\\": "\\\\", '"': '\\"'})


def _username_config(scheme: str, host: str, name: str) -> str:
    """The text of a git config file that makes `name` the user git asks the helpers
    about for the hosts `scheme://host` names: git reads `credential.<url>.username`
    when a URL names no user."""
    section, value = (
        f"{scheme}://{host}".translate(_CONFIG_ESCAPES),
        name.translate(_CONFIG_ESCAPES),
    )
    return f'[credential "{section}"]\n\tusername = "{value}"\n'


@contextmanager
def _private_file(name: str, text: str) -> Iterator[Path]:
    """A file called `name` that holds `text`, which this user alone can read, in a
    folder that only this user can enter and that is removed when the block ends,
    however it ended."""
    with tempfile.TemporaryDirectory(prefix="tool-ref-") as folder:
        path = Path(folder) / name
        descriptor = os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _STORE_FILE_MODE
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        yield path


@contextmanager
def _credentials_for(remote: Remote) -> Iterator[tuple[str, ...]]:
    """The `-c` options that name the user of `remote` to git, or none when it names
    none.

    The name is in a private file and the options carry its path alone, so it is in no
    argument of any process git starts. The helpers of the machine stay, since the
    password is theirs to give.
    """
    if remote.username_config is None:
        yield ()
        return
    with _private_file("username.config", remote.username_config) as config:
        yield ("-c", f"include.path={config}")


# ---------------------------------------------------------------------------
# git
# ---------------------------------------------------------------------------


def _git_failure(name: str, done: subprocess.CompletedProcess[str]) -> ToolRefError:
    return ToolRefError(_message(f"git {name} failed: {_first_line(done.stderr)}"))


@dataclass(frozen=True)
class _Entry:
    """One file of the config folder at a commit: its path, the id of its bytes and its
    bits."""

    path: str
    identifier: str
    permission: int


class _Git:
    """The git commands of one resolve, through one runner, failing as a `ToolRefError`.

    A command against origin (`ls-remote`, `fetch`) is given the credential options, if
    any. Every other command runs against the cache's bare repository, named with
    `--git-dir`, so it can never act on the checkout this process was started in.
    """

    def __init__(
        self, runner: Runner, remote: Remote, repository: Path, network: Sequence[str]
    ) -> None:
        self._runner = runner
        self._remote = remote
        self._repository = repository
        self._network = tuple(network)

    def _call(
        self, name: str, argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        """`argv`, which is the git command `name`; a git that cannot run is a named
        failure."""
        try:
            return run(self._runner, argv, stdin)
        except CommandError as error:
            raise ToolRefError(str(error)) from error
        except OSError as error:
            raise ToolRefError(_message(f"cannot run git: {error}")) from error
        except UnicodeDecodeError as error:
            raise ToolRefError(
                _message(
                    f"git {name} printed text that is not valid UTF-8",
                    "A ref or a file name uses bytes that are not UTF-8, which this "
                    "tool does not "
                    "read.",
                )
            ) from error

    def _stored(
        self,
        name: str,
        *args: str,
        allowed: Collection[int] = (0,),
        directory: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """`git <name> <args>` in the cache repository; an exit status not in `allowed`
        fails."""
        where = ["-C", str(directory)] if directory is not None else []
        done = self._call(
            name, ["git", f"--git-dir={self._repository}", *where, name, *args]
        )
        if done.returncode not in allowed:
            raise _git_failure(name, done)
        return done

    def _unreadable(self, done: subprocess.CompletedProcess[str]) -> ToolRefError:
        remote = self._remote
        said = remote.without_query_and_fragment(
            remote.without_login(_first_line(done.stderr))
        )
        return ToolRefError(
            _message(
                f"cannot read origin ({remote.display}): {said}",
                "Check the network and this machine's git credentials for origin.",
            )
        )

    def advertised(self, patterns: Sequence[str]) -> dict[str, str]:
        """The refs of origin that match `patterns`, each by its full name; the id it
        points at.

        `ls-remote` matches a pattern against the end of a name, so a ref that merely
        ends in one is returned too, and the caller reads a name out of the answer and
        not a prefix of it.
        """
        done = self._call(
            "ls-remote",
            ["git", *self._network, "ls-remote", self._remote.url, *patterns],
        )
        if done.returncode != 0:
            raise self._unreadable(done)
        refs: dict[str, str] = {}
        for line in done.stdout.splitlines():
            identifier, _, name = line.partition("\t")
            refs[name] = identifier
        return refs

    def ensure_repository(self, object_format: str) -> None:
        """Make the cache's bare repository, in the object format of origin, if it is
        missing.

        The folder is private to this user, whatever the umask is.

        Raises:
            ToolRefError: the disk refuses to look up the repository, which is a cache
                that cannot be used and not one that has no repository yet, or git
                cannot make it.
        """
        with _using(self._repository.parent):
            present = pathlook.is_file(self._repository / "HEAD")
        if present:
            return
        argv = ["git", "init", "--quiet", "--bare", f"--object-format={object_format}"]
        done = self._call("init", [*argv, str(self._repository)])
        if done.returncode != 0:
            raise _git_failure("init", done)
        # git makes the folder with the mode the umask leaves, and the next resolve
        # refuses a cache folder that its group or others may write.
        with _using(self._repository.parent):
            self._repository.chmod(_PRIVATE_FOLDER_MODE)

    def fetch(self, refspecs: Sequence[str], *, prune: bool = False) -> None:
        """Fetch `refspecs` from origin into the cache repository; `prune` drops what it
        lost."""
        options = ["--quiet", *(["--prune"] if prune else [])]
        done = self._call(
            "fetch",
            [
                "git",
                f"--git-dir={self._repository}",
                *self._network,
                "fetch",
                *options,
                self._remote.url,
                *refspecs,
            ],
        )
        if done.returncode != 0:
            raise self._unreadable(done)

    def has_commit(self, identifier: str) -> bool:
        done = self._stored(
            "rev-parse",
            "--verify",
            "--quiet",
            f"{identifier}^{{commit}}",
            allowed=(0, 1),
        )
        return done.returncode == 0

    def keep(self, commit: str) -> None:
        """Name `commit` by a ref of the cache, so a clean-up of the repository never
        drops it."""
        self._stored("update-ref", f"refs/cache/{commit}", commit)

    def containing(self, commit: str) -> list[str]:
        """The branches and tags that origin holds and that reach `commit`."""
        done = self._stored(
            "for-each-ref",
            "--contains",
            commit,
            "--format=%(refname)",
            "refs/heads",
            "refs/tags",
        )
        return done.stdout.split()

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        done = self._stored(
            "merge-base", "--is-ancestor", ancestor, descendant, allowed=(0, 1)
        )
        return done.returncode == 0

    def tree(self, commit: str) -> list[tuple[str, str, str]]:
        """The `(mode, id, path)` of every file below the config folder at `commit`.

        The pathspec makes git list that folder and nothing else, so a file elsewhere in
        the repository, and a folder whose name only starts like the config folder's, is
        not listed.
        """
        done = self._stored("ls-tree", "-r", "-z", commit, "--", CONFIG_FOLDER)
        entries = []
        for record in done.stdout.split("\0"):
            if record:
                fields, _, path = record.partition("\t")
                mode, _, rest = fields.partition(" ")
                entries.append((mode, rest.rpartition(" ")[2], path))
        return entries

    def unpack(self, identifier: str, directory: Path) -> Path:
        """Write the bytes of the blob `identifier` to a new file in `directory`; its
        path.

        `unpack-file` writes the blob as it is, with no filter and no end-of-line
        conversion, which no text-mode `cat-file` through the runner can promise, and
        names the file it made.
        """
        done = self._stored("unpack-file", identifier, directory=directory)
        return directory / done.stdout.strip()


# ---------------------------------------------------------------------------
# what origin says
# ---------------------------------------------------------------------------


def _peeled(advertised: Mapping[str, str], name: str) -> str | None:
    """The commit that the tag `name` reaches: the peeled id of an annotated tag, else
    its own."""
    return advertised.get(f"{name}^{{}}") or advertised.get(name)


def _not_on_origin(ref: str, remote: Remote) -> ToolRefError:
    if _COMMIT_ID.fullmatch(ref):
        what = (
            "No branch or tag there reaches that commit. Check the id, or push the "
            "branch that "
            "holds it."
        )
        listing = "git ls-remote origin"
    elif _HEXADECIMAL.fullmatch(ref):
        what = (
            "It is neither a tag nor a branch there, and it is not a full commit id: a "
            f"commit is given as {' or '.join(map(str, _OBJECT_FORMATS))} lower-case "
            f"hexadecimal digits, and is built only with {_DEV_FLAG}."
        )
        listing = "git ls-remote origin"
    else:
        what = "It is neither a tag nor a branch there. Check the spelling, or push it."
        listing = "git ls-remote --tags origin"
    return ToolRefError(
        _message(
            f"tool_ref '{_shown(ref)}' is not on origin ({remote.display})",
            what,
            f"List what origin has:  {listing}",
        )
    )


def _needs_dev(ref: str, kind: str) -> ToolRefError:
    if kind == KIND_BRANCH:
        first = f"tool_ref '{ref}' is a branch on origin, and a branch moves"
    else:
        first = (
            f"tool_ref '{_shown(ref)}' is a commit, and only a release tag may be "
            "pinned "
            f"without {_DEV_FLAG}"
        )
    return ToolRefError(
        _message(
            first,
            f"A profile pins a release tag such as {FLOOR}. To build from a branch or "
            f"a commit while developing the tooling:  {_DEV_COMMAND}",
        )
    )


def _not_a_release_tag(ref: str) -> ToolRefError:
    return ToolRefError(
        _message(
            f"tool_ref '{ref}' is a tag on origin, but not a release tag",
            f"A profile pins a release tag, {RELEASE_PREFIX}<major>.<minor>.<patch>, "
            f"such as {FLOOR}. To build from any other tag while developing the "
            f"tooling:  {_DEV_COMMAND}",
        )
    )


def _older_than_the_floor(ref: str) -> ToolRefError:
    return ToolRefError(
        _message(
            f"tool_ref '{_shown(ref)}' is older than {FLOOR}, "
            "the oldest release this tool builds from",
            f"Pin {FLOOR} or a later release.",
        )
    )


def _classify(
    ref: str, advertised: Mapping[str, str], remote: Remote
) -> tuple[str, str]:
    """The kind of `ref` and the commit it names, from what origin advertised."""
    if _COMMIT_ID.fullmatch(ref):
        return KIND_COMMIT, ref
    tag = _peeled(advertised, f"refs/tags/{ref}")
    branch = advertised.get(f"refs/heads/{ref}")
    if tag and branch:
        raise ToolRefError(
            _message(
                f"tool_ref '{ref}' is both a tag and a branch on origin, so it names "
                "two things",
                "A profile cannot say which one it means. Rename or delete one of them "
                "on origin.",
            )
        )
    if tag:
        return KIND_TAG, tag
    if branch:
        return KIND_BRANCH, branch
    raise _not_on_origin(ref, remote)


def _locate(git: _Git, remote: Remote, ref: str, dev: bool) -> tuple[str, str, str]:
    """The kind of `ref`, its commit and the commit of the floor tag, from one ask of
    origin."""
    floor_name = f"refs/tags/{FLOOR}"
    patterns = [floor_name, f"{floor_name}^{{}}"]
    if not _COMMIT_ID.fullmatch(ref):
        patterns += [f"refs/tags/{ref}", f"refs/tags/{ref}^{{}}", f"refs/heads/{ref}"]
    advertised = git.advertised(patterns)
    kind, commit = _classify(ref, advertised, remote)
    if not dev and kind != KIND_TAG:
        raise _needs_dev(ref, kind)
    if not dev and version_of(ref, RELEASE_PREFIX) is None:
        raise _not_a_release_tag(ref)
    floor = _peeled(advertised, floor_name)
    if floor is None:
        raise ToolRefError(
            _message(
                f"origin has no tag {FLOOR}, so tool_ref cannot be checked against it",
                "Fetch tags into origin or use the origin this repository is released "
                "from.",
            )
        )
    return kind, commit, floor


def _fetch(
    git: _Git, remote: Remote, ref: str, kind: str, commit: str, floor: str
) -> None:
    """Have `commit` and `floor` in the cache repository, and `commit` proved to be
    origin's."""
    if kind == KIND_COMMIT:
        # A commit cannot be asked for by name. Every branch and tag is brought in, the
        # ones origin no longer has are dropped, and the commit counts only if one that
        # is left reaches it.
        git.fetch(
            ("+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"), prune=True
        )
        if not git.has_commit(commit) or not git.containing(commit):
            raise _not_on_origin(ref, remote)
    else:
        missing = [
            item for item in dict.fromkeys((commit, floor)) if not git.has_commit(item)
        ]
        if missing:
            git.fetch(missing)
    git.keep(commit)
    git.keep(floor)


# ---------------------------------------------------------------------------
# the cache
# ---------------------------------------------------------------------------


@contextmanager
def _using(cache: Path) -> Iterator[None]:
    """Turn a failure of the file system under the cache folder into a
    `ToolRefError`."""
    try:
        yield
    except OSError as error:
        raise ToolRefError(
            _message(
                f"cannot use the tool cache ({cache}): {error}",
                "Set TOOL_CACHE_DIR to a folder this user can read and write.",
            )
        ) from error


def _blob_id(path: Path, id_length: int) -> str:
    """The id git gives the bytes in `path`: the hash of `blob <size>`, a NUL and the
    bytes."""
    content = path.read_bytes()
    digest = hashlib.new(_OBJECT_FORMATS[id_length], usedforsecurity=False)
    digest.update(b"blob %d\0" % len(content))
    digest.update(content)
    return digest.hexdigest()


def _present(root: Path) -> dict[str, os.stat_result]:
    """Every entry below `root` that is not a folder, by path from `root`; no link is
    followed."""
    found: dict[str, os.stat_result] = {}
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for item in entries:
                status = item.stat(follow_symlinks=False)
                if stat.S_ISDIR(status.st_mode):
                    pending.append(Path(item.path))
                else:
                    found[Path(item.path).relative_to(root).as_posix()] = status
    return found


def _require_private(folder: Path) -> None:
    """Refuse `folder` unless this user owns it and neither its group nor others may
    write it.

    Raises:
        ToolRefError: another user owns the folder, or its group or others can write to
            it.
    """
    status = folder.stat()
    if status.st_uid != os.geteuid():
        raise ToolRefError(
            _message(
                f"the tool cache folder {folder} is owned by another user",
                "A build runs what the cache holds as root, so only the user who runs "
                "the build "
                "may own it.",
                "Set TOOL_CACHE_DIR to a folder this user owns.",
            )
        )
    if status.st_mode & _WRITABLE_BY_OTHERS:
        raise ToolRefError(
            _message(
                f"the tool cache folder {folder} can be written by its group or by "
                f"others (mode {stat.S_IMODE(status.st_mode):04o})",
                "A build runs what the cache holds as root, so only the user who runs "
                "the build "
                "may write it.",
                f"Remove that access:  chmod go-w {shlex.quote(str(folder))}",
            )
        )


def _changed(cache: Path, commit: str, path: str) -> ToolRefError:
    return ToolRefError(
        _message(
            f"the cached export for {commit} was changed ({path})",
            f"Delete {cache / EXPORT_FOLDER / commit} and build again.",
        )
    )


class _Cache:
    """The cache folder: where the repository and the exports are, and how an export is
    made."""

    def __init__(self, root: Path) -> None:
        if not root.is_absolute():
            raise ToolRefError(
                _message(
                    f"the tool cache folder '{root}' is not an absolute path",
                    "Set TOOL_CACHE_DIR to one.",
                )
            )
        if not str(root).isprintable():
            raise ToolRefError(
                _message(
                    "the tool cache folder holds a control character",
                    "Set TOOL_CACHE_DIR to a path without one.",
                )
            )
        self.root = root
        self.repository = root / REPOSITORY_FOLDER
        self._exports = root / EXPORT_FOLDER

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Make the cache folders, check them, and hold the cache's lock until the block
        ends.

        A folder this makes is private to this user whatever the umask is. A folder that
        is there already must be owned by this user and not writable by its group or by
        others. The lock is exclusive and is on a file in the cache folder, so a resolve
        that starts while another is using the cache waits for it; the system drops it
        when this process ends, however it ends.
        """
        with _using(self.root):
            self.root.mkdir(mode=_PRIVATE_FOLDER_MODE, parents=True, exist_ok=True)
            self._exports.mkdir(mode=_PRIVATE_FOLDER_MODE, exist_ok=True)
            for folder in (self.root, self._exports, self.repository):
                # The repository is not made above, and a link into a refused name is
                # not one that is absent: the refusal is the cache's, named here.
                if pathlook.exists(folder):
                    _require_private(folder)
            descriptor = os.open(
                self.root / LOCK_FILE,
                os.O_RDWR | os.O_CREAT | os.O_CLOEXEC,
                _LOCK_FILE_MODE,
            )
        try:
            with _using(self.root):
                fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)

    def entry(self, commit: str) -> Path:
        return self._exports / commit

    def holds(self, commit: str) -> bool:
        """Whether the cache has the entry of `commit`, which `verify` then checks.

        Raises:
            ToolRefError: the disk refuses to look up the entry, so the cache cannot be
                used; an entry that cannot be looked up is not one that is absent.
        """
        with _using(self.root):
            return pathlook.exists(self.entry(commit))

    def verify(self, commit: str, manifest: Sequence[_Entry]) -> None:
        """Check the entry of `commit` against `manifest`; the first file that differs
        is named."""
        entry = self.entry(commit)
        expected = {item.path: item for item in manifest}
        with _using(self.root):
            present = _present(entry)
            for path in sorted(expected.keys() | present.keys()):
                wanted, status = expected.get(path), present.get(path)
                if (
                    wanted is None
                    or status is None
                    or not stat.S_ISREG(status.st_mode)
                    or stat.S_IMODE(status.st_mode) != wanted.permission
                    or _blob_id(entry / path, len(wanted.identifier))
                    != wanted.identifier
                ):
                    raise _changed(self.root, commit, path)

    def export(self, git: _Git, commit: str, manifest: Sequence[_Entry]) -> None:
        """Write the files of `manifest` to a partial folder and rename it to the
        entry's name."""
        partial = self._exports / f"{PARTIAL_PREFIX}{commit}"
        with _using(self.root):
            if pathlook.exists(partial):
                shutil.rmtree(partial)
            partial.mkdir()
            try:
                for item in manifest:
                    target = partial / item.path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    git.unpack(item.identifier, partial).replace(target)
                    target.chmod(item.permission)
                partial.rename(self.entry(commit))
            except BaseException:
                shutil.rmtree(partial, ignore_errors=True)
                raise


def _manifest(git: _Git, ref: str, commit: str) -> list[_Entry]:
    """The files of the config folder at `commit`, each checked to be one an export may
    hold.

    Raises:
        ToolRefError: the folder is missing, or holds a symlink, a submodule or a path
            that is not inside it: the folder itself as a file, or an entry named `.` or
            `..`.
    """

    def refused(reason: str, rule: str = _EXPORT_RULE) -> ToolRefError:
        return ToolRefError(
            _message(f"tool_ref '{_shown(ref)}' cannot be exported: {reason}", rule)
        )

    entries: list[_Entry] = []
    for mode, identifier, path in git.tree(commit):
        parts = path.split("/")
        if mode == _SYMLINK_MODE:
            raise refused(f"{path} is a symlink")
        if mode == _SUBMODULE_MODE:
            raise refused(f"{path} is a submodule")
        if len(parts) < 2 or {".", ".."} & set(parts):
            raise refused(f"{path} is not a path inside {CONFIG_FOLDER}/")
        permission = (
            _EXECUTABLE_PERMISSION if mode == _EXECUTABLE_MODE else _PLAIN_PERMISSION
        )
        entries.append(_Entry(path, identifier, permission))
    if not entries:
        raise refused(
            f"it has no {CONFIG_FOLDER} folder",
            "The build reads its configuration from .devcontainer/, so a ref without "
            "it cannot "
            "be built.",
        )
    return entries


# ---------------------------------------------------------------------------
# the resolution
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Resolution:
    """What a ref came to: its kind, its commit and the folder that holds the export of
    it.

    `config_root` holds `.devcontainer/`, so a build that reads the configuration from
    it reads `<config_root>/.devcontainer/devcontainer.json`.
    """

    ref: str
    kind: str
    commit: str
    config_root: Path

    def keys(self) -> tuple[tuple[str, str], ...]:
        return (
            ("TOOL_REF", self.ref),
            ("TOOL_KIND", self.kind),
            ("TOOL_COMMIT", self.commit),
            ("TOOL_CONFIG_ROOT", str(self.config_root)),
        )


def render(resolution: Resolution) -> str:
    """The `KEY=VALUE` lines of `resolution`, one per line, each ended by a newline."""
    return "".join(f"{key}={value}\n" for key, value in resolution.keys())


def resolve(
    ref: str,
    *,
    origin: str,
    cache_dir: Path,
    dev: bool = False,
    runner: Runner = subprocess_runner,
) -> Resolution:
    """Resolve `ref` against the origin at `origin` and export its config folder into
    the cache.

    `origin` is the URL as `git remote get-url origin` prints it, as one line with no
    line end (`read_origin`), and `cache_dir` is the absolute folder `TOOL_CACHE_DIR`
    names. `dev` allows a branch or a commit.

    Raises:
        ToolRefError: for every refusal in the module docstring, an origin that cannot
            be read, a cache that cannot be used or was changed, and a git that cannot
            run.
    """
    if not ref:
        raise ToolRefError(
            _message(
                "tool_ref is empty",
                "A profile that sets no tool_ref builds from this checkout and has "
                "nothing to "
                "resolve.",
            )
        )
    remote = parse_origin(origin)
    cache = _Cache(cache_dir)
    if _COMMIT_ID.fullmatch(ref) and not dev:
        raise _needs_dev(ref, KIND_COMMIT)
    with _credentials_for(remote) as network:
        git = _Git(runner, remote, cache.repository, network)
        kind, commit, floor = _locate(git, remote, ref, dev)
        with cache.locked():
            git.ensure_repository(_OBJECT_FORMATS[len(floor)])
            _fetch(git, remote, ref, kind, commit, floor)
            if not git.is_ancestor(floor, commit):
                raise _older_than_the_floor(ref)
            manifest = _manifest(git, ref, commit)
            if cache.holds(commit):
                cache.verify(commit, manifest)
            else:
                cache.export(git, commit, manifest)
    return Resolution(ref, kind, commit, cache.entry(commit))
