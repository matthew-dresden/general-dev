"""What a profile declares as a state, and how a container differs from it, by name only.

`desired_state` reduces a profile to a `State`: the names of its secrets, of the AWS profiles the
Mac exports and of the accounts `gh` and git are signed in as, the account each scope commits as,
the Claude provider, the opencode toggles and the paths of the files a push manages. A `State`
holds no value: no secret, no email address, no URL. The `actual` side of a comparison is a
`State` of the same shape, collected from a container by the unit that reads one.

`diff(desired, actual)` says what a push would add, change and remove, as `Entry` values that carry
a section and a name and nothing else, so a report of a difference never holds a value, and an
entry is the same whichever side it came from. The entries are sorted, so two comparisons of the
same two states return equal differences.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from gd_kit.profile.model import Profile
from gd_kit.profile.render_agents import CLAUDE_SETTINGS_PATH, render_opencode_toggles
from gd_kit.profile.render_aws import AWS_CONFIG_PATH
from gd_kit.profile.render_git import (
    CREDENTIAL_CONFIG_PATH,
    CREDENTIALS_PATH,
    identity_paths,
    routed_accounts,
)

# The scope of the identity a repository gets when no organization rule applies. It is not a name
# GitHub allows for an organization, so no organization can collide with it.
DEFAULT_IDENTITY_SCOPE = "(default)"

# The file `gh` keeps its sign-ins in. A push writes it from the keychain when `github.gh` is true.
GH_HOSTS_PATH = ".config/gh/hosts.yml"

SECTION_SECRETS = "secrets"
SECTION_AWS_EXPORT = "aws.export"
SECTION_GH_ACCOUNTS = "gh.accounts"
SECTION_GIT_ACCOUNTS = "git.accounts"
SECTION_IDENTITY = "identity"
SECTION_CLAUDE = "claude"
SECTION_OPENCODE = "opencode"
SECTION_FILES = "files"

SECTIONS = (
    SECTION_SECRETS,
    SECTION_AWS_EXPORT,
    SECTION_GH_ACCOUNTS,
    SECTION_GIT_ACCOUNTS,
    SECTION_IDENTITY,
    SECTION_CLAUDE,
    SECTION_OPENCODE,
    SECTION_FILES,
)

PROVIDER_ENTRY = "provider"


@dataclass(frozen=True)
class State:
    """Names only: what a container holds, or what a profile says it should."""

    secrets: frozenset[str]
    aws_export: frozenset[str]
    gh_accounts: frozenset[str]
    git_accounts: frozenset[str]
    identity: Mapping[str, str]
    provider: str | None
    opencode: Mapping[str, str]
    files: frozenset[str]


@dataclass(frozen=True)
class Entry:
    """One difference: the section it is in and the name that differs, never a value."""

    section: str
    name: str


@dataclass(frozen=True)
class Diff:
    """What a push would add, change and remove, each sorted by section and name."""

    added: tuple[Entry, ...]
    changed: tuple[Entry, ...]
    removed: tuple[Entry, ...]

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.changed or self.removed)


def desired_state(profile: Profile) -> State:
    """The `State` the profile declares."""
    github = profile.github
    accounts = frozenset(account.username for account in github.accounts)
    files = {CLAUDE_SETTINGS_PATH, CREDENTIALS_PATH, CREDENTIAL_CONFIG_PATH}
    files.update(identity_paths(profile))
    if github.gh:
        files.add(GH_HOSTS_PATH)
    if profile.aws.profiles:
        files.add(AWS_CONFIG_PATH)
    return State(
        secrets=frozenset(secret.name for secret in profile.secrets),
        aws_export=frozenset(profile.aws.export),
        gh_accounts=accounts if github.gh else frozenset(),
        git_accounts=frozenset({github.default, *routed_accounts(profile)}),
        identity=MappingProxyType(
            {
                DEFAULT_IDENTITY_SCOPE: github.default,
                **{route.org: route.account for route in github.orgs},
            }
        ),
        provider=profile.claude.provider,
        opencode=MappingProxyType(render_opencode_toggles(profile)),
        files=frozenset(files),
    )


def diff(desired: State, actual: State) -> Diff:
    """What a push of `desired` would add to, change in and remove from `actual`.

    A name only `desired` holds is added and a name only `actual` holds is removed. A name both
    hold with a different value, which only the account of a scope, the provider and an opencode
    toggle have, is changed. Only names are returned.
    """
    added: list[Entry] = []
    changed: list[Entry] = []
    removed: list[Entry] = []
    for section, wanted, held in (
        (SECTION_SECRETS, desired.secrets, actual.secrets),
        (SECTION_AWS_EXPORT, desired.aws_export, actual.aws_export),
        (SECTION_GH_ACCOUNTS, desired.gh_accounts, actual.gh_accounts),
        (SECTION_GIT_ACCOUNTS, desired.git_accounts, actual.git_accounts),
        (SECTION_FILES, desired.files, actual.files),
    ):
        added += [Entry(section, name) for name in wanted - held]
        removed += [Entry(section, name) for name in held - wanted]
    for section, wanted_map, held_map in (
        (SECTION_IDENTITY, desired.identity, actual.identity),
        (SECTION_OPENCODE, desired.opencode, actual.opencode),
        (SECTION_CLAUDE, _provider(desired), _provider(actual)),
    ):
        added += [Entry(section, name) for name in wanted_map.keys() - held_map.keys()]
        removed += [Entry(section, name) for name in held_map.keys() - wanted_map.keys()]
        changed += [
            Entry(section, name)
            for name in wanted_map.keys() & held_map.keys()
            if wanted_map[name] != held_map[name]
        ]
    return Diff(
        added=_ordered(added),
        changed=_ordered(changed),
        removed=_ordered(removed),
    )


def _provider(state: State) -> Mapping[str, str]:
    """The provider as a one-name mapping, so it is compared as every other value is."""
    return {} if state.provider is None else {PROVIDER_ENTRY: state.provider}


def _ordered(entries: list[Entry]) -> tuple[Entry, ...]:
    return tuple(sorted(entries, key=lambda entry: (entry.section, entry.name)))
