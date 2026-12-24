"""Stand-ins for the `aws`, `az` and `gcloud` CLIs, as far as the removal of a legacy
store entry reaches them, and the instance records the removal reads.

Each stand-in is a `Runner` of `devcontainer_config.instance_ops`: it never spawns a
process, keeps the store it stands for in memory, and records every argv it is handed.
It answers only the commands the removal is allowed to issue, in exactly the shape the
removal issues them, and fails the test on any other (a listing of the whole store, a
read of a value, a purge, a call that names another entry), so a second run sees what
the first one left, and a call that reaches further than the one entry cannot pass
unseen. A failure the real CLI reports is a stderr text a test sets, which the stand-in
answers to every call.

Nothing here names a legacy entry: the tests read the names from
`devcontainer_config.legacy` and seed each store with them, and with look-alikes made
from them.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from devcontainer_config import instances

# What the real CLIs answer, as far as the removal tells the answers apart.
AWS_PARAMETER_NOT_FOUND = (
    "An error occurred (ParameterNotFound) when calling the DeleteParameter operation: "
)
AWS_ACCESS_DENIED = (
    "An error occurred (AccessDeniedException) when calling the DeleteParameter "
    "operation: User is not authorized to perform: ssm:DeleteParameter"
)
AWS_THROTTLED = (
    "An error occurred (ThrottlingException) when calling the DeleteParameter "
    "operation (reached max retries: 2): Rate exceeded"
)
AWS_NO_CREDENTIALS = (
    'Unable to locate credentials. You can configure credentials by running "aws '
    'configure".'
)
AWS_UNKNOWN_PROFILE = "The config profile ({profile}) could not be found"
# The flags `aws ssm delete-parameter` is called with: the parameter and the region
# always, and the profile the call is made as.
AWS_DELETE_FLAGS = frozenset({"--name", "--region", "--profile"})
# The variables the CLI reads to pick an account, which a test sets or clears itself.
AWS_ACCOUNT_VARIABLES = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
)
AZ_SECRET_NOT_FOUND = (
    "(SecretNotFound) A secret with (name/id) {name} was not found in this key vault. "
    "If you recently deleted this secret you may be able to recover it using the "
    "correct recovery command."
)
# Failures whose text holds a word that reads like an absent entry: an HTTP status, the
# words themselves, an error code that ends in them. None of them says that the entry is
# not there, and none may be read as if it did.
AWS_FAILURE_QUOTING_A_404 = (
    "An error occurred (InternalFailure) when calling the DeleteParameter operation: "
    "the gateway answered HTTP 404 for the request"
)
AWS_FAILURE_QUOTING_NOT_FOUND = (
    "An error occurred (ServiceUnavailable) when calling the DeleteParameter "
    "operation: the endpoint was not found in the route table"
)
AWS_FAILURE_WITH_A_NOTFOUND_CODE = (
    "An error occurred (EndpointNotFound) when calling the DeleteParameter "
    "operation: no endpoint answered"
)
AZ_FAILURE_QUOTING_A_404 = (
    "ERROR: (BadGateway) the gateway answered HTTP 404 for the request"
)
AZ_FAILURE_QUOTING_NOT_FOUND = (
    "ERROR: (ServiceUnavailable) the endpoint was not found in the route table"
)
AZ_FAILURE_WITH_A_NOTFOUND_CODE = (
    "ERROR: (EndpointNotFound) no endpoint answered the request"
)
AZ_FORBIDDEN = (
    "(Forbidden) Caller is not authorized to perform action on resource.\n"
    "Action: 'Microsoft.KeyVault/vaults/secrets/readMetadata/action'"
)
AZ_NOT_LOGGED_IN = "ERROR: Please run 'az login' to setup account."
GCP_NOT_FOUND = (
    "ERROR: (gcloud.secrets.delete) NOT_FOUND: Secret "
    "[projects/{number}/secrets/{name}] not found."
)
# A permission failure whose text holds `404`, as a project id can: a failure must
# never be read as an absent secret because of digits in a name.
GCP_PERMISSION_DENIED = (
    "ERROR: (gcloud.secrets.delete) PERMISSION_DENIED: Permission "
    "'secretmanager.secrets.delete' denied for resource "
    "'projects/project-4040/secrets/{name}' (or it may not exist)."
)

# The JMESPath filter the Key Vault listing is asked with: the secrets whose name is
# exactly the one given, as names.
_AZ_NAME_FILTER = re.compile(r"\[\?name=='([^']+)'\]\.name")


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


def _err(stderr: str, returncode: int = 1) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout="", stderr=stderr
    )


class _RecordingCli:
    """What the three stand-ins share: the argv log, and a failure to answer with."""

    executable = ""

    def __init__(self, *, failing_with: str | None = None) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.failing_with = failing_with

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(tuple(argv))
        assert argv[0] == self.executable, f"unexpected command: {tuple(argv)!r}"
        assert stdin is None, "no document rides stdin"
        if self.failing_with is not None:
            return _err(self.failing_with)
        return self.answer(list(argv))

    def answer(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise NotImplementedError


class FakeAws(_RecordingCli):
    """Parameter Store, as far as `aws ssm delete-parameter` shows it, and the account
    the call reaches.

    `profile` names the one profile whose account holds `parameters`. The call reaches
    an account the way the real CLI picks one: an explicit `--profile` wins over
    everything; without it, access keys in the environment are another account's, whose
    store here is empty; and otherwise `AWS_PROFILE` names the profile. A profile that
    is not the one named, and no credentials at all, are the errors the CLI prints.
    """

    executable = "aws"

    def __init__(
        self,
        parameters: set[str],
        *,
        profile: str | None = None,
        failing_with: str | None = None,
    ) -> None:
        super().__init__(failing_with=failing_with)
        self.parameters = set(parameters)
        self.profile = profile
        self.regions: list[str] = []
        self.profiles: list[str | None] = []

    def _account(
        self, profile: str | None
    ) -> set[str] | subprocess.CompletedProcess[str]:
        """The parameters of the account the call reaches, or the error it gets."""
        if profile is None and os.environ.get("AWS_ACCESS_KEY_ID"):
            return set()
        named = profile if profile is not None else os.environ.get("AWS_PROFILE")
        if not named:
            return _err(AWS_NO_CREDENTIALS, returncode=253)
        if named != self.profile:
            return _err(AWS_UNKNOWN_PROFILE.format(profile=named), returncode=255)
        return self.parameters

    def answer(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        assert argv[:3] == ["aws", "ssm", "delete-parameter"], (
            f"the removal may only delete one parameter: {tuple(argv)!r}"
        )
        options = argv[3:]
        flags = dict(zip(options[::2], options[1::2], strict=True))
        assert {"--name", "--region"} <= flags.keys() <= AWS_DELETE_FLAGS, (
            f"unexpected arguments: {tuple(argv)!r}"
        )
        self.regions.append(flags["--region"])
        self.profiles.append(flags.get("--profile"))
        account = self._account(flags.get("--profile"))
        if isinstance(account, subprocess.CompletedProcess):
            return account
        if flags["--name"] in account:
            account.remove(flags["--name"])
            return _ok("")
        return _err(AWS_PARAMETER_NOT_FOUND, returncode=254)


class FakeAz(_RecordingCli):
    """A Key Vault with soft delete: a deleted secret leaves the listing and is kept,
    with its purge date, until the vault purges it."""

    executable = "az"

    def __init__(
        self,
        vault: str,
        active: set[str],
        *,
        failing_with: str | None = None,
        delete_failing_with: str | None = None,
        keeps_listing_after_delete: bool = False,
        lists_every_name_that_contains_the_filter: bool = False,
    ) -> None:
        super().__init__(failing_with=failing_with)
        self.vault = vault
        self.active = set(active)
        self.deleted: dict[str, str] = {}
        self.purge_date = f"2030-01-{uuid.uuid4().int % 28 + 1:02d}T00:00:00+00:00"
        self.delete_failing_with = delete_failing_with
        self.keeps_listing_after_delete = keeps_listing_after_delete
        self.loose_listing = lists_every_name_that_contains_the_filter

    def answer(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        assert argv[:3] == ["az", "keyvault", "secret"], (
            f"unexpected command: {tuple(argv)!r}"
        )
        verb, options = argv[3], argv[4:]
        flags = dict(zip(options[::2], options[1::2], strict=True))
        assert flags.pop("--vault-name") == self.vault, "another vault was addressed"
        if verb == "list":
            query = _AZ_NAME_FILTER.fullmatch(flags.pop("--query", ""))
            assert query is not None and flags == {"--output": "tsv"}, (
                f"the listing must ask for one exact name, as tsv: {tuple(argv)!r}"
            )
            wanted = query.group(1)
            listed = [
                name
                for name in sorted(self.active)
                if (wanted in name if self.loose_listing else name == wanted)
            ]
            return _ok("".join(f"{name}\n" for name in listed))
        assert verb == "delete", f"the removal may only list and delete: {verb}"
        name = flags.pop("--name")
        assert flags == {"--query": "scheduledPurgeDate", "--output": "tsv"}, (
            f"the delete must print the purge date and no value: {tuple(argv)!r}"
        )
        if self.delete_failing_with is not None:
            return _err(self.delete_failing_with)
        if name not in self.active:
            return _err(AZ_SECRET_NOT_FOUND.format(name=name))
        if not self.keeps_listing_after_delete:
            self.active.remove(name)
            self.deleted[name] = self.purge_date
        return _ok(f"{self.purge_date}\n")


class FakeGcloud(_RecordingCli):
    """Secret Manager, as far as `gcloud secrets delete` shows it."""

    executable = "gcloud"

    def __init__(
        self, project: str, secrets: set[str], *, failing_with: str | None = None
    ) -> None:
        super().__init__(failing_with=failing_with)
        self.project = project
        self.secrets = set(secrets)

    def answer(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        assert argv[:3] == ["gcloud", "secrets", "delete"], (
            f"the removal may only delete one secret: {tuple(argv)!r}"
        )
        secret_id, options = argv[3], argv[4:]
        assert options == ["--project", self.project, "--quiet"], (
            f"unexpected arguments: {tuple(argv)!r}"
        )
        if secret_id in self.secrets:
            self.secrets.remove(secret_id)
            return _ok("")
        return _err(GCP_NOT_FOUND.format(number="1234", name=secret_id))


# ---------------------------------------------------------------------------
# The records the removal reads: a directory per instance, as the scaffold writes
# it, and the address record a deploy writes of the two kinds that have one.
# ---------------------------------------------------------------------------

_AZURE_INCLUDE = (
    'include "envcommon" {\n'
    '  path = "${dirname(find_in_parent_folders("root-azure.hcl"))}'
    '/_envcommon/remote-azure.hcl"\n'
    "}\n"
)
_GCP_INCLUDE = (
    'include "envcommon" {\n'
    '  path = "${dirname(find_in_parent_folders("root-gcp.hcl"))}'
    '/_envcommon/remote-gcp.hcl"\n'
    "}\n"
)


def instance_name() -> str:
    """A valid instance name, unique per call."""
    return f"inst-{uuid.uuid4().hex[:8]}"


def point_docker_config_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep the instance's address record, which lives under DOCKER_CONFIG, in tmp_path.

    `certs` is imported first: its module-level default certificate root freezes the
    value at first import, and it must not freeze this one.
    """
    importlib.import_module("devcontainer_config.certs")
    docker_config = tmp_path / "docker-config"
    docker_config.mkdir()
    monkeypatch.setenv("DOCKER_CONFIG", str(docker_config))
    return docker_config


