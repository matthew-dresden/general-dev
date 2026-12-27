"""The rules for one secret entry: the name it has, and the labels that say where its
value lives.

A secret entry names a credential and says where its value is kept, never the value. A
profile's `secrets` hold such entries, and these are the rules the validator holds each
of them to:

- the name, which becomes a shell variable and a `<NAME>.env` file name, matches
  `ENTRY_NAME_GRAMMAR`, so it cannot collide with another name on a case-insensitive
  file system;
- a name that would silently shadow something else at shell startup is reserved. Every
  entry refuses `RESERVED_SECRET_NAMES`: the shell and loader variables and the AWS
  credential variables. A profile also refuses `GITHUB_TOKEN_NAMES`, the two variables
  `gh` reads in place of its own sign-in, which would override the accounts the profile
  signs `gh` in as, so its set is `PROFILE_RESERVED_SECRET_NAMES`;
- the keychain source takes two labels, `service` and `account`, each a non-empty string
  of printable characters without a quote, because a label is written into shell text
  and passed on a command line, where a newline, an escape or a line separator could end
  or hide in the line.

The functions return the problem as text, without the place it was found, so a caller
that lists every problem in a file adds its own prefix.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from re import Pattern
from types import MappingProxyType

ENTRY_NAME_GRAMMAR = "[A-Z][A-Z0-9_]*"
ENTRY_NAME_PATTERN: Pattern[str] = re.compile(ENTRY_NAME_GRAMMAR)

SOURCE_KEYCHAIN = "keychain"
KEYCHAIN_SERVICE_LABEL = "service"
KEYCHAIN_ACCOUNT_LABEL = "account"
KEYCHAIN_LABEL_KEYS = frozenset({KEYCHAIN_SERVICE_LABEL, KEYCHAIN_ACCOUNT_LABEL})

# The three AWS credential variables, keyed by the credential part each carries and
# written once, here. The keys name the part, so no key restates the variable's own
# spelling; a caller reads the variable it exports through its part's key.
AWS_CREDENTIAL_VARIABLES: Mapping[str, str] = MappingProxyType(
    {
        "access-key-id": "AWS_ACCESS_KEY_ID",
        "secret-access-key": "AWS_SECRET_ACCESS_KEY",
        "session-token": "AWS_SESSION_TOKEN",
    }
)
AWS_ENVIRONMENT_VARS = frozenset(AWS_CREDENTIAL_VARIABLES.values())

_SHELL_OR_LOADER = "a shell or loader variable"
_AWS_SESSION = (
    "an AWS credential variable that an exported AWS session sets and every AWS SDK "
    "reads"
)
_GH_SIGN_IN = (
    "a variable gh reads in place of its own sign-in, so it would override the "
    "accounts the profile signs gh in as"
)

# Every name an entry refuses, with the reason. The collision is in the name, whatever
# source produced the value.
RESERVED_SECRET_NAMES: Mapping[str, str] = MappingProxyType(
    {
        "PATH": _SHELL_OR_LOADER,
        "LD_PRELOAD": _SHELL_OR_LOADER,
        "DYLD_INSERT_LIBRARIES": _SHELL_OR_LOADER,
        AWS_CREDENTIAL_VARIABLES["access-key-id"]: _AWS_SESSION,
        AWS_CREDENTIAL_VARIABLES["secret-access-key"]: _AWS_SESSION,
        AWS_CREDENTIAL_VARIABLES["session-token"]: _AWS_SESSION,
    }
)

GITHUB_TOKEN_NAMES: Mapping[str, str] = MappingProxyType(
    {"GH_TOKEN": _GH_SIGN_IN, "GITHUB_TOKEN": _GH_SIGN_IN}
)

PROFILE_RESERVED_SECRET_NAMES: Mapping[str, str] = MappingProxyType(
    {**RESERVED_SECRET_NAMES, **GITHUB_TOKEN_NAMES}
)

# What a label value never holds, besides a character that does not print
# (`label_problem` asks `str.isprintable` as well). A label reaches shell text and argv,
# where a newline would let the rest of its line escape the comment it was written onto
# and a quote would end the quoting around it.
UNSAFE_LABEL_CHARACTERS = frozenset({"\n", "\r", "'", '"'})


def name_problem(
    name: str, *, reserved: Mapping[str, str] = RESERVED_SECRET_NAMES
) -> str | None:
    """Why `name` cannot name a secret, or None when it can.

    `reserved` is the set of names to refuse, each with its reason:
    `RESERVED_SECRET_NAMES` for every entry, `PROFILE_RESERVED_SECRET_NAMES` for a
    profile.
    """
    if ENTRY_NAME_PATTERN.fullmatch(name) is None:
        return (
            f"the name {name!r} must match {ENTRY_NAME_GRAMMAR}: a name becomes both "
            "a shell variable and a <NAME>.env fragment filename, and the store "
            "directory is case-insensitive on macOS, where differently-cased names "
            "would collide as filenames"
        )
    if name in reserved:
        return (
            f"the name {name!r} is reserved, since it is {reserved[name]}, and a "
            "credential with this name would silently shadow the real one at shell "
            "startup; choose a name outside the reserved set"
        )
    return None


def label_problem(key: str, value: object) -> str | None:
    """Why `value` cannot be the `key` label of a secret entry, or None when it can."""
    if not isinstance(value, str) or not value:
        return f"the '{key}' label must be a non-empty string"
    if UNSAFE_LABEL_CHARACTERS.intersection(value) or not value.isprintable():
        return (
            f"the '{key}' label must not contain a quote or a character that does not "
            "print, such as a newline, tab, escape or line separator, since labels are "
            "written into fragment comment text and passed on argv, where such a "
            "character would escape the line the label was written onto and a quote "
            "would end the quoting around it"
        )
    return None
