"""The Mac half of the git credentials of a container: one credential for each named account.

A developer can hold more than one account on one git host, for example a personal
GitHub account and a work account that alone can read the work organizations. A profile
names its accounts (`gd_kit.profile`), so this module asks this machine for each by name:

- `resolve_profile_accounts` asks the machine's helper, with `git credential fill`, for
  each account in turn, the default included, and reads nothing from this machine's own
  `credential.*` settings.
- `render_credentials` is the `~/.git-credentials` document, one percent-encoded line per
  account, in the format git's `store` helper reads.
- `resolve_gh_token` asks `gh auth token` for the token of one account, which a push
  hands to `gh auth login --with-token` inside the container.

What goes where in the container is `profile_push`'s. The username rules of
`~/.config/git/config` are `gd_kit.profile.render_credential_config` of the profile, and
`~/.config/git/config` and not `~/.gitconfig` because the VS Code Dev Containers extension
rewrites `credential.helper` in `/etc/gitconfig` and `~/.gitconfig` every time a window
attaches and leaves `~/.config/git/config` alone.

The older path, `username_rules`, `resolve_accounts`, `seed` and `verify`, reads the rules
this machine holds for a host and writes only `~/.git-credentials`. It stays until the
commands that call it are replaced by the profile push.

`verify` proves from outside that the store answers with no window attached: inside the
container, with the extension's socket variable removed, it asks the store for every
account it holds.

No secret is placed on an argv, printed, or quoted in an error message. Every runner is
injected (`hostcreds.Runner`), so the module is tested with no git, docker or network.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from urllib.parse import quote

from gd_kit.profile.render_git import CREDENTIALS_PATH

from devcontainer_config import hostcreds

GIT_EXECUTABLE = "git"
GH_EXECUTABLE = "gh"
DOCKER_EXECUTABLE = "docker"

# The variables `gh` reads in place of its own sign-in. `gh auth token` answers with the
# value of one of them whatever account it is asked for, so none reaches it.
_GH_TOKEN_VARIABLES = frozenset(
    {"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"}
)

# The environment every `git credential fill` on this machine runs with: no terminal
# prompt and no Git Credential Manager dialog, so a missing credential fails at once
# instead of waiting on a prompt nobody can answer.
_NO_PROMPT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "false"}

# A bare hostname, the same shape the hostcreds manifest's git `host` label accepts.
_HOSTNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# What a rule may contain to be copied verbatim into a git config file: a URL path of
# unreserved characters, and a username of the characters git hosts allow.
_RULE_PATH = re.compile(r"^(/[A-Za-z0-9._~-]+)*$")
_USERNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# The in-container writer: stdin, all of it, replaces the file named by $1 (relative
# to $HOME) at mode 600, through a temporary file renamed into place so a reader
# never sees half a file.
_WRITE_SCRIPT = (
    "set -e; umask 077; "
    'target="$HOME/$1"; mkdir -p "$(dirname "$target")"; '
    'cat > "$target.tmp"; chmod 600 "$target.tmp"; mv -f "$target.tmp" "$target"'
)
# Prints the username of every line of the container's credentials file, nothing else.
_USERNAMES_SCRIPT = (
    'sed -n "s#^https://\\([^:]*\\):.*#\\1#p" "$HOME/.git-credentials" 2>/dev/null || true'
)


class GitCredsError(Exception):
    """A rule, an account or a container write that failed, named without any secret."""


@dataclass(frozen=True)
class UsernameRule:
    """One `credential.<url>.username` setting: requests under `url` use `username`."""

    url: str
    username: str


@dataclass(frozen=True)
class Account:
    """One resolved credential. The secret is kept out of the repr."""

    username: str
    secret: str = field(repr=False)


@dataclass(frozen=True)
class SeedResult:
    """What `seed` wrote: the accounts, in file order, and how many rules went with them."""

    usernames: tuple[str, ...]
    rule_count: int


def _require_host(host: str) -> None:
    if _HOSTNAME.fullmatch(host) is None:
        raise GitCredsError(f"{host!r} is not a bare hostname (no scheme, path, port or user)")


def username_rules(host: str, runner: hostcreds.Runner) -> list[UsernameRule]:
    """The username rules this machine's git config holds for `host`, in config order."""
    _require_host(host)
    pattern = r"^credential\.https://" + re.escape(host) + r"(/.*)?\.username$"
    done = runner([GIT_EXECUTABLE, "config", "--get-regexp", pattern], None)
    if done.returncode == 1 and not done.stdout:
        return []
    if done.returncode != 0:
        raise GitCredsError(f"reading the username rules for {host} failed: {done.stderr.strip()}")
    rules = []
    prefix = f"credential.https://{host}"
    for line in done.stdout.splitlines():
        key, _, username = line.partition(" ")
        path = key[len(prefix) : -len(".username")] if key.startswith(prefix) else None
        if (
            path is None
            or _RULE_PATH.fullmatch(path) is None
            or _USERNAME.fullmatch(username) is None
        ):
            raise GitCredsError(
                f"the git config rule {key!r} cannot be copied into the container's git config "
                "safely; only a URL path of letters, digits and ._~- and a username of letters, "
                "digits and ._- are copied. Correct the rule on this machine, then retry."
            )
        rules.append(UsernameRule(f"https://{host}{path}", username))
    return rules


