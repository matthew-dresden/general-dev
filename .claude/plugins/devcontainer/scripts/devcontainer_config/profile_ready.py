"""Whether what a profile names is there on this machine.

`make profile-validate PROFILE=<name>` reports it. A push resolves every value on this machine
(`profile_push`) and stops at the first it cannot answer for. Readiness asks the same questions
first, all of them, and lists each one that fails with the command that fixes it, so a developer
repairs a machine in one pass and does not find the next missing item one failed push at a time:

- each keychain secret the profile declares has its item in the keychain;
- the git credential helper answers for each account that gets a credential;
- `gh` is signed in as each account, when the profile signs `gh` in;
- `aws` has a session for the profile it exports.

The profile is checked by the same functions the push resolves with, `gitcreds` and `hostcreds`, so
an item is ready exactly when a push would resolve it. The one difference is the keychain, where a
push reads the value and a check only asks whether the item is there, with
`hostcreds.keychain_exists_argv`, which leaves out `-w`. An answer that holds a value, a token, a
password or a session, is read in memory to see that it came and dropped, and nothing of it is
printed: a line names the item and what is wrong with it, and a message the helpers raise is never
repeated, since it may quote a command's output.

Every command runs through one injected `hostcreds.Runner`, so the suites fake it and no test
reaches a real keychain, credential helper, `gh` or `aws`. A command that is not installed stops
the check with a message that names it, because what it would have reported is unknown and a list
of missing items that leaves it out would be wrong.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from gd_kit.profile.model import Profile
from gd_kit.profile.render_git import GITHUB_HOST

from devcontainer_config import gitcreds, hostcreds, repo
from devcontainer_config.profile_checks import (
    aws_export_item,
    gh_sign_in_item,
    git_store_item,
    git_usernames,
    secret_item,
)

# How a profile's gh sign-in and git credential are repaired. `gh auth login` stores the token
# `gh` answers with, and the git credential helper stores the one `git credential fill` answers
# with, so one sign-in repairs both.
_LOGIN = "gh auth login --hostname {host}"


class ReadinessError(RuntimeError):
    """A readiness check that cannot be made. The message says what is wrong and how to fix it."""


@dataclass(frozen=True)
class Missing:
    """One item this machine lacks: its name, what is wrong, and the command that fixes it."""

    item: str
    problem: str
    fix: str

    @property
    def line(self) -> str:
        return f"MISSING {self.item}: {self.problem}. Fix: {self.fix}"


@dataclass(frozen=True)
class Readiness:
    """What the check found: the items that are there, and every item that is not."""

    ready: tuple[str, ...]
    missing: tuple[Missing, ...]

    @property
    def ok(self) -> bool:
        return not self.missing

    def ready_lines(self) -> tuple[str, ...]:
        return tuple(f"READY {item}" for item in self.ready)

    def missing_lines(self) -> tuple[str, ...]:
        return tuple(missing.line for missing in self.missing)


@dataclass(frozen=True)
class Probe:
    """One question put to this machine: the item it is about, its fix, and how to ask.

    `ask` runs the question through the runner it is given and returns what is wrong, or None
    when the item is there. What it returns names the item and never holds a value.
    """

    item: str
    fix: str
    ask: Callable[[hostcreds.Runner], str | None]


def _keychain_probe(spec: hostcreds.CredentialSpec, profile: str) -> Probe:
    service = spec.labels[hostcreds.KEYCHAIN_SERVICE_LABEL]
    account = spec.labels.get(hostcreds.KEYCHAIN_ACCOUNT_LABEL)
    where = f'service "{service}"'
    if account is not None:
        where += f', account "{account}"'

    def ask(runner: hostcreds.Runner) -> str | None:
        done = runner(hostcreds.keychain_exists_argv(spec), None)
        return None if done.returncode == 0 else f"the keychain holds no item with {where}"

    return Probe(secret_item(spec.name), f"make creds-init PROFILE={profile}", ask)


def _git_probe(host: str, username: str) -> Probe:
    def ask(runner: hostcreds.Runner) -> str | None:
        try:
            gitcreds.resolve_profile_accounts(host, [username], runner)
        except gitcreds.GitCredsError:
            return f"the git credential helper of this machine has no credential on {host}"
        return None

    fix = f"{_LOGIN.format(host=host)}, signing in as {username}"
    return Probe(git_store_item(username), fix, ask)


def _gh_probe(host: str, username: str) -> Probe:
    def ask(runner: hostcreds.Runner) -> str | None:
        try:
            gitcreds.resolve_gh_token(host, username, runner)
        except gitcreds.GitCredsError:
            return f"gh is not signed in on {host}"
        return None

    fix = f"{_LOGIN.format(host=host)}, signing in as {username}"
    return Probe(gh_sign_in_item(username), fix, ask)


def _aws_probe(spec: hostcreds.CredentialSpec) -> Probe:
    profile = spec.labels[hostcreds.AWS_PROFILE_LABEL]

    def ask(runner: hostcreds.Runner) -> str | None:
        try:
            hostcreds.resolve(spec, runner)
        except hostcreds.HostCredsError:
            return "aws has no valid session for the profile"
        return None

    return Probe(aws_export_item(profile), f"aws sso login --profile {profile}", ask)


def probes(profile: Profile) -> tuple[Probe, ...]:
    """Every question the profile asks of this machine, in the order a push resolves them.

    Raises:
        hostcreds.HostCredsError: the profile's secrets cannot be read as credentials.
    """
    specs = hostcreds.specs_from_profile(profile, repo.PROJECT_NAME)
    asked = [
        _keychain_probe(spec, profile.name)
        for spec in specs
        if spec.source == hostcreds.SOURCE_KEYCHAIN
    ]
    asked += [_git_probe(GITHUB_HOST, username) for username in git_usernames(profile)]
    if profile.github.gh:
        asked += [_gh_probe(GITHUB_HOST, account.username) for account in profile.github.accounts]
    asked += [_aws_probe(spec) for spec in specs if spec.source == hostcreds.SOURCE_AWS_EXPORT]
    return tuple(asked)


def _installed(runner: hostcreds.Runner) -> hostcreds.Runner:
    """`runner`, with a command that is not installed turned into the one named failure.

    The helpers behind a probe each turn a missing command into their own message, and a probe
    would report it as a missing item with a fix that cannot work until the command is installed.
    """

    def run(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        try:
            return runner(argv, stdin) if env is None else runner(argv, stdin, env=env)
        except FileNotFoundError as error:
            raise ReadinessError(
                f"ERROR: the command {argv[0]!r} is not on PATH, so this machine cannot be asked "
                "what the profile names\nInstall it, then run the check again."
            ) from error

    return run


def check(profile: Profile, runner: hostcreds.Runner) -> Readiness:
    """Ask this machine every question the profile puts, and report every item that is missing.

    Raises:
        ReadinessError: a command the check needs is not installed.
        hostcreds.HostCredsError: the profile's secrets cannot be read as credentials.
    """
    run = _installed(runner)
    ready: list[str] = []
    missing: list[Missing] = []
    for probe in probes(profile):
        problem = probe.ask(run)
        if problem is None:
            ready.append(probe.item)
        else:
            missing.append(Missing(probe.item, problem, probe.fix))
    return Readiness(tuple(ready), tuple(missing))
