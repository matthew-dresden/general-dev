"""The Mac half of the git credentials of a container: one credential for each named
account.

A developer can hold more than one account on one git host, for example a personal
GitHub account and a work account that alone can read the work organizations. A profile
names its accounts (`gd_kit.profile`), so this module asks this machine for each by
name:

- `resolve_profile_accounts` asks the machine's helper, with `git credential fill`, for
  each account in turn, the default included, and reads nothing from this machine's own
  `credential.*` settings.
- `render_credentials` is the `~/.git-credentials` document, one percent-encoded line
  per account, in the format git's `store` helper reads.
- `resolve_gh_token` asks `gh auth token` for the token of one account, which a push
  hands to `gh auth login --with-token` inside the container.

What goes where in the container is `profile_push`'s. The username rules of
`~/.config/git/config` are `gd_kit.profile.render_credential_config` of the profile, and
`~/.config/git/config` and not `~/.gitconfig` because the VS Code Dev Containers
extension rewrites `credential.helper` in `/etc/gitconfig` and `~/.gitconfig` every time
a window attaches and leaves `~/.config/git/config` alone.

No secret is placed on an argv, printed, or quoted in an error message. Every runner is
injected (`hostcreds.Runner`), so the module is tested with no git, docker or network.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from urllib.parse import quote

from gd_kit.launch import PROGRAM_NOT_FOUND

from devcontainer_config import hostcreds

GIT_EXECUTABLE = "git"
GH_EXECUTABLE = "gh"

# The variables `gh` reads in place of its own sign-in. `gh auth token` answers with the
# value of one of them whatever account it is asked for, so none reaches it.
_GH_TOKEN_VARIABLES = frozenset(
    {"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"}
)

# The environment every `git credential fill` on this machine runs with: no terminal
# prompt and no Git Credential Manager dialog, so a missing credential fails at once
# instead of waiting on a prompt nobody can answer.
_NO_PROMPT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "false"}

# A bare hostname: no scheme, path, port or user.
_HOSTNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class GitCredsError(Exception):
    """A rule, an account or a container write that failed, named without any secret."""


@dataclass(frozen=True)
class Account:
    """One resolved credential. The secret is kept out of the repr."""

    username: str
    secret: str = field(repr=False)


def _require_host(host: str) -> None:
    if _HOSTNAME.fullmatch(host) is None:
        raise GitCredsError(
            f"{host!r} is not a bare hostname (no scheme, path, port or user)"
        )


def _fill(
    host: str, username: str, runner: hostcreds.Runner, env: Mapping[str, str]
) -> Account:
    done = runner(
        [GIT_EXECUTABLE, "credential", "fill"],
        f"protocol=https\nhost={host}\nusername={username}\n\n",
        env=env,
    )
    remedy = (
        f"Sign {username} in to {host} on this machine (for example run git ls-remote "
        "on one of its private repositories, or gh auth login), then retry."
    )
    if done.returncode != 0:
        raise GitCredsError(
            f"no credential for {username} on {host}: {done.stderr.strip()}. {remedy}"
        )
    fields = dict(
        line.split("=", 1) for line in done.stdout.splitlines() if "=" in line
    )
    answered = fields.get("username", "")
    secret = fields.get("password", "")
    if not answered or not secret:
        raise GitCredsError(
            f"the credential helper gave no complete credential for {username} on "
            f"{host}. {remedy}"
        )
    if answered != username:
        raise GitCredsError(
            f"asked for {username} on {host}, the credential helper answered for "
            f"another account. {remedy}"
        )
    return Account(answered, secret)


def render_credentials(host: str, accounts: Sequence[Account]) -> str:
    """The `~/.git-credentials` document: one percent-encoded URL per account."""
    return "".join(
        (
            f"https://{quote(account.username, safe='')}:"
            f"{quote(account.secret, safe='')}@{host}\n"
        )
        for account in accounts
    )


def resolve_profile_accounts(
    host: str, usernames: Sequence[str], runner: hostcreds.Runner
) -> list[Account]:
    """One credential for each of `usernames`, in order, each asked for by name.

    The default account is one of the names, so the machine's helper is never left to
    choose. Nothing is read from this machine's own `credential.*` settings.
    """
    _require_host(host)
    env = {**os.environ, **_NO_PROMPT_ENV}
    return [_fill(host, username, runner, env) for username in usernames]


def resolve_gh_token(host: str, username: str, runner: hostcreds.Runner) -> str:
    """The token `gh` holds for `username` on `host`, from `gh auth token --user`.

    The command runs without the variables `gh` reads in place of its own sign-in: with
    one of them set, `gh` would answer for every account with the same token. The token
    travels on stdout alone and is never placed in a message.
    """
    _require_host(host)
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in _GH_TOKEN_VARIABLES
    }
    argv = [GH_EXECUTABLE, "auth", "token", "--hostname", host, "--user", username]
    remedy = (
        f"Sign {username} in to {host} on this machine with gh auth login, then retry."
    )
    try:
        done = runner(argv, None, env=env)
    except PROGRAM_NOT_FOUND as error:
        raise GitCredsError(
            f"the gh binary is not on PATH, so the token of {username} on {host} "
            "cannot be read. "
            "Install gh on this machine, then retry."
        ) from error
    if done.returncode != 0:
        raise GitCredsError(
            f"no gh token for {username} on {host}: {done.stderr.strip()}. {remedy}"
        )
    token = done.stdout.strip()
    if not token:
        raise GitCredsError(
            f"gh gave an empty token for {username} on {host}. {remedy}"
        )
    return token
