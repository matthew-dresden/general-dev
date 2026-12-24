"""Render a profile's `github` section as git configuration text.

Pure functions from a `Profile` to text: they read nothing and write nothing, and the
same profile gives the same bytes. A caller writes the text where each path says.

Three things come out of the section:

- the credential config, `~/.config/git/config`: the `store` helper and a `username`
  rule for the host and for each organization, so git asks the credential store for the
  account that reaches that organization;
- the identity files: `~/.config/git/profile-identity` holds the default account's
  `[user]` and two `includeIf` blocks for each organization, one per spelling of the
  remote URL, because `hasconfig:remote.*.url:` matches the URL as written and a remote
  may be `https` or `ssh`. Each block includes `~/.config/git/identity-<account>`, a
  file of that account's `[user]`;
- the include stanza: git reads `~/.gitconfig` after `~/.config/git/config` and keeps
  the last value it reads, so a profile identity beats the `user.*` that `~/.gitconfig`
  may hold itself only if its `[include]` is the last thing in `~/.gitconfig`.
  `ensure_identity_include` puts the marker-delimited stanza there, exactly once, and
  leaves every other line as it was.

Every name and value the first two write onto a line is checked first, with the format
rule the loader checks it by. A `Profile` is a plain record that anything can build: a
newline in a name would end its line and start another of the builder's own, a quote in
an organization name would close the header it is written inside, and a slash in an
account name would be written into a path. So a renderer raises `RenderError` for a name
or value that fails, naming the field and not repeating the value.
"""

from __future__ import annotations

from gd_kit.profile import fields
from gd_kit.profile.model import GitAccount, OrgRoute, Profile, checked_line

GITHUB_HOST = "github.com"

CREDENTIALS_PATH = ".git-credentials"
CREDENTIAL_CONFIG_PATH = ".config/git/config"
IDENTITY_PATH = ".config/git/profile-identity"
_ACCOUNT_IDENTITY_PREFIX = ".config/git/identity-"

IDENTITY_BEGIN_MARKER = "# BEGIN profile identity (managed, keep last)"
IDENTITY_END_MARKER = "# END profile identity"
IDENTITY_STANZA = (
    f"{IDENTITY_BEGIN_MARKER}\n[include]\n\tpath = "
    f"~/{IDENTITY_PATH}\n{IDENTITY_END_MARKER}\n"
)

_HTTPS_URL = f"https://{GITHUB_HOST}"
_SSH_URL = f"git@{GITHUB_HOST}:"


class GitConfigError(ValueError):
    """A `~/.gitconfig` whose managed stanza is damaged, so it cannot be replaced
    safely."""


def account_identity_path(username: str) -> str:
    """The home-relative path of the identity file holding `username`'s `[user]`."""
    name = checked_line(username, "an account name", fields.github_username_problem)
    return f"{_ACCOUNT_IDENTITY_PREFIX}{name}"


def render_credential_config(profile: Profile) -> str:
    """The `~/.config/git/config` text: the store helper, then a username rule for each
    route.

    The host rule names the default account and each organization's rule names the
    account that reaches it. The organizations are in name order, so the text does not
    depend on the order a person wrote them in.
    """
    lines = ["[credential]", "\thelper = store"]
    default = checked_line(
        profile.github.default, "the default account", fields.github_username_problem
    )
    rules = [(_HTTPS_URL, default)]
    rules += [
        (f"{_HTTPS_URL}/{route.org}", route.account) for route in _routes(profile)
    ]
    for url, username in rules:
        lines += [f'[credential "{url}"]', f"\tusername = {username}"]
    return "\n".join(lines) + "\n"


def _routes(profile: Profile) -> list[OrgRoute]:
    """The organization routes in name order, each name checked before it is written."""
    for route in profile.github.orgs:
        checked_line(route.org, "an organization name", fields.github_org_problem)
        checked_line(
            route.account,
            "the account an organization routes to",
            fields.github_username_problem,
        )
    return sorted(profile.github.orgs, key=lambda route: route.org)