def _fill(
    host: str, username: str | None, runner: hostcreds.Runner, env: Mapping[str, str]
) -> Account:
    asked = f"username={username}\n" if username else ""
    done = runner(
        [GIT_EXECUTABLE, "credential", "fill"], f"protocol=https\nhost={host}\n{asked}\n", env=env
    )
    who = username or "the default account"
    remedy = (
        f"Sign {who} in to {host} on this machine (for example run git ls-remote on one of its "
        "private repositories, or gh auth login), then retry."
    )
    if done.returncode != 0:
        raise GitCredsError(f"no credential for {who} on {host}: {done.stderr.strip()}. {remedy}")
    fields = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
    answered = fields.get("username", "")
    secret = fields.get("password", "")
    if not answered or not secret:
        raise GitCredsError(
            f"the credential helper gave no complete credential for {who} on {host}. {remedy}"
        )
    if username is not None and answered != username:
        raise GitCredsError(
            f"asked for {username} on {host}, the credential helper answered for "
            f"another account. {remedy}"
        )
    return Account(answered, secret)


def resolve_accounts(
    host: str, rules: Sequence[UsernameRule], runner: hostcreds.Runner
) -> list[Account]:
    """One credential for the host's default account, then one per account the rules name."""
    _require_host(host)
    env = {**os.environ, **_NO_PROMPT_ENV}
    accounts = [_fill(host, None, runner, env)]
    for rule in rules:
        if rule.username not in {account.username for account in accounts}:
            accounts.append(_fill(host, rule.username, runner, env))
    return accounts


def render_credentials(host: str, accounts: Sequence[Account]) -> str:
    """The `~/.git-credentials` document: one percent-encoded URL per account."""
    return "".join(
        f"https://{quote(account.username, safe='')}:{quote(account.secret, safe='')}@{host}\n"
        for account in accounts
    )


def resolve_profile_accounts(
    host: str, usernames: Sequence[str], runner: hostcreds.Runner
) -> list[Account]:
    """One credential for each of `usernames`, in order, each asked for by name.

    The default account is one of the names, so the machine's helper is never left to choose.
    Nothing is read from this machine's own `credential.*` settings.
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
    env = {name: value for name, value in os.environ.items() if name not in _GH_TOKEN_VARIABLES}
    argv = [GH_EXECUTABLE, "auth", "token", "--hostname", host, "--user", username]
    remedy = f"Sign {username} in to {host} on this machine with gh auth login, then retry."
    try:
        done = runner(argv, None, env=env)
    except FileNotFoundError as error:
        raise GitCredsError(
            f"the gh binary is not on PATH, so the token of {username} on {host} cannot be read. "
            "Install gh on this machine, then retry."
        ) from error
    if done.returncode != 0:
        raise GitCredsError(
            f"no gh token for {username} on {host}: {done.stderr.strip()}. {remedy}"
        )
    token = done.stdout.strip()
    if not token:
        raise GitCredsError(f"gh gave an empty token for {username} on {host}. {remedy}")
    return token


def _container_argv(container: str, user: str, *command: str) -> list[str]:
    return [DOCKER_EXECUTABLE, "exec", "-i", "-u", user, container, *command]


def seed(container: str, user: str, host: str, runner: hostcreds.Runner) -> SeedResult:
    """Resolve every account for `host` here and write them into the container's credentials."""
    rules = username_rules(host, runner)
    accounts = resolve_accounts(host, rules, runner)
    done = runner(
        _container_argv(container, user, "sh", "-c", _WRITE_SCRIPT, "write", CREDENTIALS_PATH),
        render_credentials(host, accounts),
    )
    if done.returncode != 0:
        raise GitCredsError(
            f"writing ~/{CREDENTIALS_PATH} into container {container} failed: {done.stderr.strip()}"
        )
    return SeedResult(tuple(account.username for account in accounts), len(rules))


def verify(container: str, user: str, host: str, runner: hostcreds.Runner) -> tuple[str, ...]:
    """Ask the container's store, with no VS Code socket, for every account it holds."""
    _require_host(host)
    listed = runner(_container_argv(container, user, "sh", "-c", _USERNAMES_SCRIPT), None)
    usernames = tuple(name for name in listed.stdout.splitlines() if name)
    if not usernames:
        raise GitCredsError(f"no account is stored in ~/.git-credentials in container {container}")
    for username in usernames:
        done = runner(
            _container_argv(
                container,
                user,
                "env",
                "-u",
                "REMOTE_CONTAINERS_IPC",
                "GIT_TERMINAL_PROMPT=0",
                GIT_EXECUTABLE,
                "credential",
                "fill",
            ),
            f"protocol=https\nhost={host}\nusername={username}\n\n",
        )
        if done.returncode != 0 or "\npassword=" not in f"\n{done.stdout}":
            raise GitCredsError(
                f"the container's git store does not answer for {username} on {host} without "
                "VS Code attached. Push again: make push-creds"
            )
    return usernames
