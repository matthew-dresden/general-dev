"""What an earlier release left behind, which nothing publishes or reads now.

Before profiles, `make push-secrets` also published the AWS profile map to the store
of each cloud engine: a Parameter Store parameter on EC2, a Key Vault secret on Azure
and a Secret Manager secret on GCP. The map holds AWS account identifiers and SSO start
URLs. The profile build stopped publishing it and stopped fetching it, and nothing
deletes what an earlier release left behind while its instance lives, so `make
push-secrets` removes it (`instance_ops.remove_legacy_entry`).

This is the one tracked file that spells the names of those entries. The repository-wide
scan of superseded interfaces (`tests/test_superseded_references.py`) allows this file,
and no other, to name them, and fails on a second occurrence anywhere else, a test
included: a test that needs a name reads it from `ENTRIES`. A later retired entry joins
the registry the same way, one `LegacyStoreEntry` for the kind of store that held it.

An entry is addressed by exactly its name. `name_under` composes the name from the part
of the store that belongs to one instance, and the removal matches that name whole,
never a part of it, and reads no value, so a neighboring entry that merely contains the
name is never touched.

The registry also holds the private files an earlier release's local setup kept in a
checkout, under `.devcontainer/`, beside the two this release keeps. A profile holds
what both carried, nothing reads them, and their entries are gone from the root
allowlist, so a leftover sits on disk with nothing that names it: `make lint-private`
reads `LEGACY_PRIVATE_FILES` through the CLI and fails naming each file it finds,
with the command that deletes it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from devcontainer_config import instances


@dataclass(frozen=True)
class LegacyStoreEntry:
    """One entry an earlier release published to the store of one engine kind.

    `store` is the store's own name, as a message says it. `name_under` takes the part
    of the store that belongs to one instance (the Parameter Store prefix, the Secret
    Manager prefix, the Key Vault name) and returns the entry's full name there.
    """

    kind: str
    store: str
    name_under: Callable[[str], str]


def _parameter_under(prefix: str) -> str:
    """The parameter beside `shell.env`; `prefix` is `instances.parameter_prefix`, which
    ends in a slash."""
    return f"{prefix}aws-profile-map.json"


def _secret_id_under(prefix: str) -> str:
    """The secret id the gcp secrets compose as `<prefix>-<leaf>`."""
    return f"{prefix}-profile-map"


def _secret_in(vault: str) -> str:
    """The secret name in the vault of one instance, which no other instance shares."""
    del vault
    return "profile-map"


# The entries of the engine kinds that have a store, by kind. An ssh engine has none.
ENTRIES: Mapping[str, LegacyStoreEntry] = MappingProxyType(
    {
        instances.ENGINE_KIND_EC2: LegacyStoreEntry(
            instances.ENGINE_KIND_EC2, "Parameter Store", _parameter_under
        ),
        instances.ENGINE_KIND_AZURE: LegacyStoreEntry(
            instances.ENGINE_KIND_AZURE, "Key Vault", _secret_in
        ),
        instances.ENGINE_KIND_GCP: LegacyStoreEntry(
            instances.ENGINE_KIND_GCP, "Secret Manager", _secret_id_under
        ),
    }
)

# The private files an earlier release kept under `.devcontainer/`, as the paths
# `make lint-private` checks for, relative to the checkout. One held the AWS
# profile map the store entries above carried, and one the host credentials the
# profile holds now.
LEGACY_PRIVATE_FILES: tuple[str, ...] = (
    ".devcontainer/aws-profile-map.json",
    ".devcontainer/hostcreds.map.json",
)