def clear_aws_account_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave the variables the `aws` CLI picks an account by unset, so that nothing the
    machine running the tests exports decides which account `FakeAws` stands for."""
    for variable in AWS_ACCOUNT_VARIABLES:
        monkeypatch.delenv(variable, raising=False)


def seed_instance(root: Path, name: str, kind: str) -> None:
    """The instance's directory under `remote-instances/`, declaring `kind`."""
    directory = instances.terragrunt_dir(root, name)
    directory.mkdir(parents=True)
    if kind == instances.ENGINE_KIND_SSH:
        instances.engine_manifest_path(root, name).write_text(
            json.dumps(
                {
                    "kind": instances.ENGINE_KIND_SSH,
                    "host": f"{name}.example.invalid",
                    "user": "dev",
                    "port": 22,
                    "docker_addr": "/var/run/docker.sock",
                }
            ),
            encoding="utf-8",
        )
        return
    include = {
        instances.ENGINE_KIND_AZURE: _AZURE_INCLUDE,
        instances.ENGINE_KIND_GCP: _GCP_INCLUDE,
        instances.ENGINE_KIND_EC2: "",
    }[kind]
    (directory / "terragrunt.hcl").write_text(
        include + "\ninputs = {}\n", encoding="utf-8"
    )


def write_azure_record(root: Path, name: str, vault: str) -> None:
    instances.write_engine_address(
        root,
        name,
        {
            "vm_name": f"vm-{name}",
            "vm_resource_id": f"/subscriptions/{uuid.uuid4().hex}/vm/{name}",
            "resource_group": f"rg-{name}",
            "relay_namespace": f"gd-{name}.servicebus.windows.net",
            "hybrid_connection": f"gd-{name}",
            "vault_name": vault,
            "vault_uri": f"https://{vault}.vault.azure.net",
            "location": "westeurope",
        },
    )


def write_gcp_record(root: Path, name: str, *, project: str, prefix: str) -> None:
    instances.write_engine_address(
        root,
        name,
        {
            "instance_name": name,
            "zone": "us-east1-b",
            "project_id": project,
            "region": "us-east1",
            "secrets_prefix": prefix,
            "state_bucket": f"gdstate-{name}-deadbeef",
        },
    )
