"""The typed profile: what `load_profile` returns, and the values its fields may take.

A profile names what a container is built with and holds no value, so every field here
is a name, a setting or a pattern a person chose, never a secret. Every class is frozen
and every collection is a tuple, in the order the file declared it, so a profile cannot
change after it was checked and two loads of one file are equal. The loader is what
makes a `Profile` valid; nothing here checks a profile. The one check is `checked_line`,
for a renderer to make of a value before it writes it onto a line, since a `Profile` is
a plain record that anything can build.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

SCHEMA_VERSION = 1

# The oldest release this tool builds a container from, by schema version: the oldest
# `tool_ref` a profile of that schema may name, which is its floor. For schema 1 it is
# the first release whose `.devcontainer` has a `bundles` folder, which every build
# reads. A later schema adds its own entry. The version is written out here and never
# taken from `SCHEMA_VERSION`, so a new version with no entry fails at once on the
# lookup instead of inheriting the floor of the one before it.
TOOL_REF_FLOOR: Mapping[int, str] = MappingProxyType({1: "devcontainer--v2.0.0"})

ENGINE_LOCAL = "local"

# A profile's name is its folder, and `repo` is the one name the profiles repository
# keeps for changes that belong to no profile.
RESERVED_PROFILE_NAMES = frozenset({"repo"})

# What follows a profile's name in the name of the docker volume that holds its Claude
# state. The workspace volume of a profile is named for the profile alone, so a profile
# whose name ended in this would have the Claude volume of another profile for its
# workspace (decision D18). The validator refuses such a name, and the volume's name is
# built from this one constant, so the two cannot drift.
CLAUDE_VOLUME_SUFFIX = "-claude"

CLAUDE_PROVIDERS = (
    "anthropic-oauth",
    "anthropic-api-key",
    "bedrock",
    "zai",
    "openrouter",
)
PROVIDER_BEDROCK = "bedrock"

# The secret each provider that reads a key needs. The OAuth provider signs in
# interactively and Bedrock reads an AWS profile, so neither needs one.
PROVIDER_SECRETS: Mapping[str, str] = MappingProxyType(
    {
        "anthropic-api-key": "ANTHROPIC_API_KEY",
        "zai": "ZAI_API_KEY",
        "openrouter": "OPENROUTER_API_KEY",
    }
)

AWS_OUTPUTS = ("json", "yaml", "yaml-stream", "text", "table")


class RenderError(ValueError):
    """A profile or a template that a renderer cannot turn into text.

    A profile `load_profile` returned never raises it for the profile. It is for what
    only the renderer can know: a template that is not an object, or one that sets a
    value the profile owns, or, for a `Profile` built without the loader, text that
    cannot be written on one line.
    """


def checked_line(
    text: str, field: str, problem_of: Callable[[str], str | None] | None = None
) -> str:
    """`text`, which a renderer is about to write onto a line, when it can be written
    there.

    A newline in a name would end the line it is written on and start another, so a
    `Profile` built by hand could add a `[includeIf]` block or a second `[profile]`
    block of its own, and a quote could close the header a name is written inside. So
    `text` must hold only characters that print, which refuses a control character and
    also a line or paragraph separator and a space that is not a space, and then it must
    pass `problem_of`, the loader's own format rule for what the text is. `field` says
    what the text is, and the error never repeats it.

    Raises:
        RenderError: `text` holds a character that does not print, or `problem_of` names
            a problem with it.
    """
    if not text.isprintable():
        raise RenderError(
            f"cannot write {field}: it has a control character, or another that cannot "
            "be printed, which would end the line it is written on and start another"
        )
    problem = problem_of(text) if problem_of is not None else None
    if problem is not None:
        raise RenderError(f"cannot write {field}: the value {problem}")
    return text


@dataclass(frozen=True)
class Engine:
    """Where the container runs: this machine (`instance` is None) or a named remote
    instance."""

    instance: str | None


@dataclass(frozen=True)
class GitAccount:
    """A GitHub account and the identity its commits carry."""

    username: str
    name: str
    email: str


@dataclass(frozen=True)
class OrgRoute:
    """An organization and the account that reaches it."""

    org: str
    account: str


@dataclass(frozen=True)
class GitHub:
    """The accounts, which one is the default, which account reaches each organization,
    and whether `gh` is signed in as them."""

    accounts: tuple[GitAccount, ...]
    default: str
    orgs: tuple[OrgRoute, ...]
    gh: bool

    def account(self, username: str) -> GitAccount:
        """The account named `username`; a name that is not one of the accounts is a
        KeyError."""
        for account in self.accounts:
            if account.username == username:
                return account
        raise KeyError(username)


@dataclass(frozen=True)
class Secret:
    """The name of a credential and where its value is kept: a keychain item, by its
    optional `service` and `account` labels. The value is never part of a profile."""

    name: str
    source: str
    service: str | None
    account: str | None


@dataclass(frozen=True)
class AwsProfile:
    """One AWS SSO profile written to the container's `~/.aws/config`."""

    name: str
    sso_start_url: str
    sso_region: str
    account_id: str
    account_name: str
    role_name: str
    region: str


@dataclass(frozen=True)
class Aws:
    """The profiles written in the container, their output format, and the names of the
    profiles on the Mac whose sessions are exported into it."""

    profiles: tuple[AwsProfile, ...]
    output: str | None
    export: tuple[str, ...]


@dataclass(frozen=True)
class Bedrock:
    """The Mac's AWS profile Claude signs in with on Bedrock, and the region it
    calls."""

    aws_profile: str
    region: str


@dataclass(frozen=True)
class Claude:
    """Which provider Claude Code uses, and for Bedrock the settings that go with it."""

    provider: str
    bedrock: Bedrock | None


@dataclass(frozen=True)
class Profile:
    """One container's whole configuration, by name.

    `bundles` is the bundles the container gets on top of its core, already resolved:
    the profile's list in canonical order, the default when the file left the key out,
    and empty for the core only. `tool_ref` is the git ref the container's tooling comes
    from, or None when the profile names none. `setup` is the path, within the profile
    folder, of the setup script the push delivers into the container and runs there, or
    None when the profile names none. `extensions` are the VS Code extension ids the
    container adds to the core's and its bundles', empty when the profile declares
    none, and `post_attach_command` is the one command the editor runs at attach after
    the hooks the container definition runs, or None when the profile declares none.
    """

    name: str
    schema: int
    engine: Engine
    github: GitHub
    secrets: tuple[Secret, ...]
    aws: Aws
    claude: Claude
    bundles: tuple[str, ...]
    tool_ref: str | None
    setup: str | None
    extensions: tuple[str, ...]
    post_attach_command: str | None
