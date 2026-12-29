"""The registry of the store entries earlier releases published.

`devcontainer_config.legacy` is the one tracked module that spells the names of the
entries nothing publishes or reads any more. This file does not spell them: it reads
each name from the registry, and proves what the removal relies on, that a legacy name
is never a name the current publish writes, so no removal can reach a live entry.

The registry is imported inside a function, after `_legacy` has asserted that the module
exists, so a module that is missing fails the test on that assertion and not on an
import error.
"""

from __future__ import annotations

import importlib
import importlib.util
import re
from types import ModuleType

import pytest
from devcontainer_config import certs, instances

# A Key Vault secret name holds alphanumerics and dashes only, the vault's own rule.
_KEY_VAULT_SECRET_NAME = re.compile(r"[A-Za-z0-9-]+")

# What each kind's store scopes an instance by, as the removal addresses it.
_EC2_PREFIX = instances.parameter_prefix("scope-check")
_GCP_PREFIX = "scope-check"
_VAULT = "scope-check-vault"


def _legacy() -> ModuleType:
    assert importlib.util.find_spec("devcontainer_config.legacy") is not None, (
        "devcontainer_config.legacy does not exist: the registry of legacy store "
        "entries has no home"
    )
    return importlib.import_module("devcontainer_config.legacy")


def _scope_of(kind: str) -> str:
    return {
        instances.ENGINE_KIND_EC2: _EC2_PREFIX,
        instances.ENGINE_KIND_GCP: _GCP_PREFIX,
        instances.ENGINE_KIND_AZURE: _VAULT,
    }[kind]


def _names_the_current_publish_writes(kind: str) -> set[str]:
    """Every name the publish of `kind` writes today, composed by the code that writes
    it. The EC2 and azure kinds write nothing beside the TLS material: their
    containers are seeded the payload at build time, so their shell.env store
    entries are retired."""
    if kind == instances.ENGINE_KIND_EC2:
        tls = certs.publication_set("scope-check")
        return {entry.parameter_path for entry in tls} | {f"{_EC2_PREFIX}shell.env"}
    if kind == instances.ENGINE_KIND_AZURE:
        return set(certs.AZURE_PUBLISHABLE.values())
    return set(certs.gcp_instance_secret_ids(_GCP_PREFIX))


def test_the_registry_has_an_entry_for_each_kind_with_a_store_and_none_for_ssh() -> (
    None
):
    entries = _legacy().ENTRIES

    assert set(entries) == {
        instances.ENGINE_KIND_EC2,
        instances.ENGINE_KIND_AZURE,
        instances.ENGINE_KIND_GCP,
    }
    assert instances.ENGINE_KIND_SSH not in entries
    for kind, entry in entries.items():
        assert entry.kind == kind
        assert entry.store.strip(), f"the {kind} entry names no store"


def test_the_ec2_entry_sits_under_the_instance_parameter_prefix() -> None:
    entry = _legacy().ENTRIES[instances.ENGINE_KIND_EC2]

    name = entry.name_under(_EC2_PREFIX)

    leaf = name.removeprefix(_EC2_PREFIX)
    assert leaf and leaf != name, "the name sits under the prefix"
    assert "/" not in leaf, "one parameter, directly under the prefix"


def test_the_gcp_entry_is_a_secret_id_under_the_instance_prefix() -> None:
    entry = _legacy().ENTRIES[instances.ENGINE_KIND_GCP]

    name = entry.name_under(_GCP_PREFIX)

    assert name.startswith(f"{_GCP_PREFIX}-")
    assert name != f"{_GCP_PREFIX}-"
    assert re.fullmatch(r"[A-Za-z0-9_-]+", name), "a Secret Manager id's own alphabet"


def test_the_azure_entry_is_one_secret_name_whichever_vault_holds_it() -> None:
    entry = _legacy().ENTRIES[instances.ENGINE_KIND_AZURE]

    name = entry.name_under(_VAULT)

    assert name == entry.name_under("another-vault")
    assert _KEY_VAULT_SECRET_NAME.fullmatch(name), "a Key Vault secret name's alphabet"


@pytest.mark.parametrize(
    "kind",
    [
        instances.ENGINE_KIND_EC2,
        instances.ENGINE_KIND_AZURE,
        instances.ENGINE_KIND_GCP,
    ],
)
def test_a_legacy_name_is_never_a_name_the_current_publish_writes(kind: str) -> None:
    name = _legacy().ENTRIES[kind].name_under(_scope_of(kind))

    written = _names_the_current_publish_writes(kind)

    assert written, f"the {kind} publish writes nothing, so this proves nothing"
    assert name not in written, f"the {kind} removal would reach a live entry: {name}"


@pytest.mark.parametrize(
    ("kind", "other_scope"),
    [
        (instances.ENGINE_KIND_EC2, instances.parameter_prefix("another-instance")),
        (instances.ENGINE_KIND_GCP, "another-instance"),
    ],
)
def test_two_instances_in_one_store_never_share_a_legacy_name(
    kind: str, other_scope: str
) -> None:
    entry = _legacy().ENTRIES[kind]

    assert entry.name_under(_scope_of(kind)) != entry.name_under(other_scope)
