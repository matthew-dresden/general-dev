"""The git half of a creds push: every account this machine routes a host to, in the container.

A developer can hold more than one account on one git host, for example a personal
GitHub account and a work account that alone can read the work organizations. Git on
this machine tells them apart by username rules, `credential.https://<host>.username`
for the default and `credential.https://<host>/<org>.username` per organization, and
asks its credential helper (Git Credential Manager, the macOS keychain helper, gh) for
the matching account. This module carries that whole arrangement into a container:

- `username_rules` reads the rules this machine holds for the host.
- `resolve_accounts` asks the machine's helper, with `git credential fill`, for the
  host's default account and for every account the rules name, one credential each.
- `seed` writes them into the container in one `docker exec` whose payload rides
  stdin: one line per account in `~/.git-credentials` (the format git's `store` helper
  reads, mode 600), and `credential.helper store` with the same username rules in
  `~/.config/git/config`.

Why `~/.config/git/config` and not `~/.gitconfig`: the VS Code Dev Containers extension
installs its own helper, which forwards each request to this machine's helper while a
window is attached, by running `git config --replace-all credential.helper` in
`/etc/gitconfig` and `~/.gitconfig` every time a window attaches. Anything this module
wrote to `credential.helper` in `~/.gitconfig` would be removed by the next attach.
Git reads `~/.config/git/config` as part of the same global scope, between the system
file and `~/.gitconfig`, so the container ends with the extension's forwarding helper
first and `store` after it. While a window is attached, the forwarding helper answers
and git also hands the answer to `store`, which keeps the file current; once no window
is attached the forwarding helper has nothing to forward to and `store` answers, with
the right account for each organization because the username rules travel with it.

`verify` proves that last case from outside: inside the container, with the extension's
socket variable removed, it asks the store for every account it holds.

No secret is placed on an argv, printed, or quoted in an error message. Every runner is
injected (`hostcreds.Runner`), so the module is tested with no git, docker or network.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from urllib.parse import quote

from devcontainer_config import hostcreds

GIT_EXECUTABLE = "git"
DOCKER_EXECUTABLE = "docker"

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
CREDENTIALS_FILE = ".git-credentials"
CONFIG_FILE = ".config/git/config"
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


def render_config(rules: Sequence[UsernameRule]) -> str:
    """The `~/.config/git/config` document: the store helper and every username rule."""
    lines = ["[credential]", "\thelper = store"]
    for rule in rules:
        lines += [f'[credential "{rule.url}"]', f"\tusername = {rule.username}"]
    return "\n".join(lines) + "\n"


def _container_argv(container: str, user: str, *command: str) -> list[str]:
    return [DOCKER_EXECUTABLE, "exec", "-i", "-u", user, container, *command]


def seed(container: str, user: str, host: str, runner: hostcreds.Runner) -> SeedResult:
    """Resolve every account for `host` here and write them, with the rules, into the container."""
    rules = username_rules(host, runner)
    accounts = resolve_accounts(host, rules, runner)
    for relative, document in (
        (CREDENTIALS_FILE, render_credentials(host, accounts)),
        (CONFIG_FILE, render_config(rules)),
    ):
        done = runner(
            _container_argv(container, user, "sh", "-c", _WRITE_SCRIPT, "write", relative), document
        )
        if done.returncode != 0:
            raise GitCredsError(
                f"writing ~/{relative} into container {container} failed: {done.stderr.strip()}"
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
