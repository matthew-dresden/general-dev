"""What a profile error may say about the text it found: a name, never a credential.

A profile holds names and no value, and an error that reached a terminal or a CI log
must not become a second place a credential is written. Two rules keep it out, and this
module is where both live:

- an error that is about a value names the field and the rule and does not repeat the
  value;
- an error that names a key or a name a person chose, because a mapping cannot be read
  without its keys, quotes it through `quoted`, which says `<redacted>` for text that
  looks like a credential.

"Looks like a credential" is the decision of `gd_kit.secrets_scan`, the scanner the
repository's own hooks run, and only the detectors of data that must not be written down
are used. The detectors of data a profile legitimately holds, an SSO portal URL, an
account number and an instance id, are left out, since a profile is full of them.
"""

from __future__ import annotations

from gd_kit import secrets_scan

REDACTED = "<redacted>"
_WITHHELD = "the value"


def credential_kind(text: str) -> str | None:
    """What `text` looks like, such as `GitHub token`, if it looks like a credential;
    else None."""
    for detector in secrets_scan.GENERIC_DETECTORS:
        if not detector.printable and detector.find(text) is not None:
            return detector.description
    return None


def quoted(text: str) -> str:
    """`text` quoted for a message, or `<redacted>` when it looks like a credential."""
    return REDACTED if credential_kind(text) is not None else repr(text)


def scrub(problem: str, text: str) -> str:
    """`problem` with the quoted `text` in it replaced by `quoted(text)`, for a name it
    names.

    A shared rule, such as the name grammar, words its message around the text it was
    given. The profile's own errors name the same text through `quoted`, so a
    credential-shaped name is not repeated by the shared wording either.
    """
    return problem.replace(repr(text), quoted(text))


def withhold(problem: str, text: str) -> str:
    """`problem` with the quoted `text` in it replaced by `the value`, for a value it is
    about.

    The place of the value is in the line already, so the line need not say what the
    value was.
    """
    return problem.replace(repr(text), _WITHHELD)