def routed_accounts(profile: Profile) -> tuple[str, ...]:
    """The accounts an organization routes to, each once, in name order."""
    return tuple(sorted({route.account for route in profile.github.orgs}))


def identity_paths(profile: Profile) -> tuple[str, ...]:
    """The paths `render_identity` writes: the profile identity, then one for each
    account."""
    return (
        IDENTITY_PATH,
        *(account_identity_path(name) for name in routed_accounts(profile)),
    )


def render_identity(profile: Profile) -> dict[str, str]:
    """The identity files, keyed by their path relative to the home folder.

    `.config/git/profile-identity` comes first, then one
    `.config/git/identity-<account>` for each account an organization routes to, in
    account-name order.
    """
    github = profile.github
    lines = _user_section(github.account(github.default))
    for route in _routes(profile):
        for pattern in (f"{_HTTPS_URL}/{route.org}/**", f"{_SSH_URL}{route.org}/**"):
            lines += [
                f'[includeIf "hasconfig:remote.*.url:{pattern}"]',
                f"\tpath = ~/{account_identity_path(route.account)}",
            ]
    files = {IDENTITY_PATH: _text(lines)}
    for username in routed_accounts(profile):
        files[account_identity_path(username)] = _text(
            _user_section(github.account(username))
        )
    return files


def _user_section(account: GitAccount) -> list[str]:
    name = checked_line(
        account.name, "the display name of an account", fields.single_line_problem
    )
    email = checked_line(account.email, "the email of an account", fields.email_problem)
    return ["[user]", f"\tname = {_value(name)}", f"\temail = {_value(email)}"]


def _text(lines: list[str]) -> str:
    return "\n".join(lines) + "\n"


def _value(text: str) -> str:
    """`text` as a git config value that reads back as `text`.

    Git ends an unquoted value at `#` or `;` and trims unquoted space at either end, and
    inside quotes a backslash and a double quote are escapes, so a value with one of
    them is quoted.
    """
    if text != text.strip() or any(character in text for character in '#;"\\'):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return text


def ensure_identity_include(current: str) -> str:
    """`current`, the text of `~/.gitconfig`, with the include stanza last and nowhere
    else.

    Every managed block in `current` is removed, the blank lines left at the end are
    dropped, and the stanza is added after one blank line, so the result holds the
    stanza exactly once and the text before it is `current` as it was. Calling it on its
    own result returns that result.

    Raises:
        GitConfigError: a marker has no partner, or the markers are nested or out of
            order. The stanza is not replaced, because deleting from an unmatched marker
            could remove the user's own settings.
    """
    kept = _without_stanzas(current.splitlines(keepends=True))
    while kept and not kept[-1].strip():
        kept.pop()
    if kept and not kept[-1].endswith("\n"):
        kept[-1] += "\n"
    return "".join(kept) + ("\n" if kept else "") + IDENTITY_STANZA


def _without_stanzas(lines: list[str]) -> list[str]:
    kept: list[str] = []
    opened_at: int | None = None
    for number, line in enumerate(lines, start=1):
        marker = line.strip()
        if marker == IDENTITY_BEGIN_MARKER:
            if opened_at is not None:
                raise _damaged(
                    f"the begin marker on line {number} is inside the one on line "
                    f"{opened_at}"
                )
            opened_at = number
        elif marker == IDENTITY_END_MARKER:
            if opened_at is None:
                raise _damaged(
                    f"the end marker on line {number} has no begin marker before it"
                )
            opened_at = None
        elif opened_at is None:
            kept.append(line)
    if opened_at is not None:
        raise _damaged(
            f"the begin marker on line {opened_at} has no end marker after it"
        )
    return kept


def _damaged(reason: str) -> GitConfigError:
    return GitConfigError(
        f"~/.gitconfig has a damaged profile identity stanza: {reason}. The stanza "
        f"starts with {IDENTITY_BEGIN_MARKER!r} and ends with {IDENTITY_END_MARKER!r}; "
        "repair or remove the marker lines and run it again, and nothing was changed"
    )
