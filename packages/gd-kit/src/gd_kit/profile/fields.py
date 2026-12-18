"""The format of each value a profile holds as text, each a function from the value to its problem.

A function returns None when the value is well formed and otherwise says what is wrong in a
sentence that names the rule, with no place in it, so the validator puts the place first. The
sentence never repeats the value, which may be a credential pasted into the wrong field, and the
place says which value it is. Every format is a whole-string match: a value with a newline or a
trailing space is not well formed, because a value is written into a line of a configuration file.

The GitHub formats are those of GitHub itself: a user name is letters and digits with single
hyphens between them, and an enterprise managed user's name ends in an underscore and a code, the
whole name at most 39 characters; an organization name is the same without the underscore. The AWS
formats are the ones the AWS CLI and SSO portal produce: a region such as `us-east-1`, a
twelve-digit account id, and an IAM role name of at most 64 characters.
"""

from __future__ import annotations

import re

from gd_kit.profile.model import AWS_OUTPUTS

_GITHUB_MAX_LENGTH = 39
_GITHUB_ORG = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
_GITHUB_USER = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*(?:_[A-Za-z0-9]+)?")

# A plausible address, not a deliverable one: a local part of the characters an address uses, and a
# domain of at least two dot-separated labels ending in a label of two or more letters.
_EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,}"
)
_EMAIL_MAX_LENGTH = 254

_AWS_PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_AWS_REGION = re.compile(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+")
_AWS_ACCOUNT_ID = re.compile(r"[0-9]{12}")
_AWS_ROLE_NAME = re.compile(r"[A-Za-z0-9_+=,.@-]{1,64}")
# An SSO start URL: https, a host, an optional port, and a path of visible ASCII (the portal's own
# URL ends in `/start`, and the one the CLI writes ends in `#/`).
_SSO_START_URL = re.compile(
    r"https://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?(?:/[\x21-\x7e]*)?"
)


def github_username_problem(value: str) -> str | None:
    if len(value) > _GITHUB_MAX_LENGTH or _GITHUB_USER.fullmatch(value) is None:
        return (
            "is not a valid GitHub username; it is letters and digits with single hyphens "
            "between them, and an enterprise managed user may end in an underscore and a code; "
            f"the whole name, code included, is at most {_GITHUB_MAX_LENGTH} characters"
        )
    return None


def github_org_problem(value: str) -> str | None:
    if len(value) > _GITHUB_MAX_LENGTH or _GITHUB_ORG.fullmatch(value) is None:
        return (
            "is not a valid GitHub organization name; it is letters and digits with single "
            f"hyphens between them, at most {_GITHUB_MAX_LENGTH} characters"
        )
    return None


def email_problem(value: str) -> str | None:
    if len(value) > _EMAIL_MAX_LENGTH or _EMAIL.fullmatch(value) is None:
        return "is not a plausible email address, such as name@example.com"
    return None


def single_line_problem(value: str) -> str | None:
    """Why `value` cannot be a name written on one line, or None.

    It must not be blank, must not start or end with a space (git and AWS would trim it and the
    profile would no longer say what is written), and must hold only printable characters.
    """
    if not value.strip():
        return "must not be blank"
    if value != value.strip():
        return "must not start or end with a space"
    if not value.isprintable():
        return "must be one line of printable characters"
    return None


def aws_profile_name_problem(value: str) -> str | None:
    if _AWS_PROFILE_NAME.fullmatch(value) is None:
        return (
            "is not a valid AWS profile name; it starts with a letter or digit and holds only "
            "letters, digits, dots, underscores and hyphens"
        )
    return None


def aws_region_problem(value: str) -> str | None:
    if _AWS_REGION.fullmatch(value) is None:
        return "is not an AWS region name, such as us-east-1"
    return None


def aws_account_id_problem(value: str) -> str | None:
    if _AWS_ACCOUNT_ID.fullmatch(value) is None:
        return "is not an AWS account id, which is exactly 12 digits"
    return None


def aws_role_name_problem(value: str) -> str | None:
    if _AWS_ROLE_NAME.fullmatch(value) is None:
        return "is not an IAM role name; it is 1 to 64 letters, digits and + = , . @ _ -"
    return None


def aws_output_problem(value: object) -> str | None:
    if value not in AWS_OUTPUTS:
        return f"must be one of {', '.join(AWS_OUTPUTS)}"
    return None


def sso_start_url_problem(value: str) -> str | None:
    if _SSO_START_URL.fullmatch(value) is None:
        return (
            "is not an SSO start URL; it starts with https:// and has a host, with no space or "
            "line break"
        )
    return None
